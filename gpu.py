"""Run the existing ONNX model on a Windows DirectML adapter."""

import ctypes as win
import logging
from uuid import UUID


def directml_adapter():
    """Return the DXGI index and name, preferring an NVIDIA adapter."""
    pointer = win.c_void_p
    hresult = win.c_long

    class AdapterDescription(win.Structure):
        _fields_ = [
            ("description", win.c_wchar * 128),
            ("vendor", win.c_uint),
            ("device", win.c_uint),
            ("subsystem", win.c_uint),
            ("revision", win.c_uint),
            ("video_memory", win.c_size_t),
            ("system_memory", win.c_size_t),
            ("shared_memory", win.c_size_t),
            ("luid", win.c_uint * 2),
        ]

    def method(interface, slot, returns, *parameters):
        vtable = win.cast(interface, win.POINTER(win.POINTER(pointer))).contents
        return win.WINFUNCTYPE(returns, pointer, *parameters)(vtable[slot])

    factory = pointer()
    iid = (win.c_ubyte * 16).from_buffer_copy(UUID("7b7166ec-21c7-44ae-b21a-c9ae321ae369").bytes_le)
    create_factory = win.WinDLL("dxgi").CreateDXGIFactory
    create_factory.argtypes = [pointer, win.POINTER(pointer)]
    create_factory.restype = hresult
    if create_factory(win.byref(iid), win.byref(factory)) < 0:
        raise RuntimeError("DXGI factory initialization failed")

    adapters = []
    try:
        # Slots from IDXGIFactory::EnumAdapters and IDXGIAdapter::GetDesc.
        enum = method(factory, 7, hresult, win.c_uint, win.POINTER(pointer))
        for index in range(32):
            adapter = pointer()
            if enum(factory, index, win.byref(adapter)) < 0:
                break
            try:
                description = AdapterDescription()
                get_description = method(adapter, 8, hresult, win.POINTER(AdapterDescription))
                if get_description(adapter, win.byref(description)) == 0 and description.vendor not in (0, 0x1414):
                    adapters.append((index, description.description, description.vendor, description.video_memory))
            finally:
                method(adapter, 2, win.c_ulong)(adapter)
    finally:
        method(factory, 2, win.c_ulong)(factory)

    if not adapters:
        raise RuntimeError("No hardware adapter found for DirectML")
    index, name, _, _ = max(adapters, key=lambda adapter: (adapter[2] == 0x10DE, adapter[3]))
    return index, name


class DirectMLModel:
    def __init__(self, path):
        import onnxruntime as ort

        device_id, self.device_name = directml_adapter()
        options = ort.SessionOptions()
        options.enable_mem_pattern = False
        options.execution_mode = ort.ExecutionMode.ORT_SEQUENTIAL
        options.intra_op_num_threads = 2
        options.add_session_config_entry("session.disable_cpu_ep_fallback", "1")
        self.session = ort.InferenceSession(
            str(path), sess_options=options,
            providers=[("DmlExecutionProvider", {"device_id": device_id})],
        )
        if self.session.get_providers()[0] != "DmlExecutionProvider":
            raise RuntimeError(f"DirectML failed to initialize on {self.device_name}")
        self.session.disable_fallback()
        self.input_name = self.session.get_inputs()[0].name
        logging.getLogger("uvicorn.error").info("YOLOX: DirectML on %s", self.device_name)

    def forward(self, blob):
        return self.session.run(None, {self.input_name: blob})[0]
