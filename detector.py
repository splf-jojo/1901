"""OpenCV DNN inference for OpenCV Zoo's YOLOX-s COCO ONNX model."""

from dataclasses import dataclass
from pathlib import Path

import cv2
import numpy as np


COCO_CLASSES = (
    "person", "bicycle", "car", "motorcycle", "airplane", "bus", "train", "truck",
    "boat", "traffic light", "fire hydrant", "stop sign", "parking meter", "bench",
    "bird", "cat", "dog", "horse", "sheep", "cow", "elephant", "bear", "zebra",
    "giraffe", "backpack", "umbrella", "handbag", "tie", "suitcase", "frisbee",
    "skis", "snowboard", "sports ball", "kite", "baseball bat", "baseball glove",
    "skateboard", "surfboard", "tennis racket", "bottle", "wine glass", "cup", "fork",
    "knife", "spoon", "bowl", "banana", "apple", "sandwich", "orange", "broccoli",
    "carrot", "hot dog", "pizza", "donut", "cake", "chair", "couch", "potted plant",
    "bed", "dining table", "toilet", "tv", "laptop", "mouse", "remote", "keyboard",
    "cell phone", "microwave", "oven", "toaster", "sink", "refrigerator", "book",
    "clock", "vase", "scissors", "teddy bear", "hair drier", "toothbrush",
)


@dataclass(frozen=True)
class Detection:
    class_id: int
    label: str
    confidence: float
    box: tuple[float, float, float, float]


class YoloXDetector:
    def __init__(self, model_path: Path, confidence: float = 0.35, nms: float = 0.5,
                 class_names: tuple[str, ...] = ("motorcycle",), *, gpu: bool = False) -> None:
        if gpu:
            from gpu import DirectMLModel

            self.model = DirectMLModel(model_path)
            self.forward = self.model.forward
        else:
            self.net = cv2.dnn.readNetFromONNX(str(model_path))
            self.net.setPreferableBackend(cv2.dnn.DNN_BACKEND_OPENCV)
            self.net.setPreferableTarget(cv2.dnn.DNN_TARGET_CPU)
            self.forward = self.forward_opencv
        self.confidence = confidence
        self.nms = nms
        self.class_ids = {COCO_CLASSES.index(name) for name in class_names}
        grids = []
        strides = []
        for stride in (8, 16, 32):
            side = 640 // stride
            yy, xx = np.meshgrid(np.arange(side), np.arange(side), indexing="ij")
            grids.append(np.stack((xx, yy), axis=-1).reshape(-1, 2))
            strides.extend([stride] * (side * side))
        self.grids = np.concatenate(grids).astype(np.float32)
        self.strides = np.asarray(strides, dtype=np.float32).reshape(-1, 1)

    def forward_opencv(self, blob):
        self.net.setInput(blob)
        return self.net.forward()

    def detect(self, frame: np.ndarray) -> list[Detection]:
        height, width = frame.shape[:2]
        scale = min(640 / width, 640 / height)
        resized = cv2.resize(frame, (round(width * scale), round(height * scale)))
        canvas = np.full((640, 640, 3), 114, dtype=np.uint8)
        canvas[:resized.shape[0], :resized.shape[1]] = cv2.cvtColor(resized, cv2.COLOR_BGR2RGB)
        blob = np.ascontiguousarray(canvas.transpose(2, 0, 1)[None], dtype=np.float32)
        output = self.forward(blob)
        rows = output.reshape(-1, 85).copy()
        if rows.shape[0] != len(self.grids):
            raise ValueError(f"Unexpected YOLOX model output: {output.shape}")
        rows[:, :2] = (rows[:, :2] + self.grids) * self.strides
        rows[:, 2:4] = np.exp(rows[:, 2:4]) * self.strides

        class_ids = np.argmax(rows[:, 5:], axis=1)
        scores = rows[:, 4] * rows[np.arange(len(rows)), 5 + class_ids]
        candidates = np.flatnonzero((scores >= self.confidence) & np.isin(class_ids, list(self.class_ids)))
        detections: list[Detection] = []
        for class_id in sorted(self.class_ids):
            selected = candidates[class_ids[candidates] == class_id]
            if not len(selected):
                continue
            xywh = rows[selected, :4].copy()
            xywh[:, :2] -= xywh[:, 2:4] / 2
            keep = cv2.dnn.NMSBoxes(xywh.tolist(), scores[selected].tolist(), self.confidence, self.nms)
            for local_index in np.asarray(keep).reshape(-1):
                source_index = int(selected[local_index])
                x, y, w, h = xywh[local_index] / scale
                box = (float(np.clip(x, 0, width)), float(np.clip(y, 0, height)),
                       float(np.clip(x + w, 0, width)), float(np.clip(y + h, 0, height)))
                if box[2] <= box[0] or box[3] <= box[1]:
                    continue
                detections.append(Detection(class_id, COCO_CLASSES[class_id],
                                            float(scores[source_index]), box))
        return detections
