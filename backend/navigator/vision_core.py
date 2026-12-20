"""MediAgent laptop vision: every AI model the car needs, behind one small class.

The car only streams pictures. All models run here, on the laptop:
  depth    Depth Anything V2 (small)   -> depth map per frame (relative, or metres with the
                                           metric indoor model); the sonar fixes the scale
  objects  YOLO11n (COCO)              -> people and furniture (bed, couch, refrigerator, ...)
  faces    YOLOv8-face                 -> face boxes
  identity ArcFace (InsightFace w600k) -> 512-number "face fingerprint"; compared with the
                                           enrolled patient photos by cosine similarity

Each model loads the first time it is used, so you only download what you use.
Model files are kept in backend/navigator/data/models/ (not in git). Set
MEDIAGENT_MODELS to use another folder, e.g. the Webots project's vision/models,
so nothing is downloaded twice.
"""
import io
import os
import time
import urllib.request

import numpy as np
from PIL import Image

HERE = os.path.dirname(os.path.abspath(__file__))
MODELS = os.environ.get("MEDIAGENT_MODELS", os.path.join(HERE, "data", "models"))
CAMERA_URL = os.environ.get("MEDIAGENT_CAMERA_URL", "http://localhost:8080")

DEPTH_REPO = {
    "relative": "depth-anything/Depth-Anything-V2-Small-hf",
    "metric": "depth-anything/Depth-Anything-V2-Metric-Indoor-Small-hf",
}
YOLO_WEIGHTS = "yolo11n.pt"                                    # ultralytics downloads it
FACE_REPO, FACE_FILE = "arnabdhar/YOLOv8-Face-Detection", "model.pt"
ARCFACE_ZIP = "https://github.com/deepinsight/insightface/releases/download/v0.7/buffalo_l.zip"
ARCFACE_FILE = "w600k_r50.onnx"

# COCO classes that tell us which room we are in (handoff section 6)
ROOM_HINTS = {"bed": "bedroom", "refrigerator": "kitchen", "oven": "kitchen", "dining table": "kitchen",
              "couch": "living_room", "potted plant": "living_room", "toilet": "bathroom", "sink": "bathroom"}


def grab_frame(url=CAMERA_URL, timeout=5):
    """One JPEG from the car (Webots: <url>/capture, ESP32-CAM: http://<ip>/capture)."""
    with urllib.request.urlopen(f"{url}/capture", timeout=timeout) as r:
        return Image.open(io.BytesIO(r.read())).convert("RGB")


def pick_device():
    try:
        import torch
        return "cuda" if torch.cuda.is_available() else "cpu"
    except ImportError:
        return "cpu"


