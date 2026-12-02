"""
Class taxonomy for the Guider-We vision model.

``GUIDER_CLASSES`` is the label set of the custom indoor + outdoor model
trained with ``tools/guider/train_vision.py``. A stock COCO model (YOLO11n)
already covers 15 of them, including ``stop_sign`` and ``traffic_light``;
the rest (doors, stairs, curbs, crosswalks, poles, ...) need the fine-tuned
model. ``normalize_label`` maps COCO / Open Images / Roboflow spellings onto
this set so any model can be dropped in.
"""

from __future__ import annotations

# Order matters: it is the class index order of the trained model.
GUIDER_CLASSES: list[str] = [
    # people & animals
    "person", "dog",
    # vehicles
    "bicycle", "car", "motorcycle", "bus", "truck", "scooter",
    # traffic & signs
    "traffic_light", "stop_sign", "crosswalk", "exit_sign", "sign",
    # street furniture / outdoor obstacles
    "pole", "fire_hydrant", "bench", "trash_can", "traffic_cone", "parking_meter",
    # ground-level hazards
    "curb", "stairs", "pothole", "wet_floor_sign",
    # indoor structure / landmarks
    "door", "elevator", "escalator", "handrail",
    # indoor furniture obstacles
    "chair", "table", "couch", "potted_plant", "suitcase",
]

CATEGORY: dict[str, str] = {
    "person": "person", "dog": "person",
    "bicycle": "vehicle", "car": "vehicle", "motorcycle": "vehicle", "bus": "vehicle",
    "truck": "vehicle", "scooter": "vehicle",
    "traffic_light": "traffic", "stop_sign": "traffic", "crosswalk": "crossing",
    "exit_sign": "sign", "sign": "sign",
    "pole": "obstacle", "fire_hydrant": "obstacle", "bench": "obstacle",
    "trash_can": "obstacle", "traffic_cone": "obstacle", "parking_meter": "obstacle",
    "curb": "dropoff", "stairs": "stairs", "pothole": "dropoff", "wet_floor_sign": "obstacle",
    "door": "landmark", "elevator": "landmark", "escalator": "stairs", "handrail": "landmark",
    "chair": "obstacle", "table": "obstacle", "couch": "obstacle",
    "potted_plant": "obstacle", "suitcase": "obstacle",
}

# Typical real-world height (m), used for monocular distance when the bottom
# of the box is not on the ground (e.g. signs, traffic lights).
TYPICAL_HEIGHT_M: dict[str, float] = {
    "person": 1.7, "dog": 0.5, "bicycle": 1.0, "car": 1.5, "motorcycle": 1.2,
    "bus": 3.0, "truck": 3.0, "scooter": 1.1, "traffic_light": 0.9,
    "stop_sign": 0.75, "exit_sign": 0.3, "sign": 0.6, "pole": 2.5,
    "fire_hydrant": 0.7, "bench": 0.8, "trash_can": 0.9, "traffic_cone": 0.7,
    "parking_meter": 1.3, "door": 2.0, "elevator": 2.1, "chair": 0.9,
    "table": 0.75, "couch": 0.85, "potted_plant": 0.8, "suitcase": 0.6,
    "wet_floor_sign": 0.6,
}

# Objects that hang above the ground (box bottom is not a ground contact).
ELEVATED = {"traffic_light", "stop_sign", "exit_sign", "sign"}

_ALIASES = {
    "traffic light": "traffic_light", "stop sign": "stop_sign",
    "fire hydrant": "fire_hydrant", "parking meter": "parking_meter",
    "dining table": "table", "desk": "table", "potted plant": "potted_plant",
    "sofa": "couch", "motorbike": "motorcycle", "bike": "bicycle",
    "trash": "trash_can", "garbage": "trash_can", "bin": "trash_can", "waste container": "trash_can",
    "cone": "traffic_cone", "traffic cone": "traffic_cone",
    "zebra crossing": "crosswalk", "crossing": "crosswalk", "pedestrian crossing": "crosswalk",
    "stair": "stairs", "staircase": "stairs", "steps": "stairs",
    "kerb": "curb", "curb ramp": "curb", "doorway": "door", "doors": "door",
    "exit": "exit_sign", "street sign": "sign", "traffic sign": "sign",
    "lamp post": "pole", "street light": "pole", "streetlight": "pole", "bollard": "pole",
    "e-scooter": "scooter", "kick scooter": "scooter", "van": "car", "taxi": "car",
    "wet floor sign": "wet_floor_sign", "caution sign": "wet_floor_sign",
    "lift": "elevator", "luggage": "suitcase", "rail": "handrail",
}


def normalize_label(name: str) -> str:
    """Map a model's raw label onto the Guider taxonomy (or keep it as-is)."""
    n = name.strip().lower().replace("-", " ").replace("_", " ")
    if n in _ALIASES:
        return _ALIASES[n]
    n2 = n.replace(" ", "_")
    return n2


def category_of(label: str) -> str:
    return CATEGORY.get(label, "other")


COCO80 = [
    "person", "bicycle", "car", "motorcycle", "airplane", "bus", "train", "truck", "boat",
    "traffic light", "fire hydrant", "stop sign", "parking meter", "bench", "bird", "cat",
    "dog", "horse", "sheep", "cow", "elephant", "bear", "zebra", "giraffe", "backpack",
    "umbrella", "handbag", "tie", "suitcase", "frisbee", "skis", "snowboard", "sports ball",
    "kite", "baseball bat", "baseball glove", "skateboard", "surfboard", "tennis racket",
    "bottle", "wine glass", "cup", "fork", "knife", "spoon", "bowl", "banana", "apple",
    "sandwich", "orange", "broccoli", "carrot", "hot dog", "pizza", "donut", "cake", "chair",
    "couch", "potted plant", "bed", "dining table", "toilet", "tv", "laptop", "mouse",
    "remote", "keyboard", "cell phone", "microwave", "oven", "toaster", "sink",
    "refrigerator", "book", "clock", "vase", "scissors", "teddy bear", "hair drier",
    "toothbrush",
]
