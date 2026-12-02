#!/usr/bin/env python3
"""
Build the Guider-We indoor + outdoor training set in YOLO format.

It merges several sources into ``datasets/guider/`` with one class list
(``gigi.guider.vision.taxonomy.GUIDER_CLASSES``):

1. COCO 2017 and Open Images V7 subsets (people, vehicles, traffic lights,
   STOP SIGNS, benches, hydrants, doors, stairs, street lights, ...),
   downloaded with FiftyOne:                         --coco N  --openimages N
2. Any YOLO-format dataset with a data.yaml, e.g. Roboflow Universe exports
   for curbs, crosswalks, potholes, poles, wet-floor signs:  --yolo path/to/data.yaml
3. Your own robot footage, auto-labelled by an open-vocabulary teacher model
   (YOLO-World) so you only need to review the boxes:  --unlabeled frames_dir

Class names are mapped with ``normalize_label`` (e.g. "Traffic sign" -> sign,
"Stairs" -> stairs, "kerb" -> curb). Unmapped classes are dropped.

Examples
--------
    pip install fiftyone ultralytics
    python tools/guider/prepare_dataset.py --coco 6000 --openimages 6000
    python tools/guider/prepare_dataset.py --yolo ~/Downloads/curbs/data.yaml \
        --yolo ~/Downloads/crosswalk/data.yaml
    python tools/guider/prepare_dataset.py --unlabeled data/guider_frames
    # then: python tools/guider/train_vision.py
"""

from __future__ import annotations

import argparse
import random
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from gigi.guider.vision.taxonomy import GUIDER_CLASSES, normalize_label  # noqa: E402

OUT = ROOT / "datasets" / "guider"
IDX = {c: i for i, c in enumerate(GUIDER_CLASSES)}
IMG_EXT = {".jpg", ".jpeg", ".png", ".bmp", ".webp"}

# Open Images V7 class names that map onto the Guider taxonomy.
OPENIMAGES_CLASSES = [
    "Person", "Dog", "Bicycle", "Car", "Motorcycle", "Bus", "Truck", "Traffic light",
    "Stop sign", "Traffic sign", "Street light", "Fire hydrant", "Bench", "Parking meter",
    "Waste container", "Door", "Stairs", "Chair", "Table", "Couch", "Houseplant", "Suitcase",
]
OI_ALIASES = {"street light": "pole", "houseplant": "potted_plant", "waste container": "trash_can"}
COCO_CLASSES = ["person", "dog", "bicycle", "car", "motorcycle", "bus", "truck", "traffic light",
                "stop sign", "fire hydrant", "bench", "parking meter", "chair", "couch",
                "potted plant", "dining table", "suitcase"]


def map_label(name: str) -> int | None:
    n = OI_ALIASES.get(name.strip().lower(), name)
    lab = normalize_label(n)
    return IDX.get(lab)


def ensure_dirs() -> None:
    for split in ("train", "val"):
        (OUT / "images" / split).mkdir(parents=True, exist_ok=True)
        (OUT / "labels" / split).mkdir(parents=True, exist_ok=True)


def add_yolo(data_yaml: Path, prefix: str, val_frac: float = 0.1) -> int:
    """Copy a YOLO dataset (data.yaml + images/labels) with class remapping."""
    import yaml

    cfg = yaml.safe_load(data_yaml.read_text())
    names = cfg["names"]
    names = [names[i] for i in sorted(names)] if isinstance(names, dict) else list(names)
    remap = {i: map_label(n) for i, n in enumerate(names)}
    kept = [f"{n}->{GUIDER_CLASSES[remap[i]]}" for i, n in enumerate(names) if remap[i] is not None]
    print(f"[{prefix}] classes kept: {', '.join(kept) or 'none'}")
    base = Path(cfg.get("path") or data_yaml.parent)
    if not base.is_absolute():
        base = data_yaml.parent / base
    count = 0
    for key in ("train", "val", "valid", "test"):
        if key not in cfg:
            continue
        entries = cfg[key] if isinstance(cfg[key], list) else [cfg[key]]
        for entry in entries:
            img_dir = (base / entry).resolve()
            if not img_dir.exists():
                img_dir = (data_yaml.parent / Path(entry).name.replace("images", "") / "images").resolve()
            if not img_dir.exists():
                print(f"  skip missing {img_dir}")
                continue
            for img in img_dir.rglob("*"):
                if img.suffix.lower() not in IMG_EXT:
                    continue
                lbl = Path(str(img).replace("/images/", "/labels/")).with_suffix(".txt")
                lines = []
                if lbl.exists():
                    for line in lbl.read_text().splitlines():
                        parts = line.split()
                        if len(parts) != 5:
                            continue  # skip polygons / malformed
                        c = remap.get(int(float(parts[0])))
                        if c is not None:
                            lines.append(" ".join([str(c)] + parts[1:]))
                if not lines:
                    continue
                split = "val" if (key in ("val", "valid") or random.random() < val_frac and key == "train") else "train"
                name = f"{prefix}_{count:07d}{img.suffix.lower()}"
                shutil.copy2(img, OUT / "images" / split / name)
                (OUT / "labels" / split / name).with_suffix(".txt").write_text("\n".join(lines) + "\n")
                count += 1
    print(f"[{prefix}] {count} images added")
    return count