class Vision:
    def __init__(self, device=None, depth_kind="relative"):
        os.makedirs(MODELS, exist_ok=True)
        os.environ.setdefault("HF_HOME", os.path.join(MODELS, "hf"))
        self.device = device or pick_device()
        self.depth_kind = depth_kind
        self._depth = self._yolo = self._face = self._arc = None
        self.patient = []            # enrolled ArcFace embeddings
        self.timing = {}             # last run time per model, ms

    # ------------------------------------------------------------ loading
    def _timed(self, name, fn, *a):
        t = time.perf_counter()
        out = fn(*a)
        self.timing[name] = round((time.perf_counter() - t) * 1000, 1)
        return out

    def depth_model(self):
        if self._depth is None:
            from transformers import pipeline
            self._depth = pipeline("depth-estimation", model=DEPTH_REPO[self.depth_kind],
                                   device=0 if self.device == "cuda" else -1)
        return self._depth

    def yolo(self):
        if self._yolo is None:
            from ultralytics import YOLO
            self._yolo = YOLO(os.path.join(MODELS, YOLO_WEIGHTS))      # downloaded there the first time
        return self._yolo

    def face_model(self):
        if self._face is None:
            from huggingface_hub import hf_hub_download
            from ultralytics import YOLO
            path = hf_hub_download(FACE_REPO, FACE_FILE, cache_dir=os.path.join(MODELS, "hf"))
            self._face = YOLO(path)
        return self._face

    def arcface(self):
        if self._arc is None:
            import onnxruntime as ort
            path = os.path.join(MODELS, ARCFACE_FILE)
            if not os.path.exists(path):
                import zipfile
                zpath = os.path.join(MODELS, "buffalo_l.zip")
                if not (os.path.exists(zpath) and zipfile.is_zipfile(zpath)):
                    print("downloading ArcFace (buffalo_l, about 280 MB; this can take a while) ...", flush=True)
                    part = zpath + ".part"
                    urllib.request.urlretrieve(ARCFACE_ZIP, part)   # a stopped download stays .part
                    os.replace(part, zpath)
                with zipfile.ZipFile(zpath) as z:
                    name = [n for n in z.namelist() if n.endswith(ARCFACE_FILE)][0]
                    with open(path, "wb") as f:
                        f.write(z.read(name))
                os.remove(zpath)                        # keep only the 170 MB recognition model
            prov = ["CUDAExecutionProvider", "CPUExecutionProvider"] if self.device == "cuda" else ["CPUExecutionProvider"]
            self._arc = ort.InferenceSession(path, providers=prov)
        return self._arc

    # ------------------------------------------------------------ models
    def depth(self, img):
        """Depth map as a float32 array (H x W). Relative model: bigger = nearer.
        Metric model: metres."""
        out = self._timed("depth", self.depth_model(), img)
        return np.asarray(out["predicted_depth"], dtype=np.float32).squeeze()

    def objects(self, img, conf=0.35):
        res = self._timed("objects", lambda: self.yolo().predict(img, conf=conf, device=self.device, verbose=False)[0])
        names = res.names
        return [{"label": names[int(c)], "conf": round(float(s), 3), "box": [round(float(v)) for v in b]}
                for b, s, c in zip(res.boxes.xyxy.tolist(), res.boxes.conf.tolist(), res.boxes.cls.tolist())]

    def faces(self, img, conf=0.4):
        res = self._timed("faces", lambda: self.face_model().predict(img, conf=conf, device=self.device, verbose=False)[0])
        return [{"conf": round(float(s), 3), "box": [round(float(v)) for v in b]}
                for b, s in zip(res.boxes.xyxy.tolist(), res.boxes.conf.tolist())]

    def embed(self, img, box):
        """ArcFace embedding of one face box (square crop with a margin, 112 x 112)."""
        x1, y1, x2, y2 = box
        cx, cy, half = (x1 + x2) / 2, (y1 + y2) / 2, max(x2 - x1, y2 - y1) * 0.6
        crop = img.crop((cx - half, cy - half, cx + half, cy + half)).resize((112, 112))
        x = (np.asarray(crop, dtype=np.float32) - 127.5) / 127.5
        x = x.transpose(2, 0, 1)[None]
        sess = self.arcface()
        v = self._timed("identity", lambda: sess.run(None, {sess.get_inputs()[0].name: x})[0][0])
        return v / (np.linalg.norm(v) + 1e-9)

    # ------------------------------------------------------------ patient
    def enroll(self, images):
        """3-5 photos of the patient -> stored embeddings. Returns how many faces were used."""
        self.patient = []
        for img in images:
            f = self.faces(img)
            if f:
                best = max(f, key=lambda d: (d["box"][2] - d["box"][0]) * (d["box"][3] - d["box"][1]))
                self.patient.append(self.embed(img, best["box"]))
        return len(self.patient)

    def similarity(self, emb):
        return max((float(np.dot(emb, p)) for p in self.patient), default=0.0)

    # ------------------------------------------------------------ all together
    def analyze(self, img, want=("objects", "faces", "identity", "depth"), threshold=0.35):
        out = {"size": list(img.size)}
        if "objects" in want:
            out["objects"] = self.objects(img)
            out["room_hints"] = sorted({ROOM_HINTS[o["label"]] for o in out["objects"] if o["label"] in ROOM_HINTS})
        if "faces" in want or "identity" in want:
            out["faces"] = self.faces(img)
            if "identity" in want and self.patient:
                for f in out["faces"]:
                    f["similarity"] = round(self.similarity(self.embed(img, f["box"])), 3)
                    f["is_patient"] = f["similarity"] >= threshold
        if "depth" in want:
            d = self.depth(img)
            h, w = d.shape
            out["depth"] = {"kind": self.depth_kind, "shape": [h, w],
                            "centre": round(float(d[h // 2, w // 2]), 3),
                            "min": round(float(d.min()), 3), "max": round(float(d.max()), 3)}
        out["ms"] = dict(self.timing)
        return out
