# Guider-We vision models

Put the detector here. The robot loads the first file it finds, in this order:
`best.rknn`, `best.onnx`, `best.pt`, `guider.*`, `yolo11s.*`, `yolo11n.*`, `yolov8n.*`
(or set `vision.model_path` in `config/guider.json`, or pass `--model`).

* `python tools/guider/get_model.py` – stock YOLO11n (COCO: people, vehicles, traffic lights, **stop signs**, benches…)
* `python tools/guider/get_model.py --open-vocab` – YOLO-World with every Guider class (doors, stairs, curbs, crosswalks…)
* `python tools/guider/train_vision.py` – your fine-tuned indoor + outdoor model → `best.*`

Weights are git-ignored; copy them to the robot with `scp` or the sync tool.