def add_fiftyone(zoo_name: str, classes: list[str], max_samples: int, prefix: str) -> int:
    import fiftyone as fo  # type: ignore
    import fiftyone.zoo as foz  # type: ignore

    total = 0
    for split, frac in (("train", 0.9), ("validation", 0.1)):
        n = max(int(max_samples * frac), 10)
        kw = {"label_types": ["detections"], "classes": classes, "max_samples": n, "shuffle": True,
              "dataset_name": f"guider-{prefix}-{split}"}
        ds = foz.load_zoo_dataset(zoo_name, split=split, **kw)
        tmp = OUT / "_tmp" / f"{prefix}_{split}"
        field = "ground_truth" if ds.has_sample_field("ground_truth") else "detections"
        ds.export(export_dir=str(tmp), dataset_type=fo.types.YOLOv5Dataset, label_field=field,
                  classes=classes, split="val" if split == "validation" else "train")
        total += add_yolo(tmp / "dataset.yaml", f"{prefix}{split[0]}")
        ds.delete()
    shutil.rmtree(OUT / "_tmp", ignore_errors=True)
    return total


def auto_label(frames: Path, teacher: str, conf: float) -> int:
    """Pseudo-label your own robot footage with YOLO-World, then review the boxes."""
    from ultralytics import YOLOWorld  # type: ignore

    model = YOLOWorld(teacher)
    prompts = [c.replace("_", " ") for c in GUIDER_CLASSES]
    model.set_classes(prompts)
    count = 0
    imgs = [p for p in sorted(frames.rglob("*")) if p.suffix.lower() in IMG_EXT]
    for img in imgs:
        res = model.predict(str(img), conf=conf, verbose=False)[0]
        lines = []
        for (x, y, w, h), c in zip(res.boxes.xywhn.tolist(), res.boxes.cls.tolist()):
            lines.append(f"{int(c)} {x:.6f} {y:.6f} {w:.6f} {h:.6f}")
        if not lines:
            continue
        split = "val" if random.random() < 0.1 else "train"
        name = f"robot_{count:07d}{img.suffix.lower()}"
        shutil.copy2(img, OUT / "images" / split / name)
        (OUT / "labels" / split / name).with_suffix(".txt").write_text("\n".join(lines) + "\n")
        count += 1
    print(f"[robot] auto-labelled {count}/{len(imgs)} frames - review them (e.g. in Label Studio or "
          "Roboflow) before training!")
    return count


def write_yaml() -> Path:
    y = OUT / "data.yaml"
    names = "\n".join(f"  {i}: {n}" for i, n in enumerate(GUIDER_CLASSES))
    y.write_text(f"path: {OUT}\ntrain: images/train\nval: images/val\nnames:\n{names}\n")
    return y


def stats() -> None:
    counts = [0] * len(GUIDER_CLASSES)
    for f in (OUT / "labels").rglob("*.txt"):
        for line in f.read_text().splitlines():
            if line.strip():
                counts[int(line.split()[0])] += 1
    print("\nBoxes per class:")
    for n, c in sorted(zip(GUIDER_CLASSES, counts), key=lambda x: -x[1]):
        flag = "   <-- needs more data (add a Roboflow set or robot footage)" if c < 300 else ""
        print(f"  {n:16s} {c:7d}{flag}")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--coco", type=int, default=0, help="COCO-2017 images to download (FiftyOne)")
    ap.add_argument("--openimages", type=int, default=0, help="Open Images V7 images to download (FiftyOne)")
    ap.add_argument("--yolo", action="append", default=[], help="YOLO data.yaml to merge (repeatable)")
    ap.add_argument("--unlabeled", default=None, help="Folder of robot frames to auto-label")
    ap.add_argument("--teacher", default="yolov8x-worldv2.pt", help="Open-vocabulary teacher model")
    ap.add_argument("--teacher-conf", type=float, default=0.3)
    ap.add_argument("--clean", action="store_true", help="Delete datasets/guider first")
    ap.add_argument("--seed", type=int, default=0)
    a = ap.parse_args()
    random.seed(a.seed)
    if a.clean and OUT.exists():
        shutil.rmtree(OUT)
    ensure_dirs()
    if a.coco:
        add_fiftyone("coco-2017", COCO_CLASSES, a.coco, "coco")
    if a.openimages:
        add_fiftyone("open-images-v7", OPENIMAGES_CLASSES, a.openimages, "oi")
    for i, y in enumerate(a.yolo):
        add_yolo(Path(y).expanduser().resolve(), f"yolo{i}")
    if a.unlabeled:
        auto_label(Path(a.unlabeled), a.teacher, a.teacher_conf)
    print(f"\nWrote {write_yaml()}")
    stats()


if __name__ == "__main__":
    main()
