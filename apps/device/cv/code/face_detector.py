import os
from pathlib import Path
from typing import List, Dict, Tuple

import cv2
import numpy as np

if __package__:
    from .paths import models_dir
    from .model_manifest import MODELS, install_model_files, model_inputs, verify_models
else:
    from paths import models_dir
    from model_manifest import MODELS, install_model_files, model_inputs, verify_models


def _ensure_models(directory: Path) -> tuple[Path, Path]:
    proto = directory / "deploy.prototxt"
    weights = directory / "res10_300x300_ssd_iter_140000.caffemodel"
    if not (proto.is_file() and weights.is_file()):
        if os.getenv("SMART_LOCK_ENV", "").strip().lower() == "production":
            raise RuntimeError(
                "Production requires preinstalled, verified face models; runtime download is disabled"
            )
        install_model_files(directory, MODELS)
    verify_models(directory)
    return proto, weights


class DnnFaceDetector:
    def __init__(self, model_dir: str | Path | None = None, conf_threshold: float = 0.5):
        directory = (Path(model_dir) if model_dir is not None else models_dir()).resolve()
        self.model_dir = str(directory)
        self.conf_threshold = float(conf_threshold)
        if not 0 <= self.conf_threshold <= 1:
            raise ValueError("Face detection threshold must be between zero and one")
        inputs = model_inputs(*_ensure_models(directory))
        self.net = cv2.dnn.readNetFromCaffe(*inputs)

    def detect(self, image_bgr: np.ndarray) -> List[Dict]:
        if image_bgr is None or image_bgr.size == 0:
            return []

        (h, w) = image_bgr.shape[:2]
        blob = cv2.dnn.blobFromImage(
            cv2.resize(image_bgr, (300, 300)),
            scalefactor=1.0,
            size=(300, 300),
            mean=(104.0, 177.0, 123.0),
            swapRB=False,
            crop=False,
        )
        self.net.setInput(blob)
        detections = np.asarray(self.net.forward())
        if (
            detections.ndim != 4
            or detections.shape[:2] != (1, 1)
            or detections.shape[-1] != 7
            or not np.isfinite(detections).all()
        ):
            raise ValueError("Invalid face detector output")
        scale = np.array([w, h, w, h])

        faces: List[Dict] = []
        # detections shape: [1, 1, N, 7] -> [batch, class, numDetections, (image_id, label, conf, x1, y1, x2, y2)]
        for i in range(detections.shape[2]):
            confidence = float(detections[0, 0, i, 2])
            if confidence < self.conf_threshold:
                continue
            box = np.clip(detections[0, 0, i, 3:7], 0, 1) * scale
            (x1, y1, x2, y2) = box.astype("int").tolist()

            x1 = max(0, min(x1, w - 1))
            y1 = max(0, min(y1, h - 1))
            x2 = max(0, min(x2, w - 1))
            y2 = max(0, min(y2, h - 1))

            if x2 <= x1 or y2 <= y1 or confidence > 1:
                raise ValueError("Invalid face detection")
            faces.append(
                {
                    "box": {
                        "x1": x1,
                        "y1": y1,
                        "x2": x2,
                        "y2": y2,
                        "width": x2 - x1,
                        "height": y2 - y1,
                    },
                    "score": confidence,
                }
            )

        # sort by confidence desc
        faces.sort(key=lambda d: d["score"], reverse=True)
        return faces


def detect_faces_from_path(image_path: str, conf_threshold: float = 0.5) -> List[Dict]:
    image = cv2.imread(image_path)
    detector = DnnFaceDetector(conf_threshold=conf_threshold)
    return detector.detect(image)


