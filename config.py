"""One documented configuration shared by the app, evidence builder and tests."""
from pathlib import Path

ROOT = Path(__file__).resolve().parent
MODEL = ROOT / "models" / "object_detection_yolox_2022nov.onnx"
DEMO = ROOT / "data" / "street_demo.mp4"
DEFAULT_ROI = [[0.37, 0.45], [0.63, 0.45], [0.94, 0.99], [0.06, 0.99]]
DEFAULT_CONFIDENCE = 0.35
DEFAULT_OVERLAP = 0.15
DEFAULT_PERSISTENCE = 3
MAX_VIDEO_BYTES = 200 * 1024 * 1024
MAX_IMAGE_BYTES = 15 * 1024 * 1024
MAX_VIDEO_SECONDS = 120
MAX_PIXELS = 20_000_000
MAX_PROCESSED_SIDE = 960
IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png"}
VIDEO_EXTENSIONS = {".mp4", ".mov", ".avi", ".mkv"}