def _expand_and_clip_box(
    x1: int, y1: int, x2: int, y2: int, width: int, height: int, margin_ratio: float
) -> Tuple[int, int, int, int]:
    cx = (x1 + x2) / 2.0
    cy = (y1 + y2) / 2.0
    w = x2 - x1
    h = y2 - y1
    w_exp = int(round(w * (1.0 + margin_ratio)))
    h_exp = int(round(h * (1.0 + margin_ratio)))
    nx1 = int(round(cx - w_exp / 2.0))
    ny1 = int(round(cy - h_exp / 2.0))
    nx2 = int(round(cx + w_exp / 2.0))
    ny2 = int(round(cy + h_exp / 2.0))
    nx1 = max(0, min(nx1, width - 1))
    ny1 = max(0, min(ny1, height - 1))
    nx2 = max(0, min(nx2, width - 1))
    ny2 = max(0, min(ny2, height - 1))
    if nx2 <= nx1:
        nx2 = min(width - 1, nx1 + 1)
    if ny2 <= ny1:
        ny2 = min(height - 1, ny1 + 1)
    return nx1, ny1, nx2, ny2


def crop_and_save_faces(
    image_bgr: np.ndarray,
    faces: List[Dict],
    output_dir: str,
    filename_prefix: str = "face",
    margin_ratio: float = 0.2,
) -> List[Dict]:
    if image_bgr is None or image_bgr.size == 0:
        return []
    # resolve absolute output directory to avoid cwd issues
    abs_output_dir = os.path.abspath(output_dir)
    os.makedirs(abs_output_dir, exist_ok=True)
    h, w = image_bgr.shape[:2]
    saved: List[Dict] = []
    for idx, f in enumerate(faces):
        b = f.get("box", {})
        x1, y1, x2, y2 = (
            int(b.get("x1", 0)),
            int(b.get("y1", 0)),
            int(b.get("x2", 0)),
            int(b.get("y2", 0)),
        )
        ex1, ey1, ex2, ey2 = _expand_and_clip_box(x1, y1, x2, y2, w, h, margin_ratio)
        crop = image_bgr[ey1:ey2, ex1:ex2]
        filename = f"{filename_prefix}_{idx + 1}.jpg"
        filepath = os.path.join(abs_output_dir, filename)
        if crop.size == 0:
            continue
        try:
            ok, encoded = cv2.imencode(".jpg", crop, [cv2.IMWRITE_JPEG_QUALITY, 75])
            if not ok:
                continue
            encoded.tofile(filepath)
        except (cv2.error, OSError):
            continue
        saved.append(
            {
                "file": filepath,
                "box": {
                    "x1": ex1,
                    "y1": ey1,
                    "x2": ex2,
                    "y2": ey2,
                    "width": ex2 - ex1,
                    "height": ey2 - ey1,
                },
                "score": f.get("score", 0.0),
            }
        )
    return saved


def compute_embeddings(
    image_bgr: np.ndarray,
    faces: List[Dict],
    margin_ratio: float = 0.0,
) -> List[Dict]:
    """使用 face_recognition 计算 embedding。

    margin_ratio 用于在计算 embedding 时扩展检测框，保持与裁剪一致。
    返回列表包含 embedding (128 维) 及对应的框与置信度。
    """

    if image_bgr is None or image_bgr.size == 0 or not faces:
        return []

    try:
        from .face_embedding import encode_face
    except ImportError:
        from face_embedding import encode_face

    h, w = image_bgr.shape[:2]
    image_rgb = cv2.cvtColor(image_bgr, cv2.COLOR_BGR2RGB)
    embeddings: List[Dict] = []
    for f in faces:
        b = f.get("box", {})
        x1, y1, x2, y2 = (
            int(b.get("x1", 0)),
            int(b.get("y1", 0)),
            int(b.get("x2", 0)),
            int(b.get("y2", 0)),
        )
        ex1, ey1, ex2, ey2 = _expand_and_clip_box(x1, y1, x2, y2, w, h, margin_ratio)
        # face_recognition 需要 (top, right, bottom, left)
        location = (ey1, ex2, ey2, ex1)
        encoding = encode_face(image_rgb, location)
        embeddings.append(
            {
                "embedding": list(encoding),
                "box": {
                    "x1": ex1,
                    "y1": ey1,
                    "x2": ex2,
                    "y2": ey2,
                    "width": ex2 - ex1,
                    "height": ey2 - ey1,
                },
                "score": f.get("score", 0.0),
            }
        )

    return embeddings
