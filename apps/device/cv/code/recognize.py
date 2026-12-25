"""
人脸识别函数

封装所有识别逻辑：人脸检测、embedding 提取、模板比对、相似度计算、阈值判断
"""

from pathlib import Path
import numpy as np
import cv2

try:
    from .resource_guard import serialized_inference
except ImportError:
    from resource_guard import serialized_inference
from typing import Tuple, Optional, Dict

try:
    from .paths import models_dir, templates_dir as configured_templates_dir
    from .template_store import load_templates
except ImportError:
    from paths import models_dir, templates_dir as configured_templates_dir
    from template_store import load_templates

try:
    from .face_detector import DnnFaceDetector, compute_embeddings
except ImportError:
    from face_detector import DnnFaceDetector, compute_embeddings


# 全局变量：模板库和检测器（延迟加载）
_templates_cache: Optional[Dict[str, np.ndarray]] = None
_detector_cache: Optional[DnnFaceDetector] = None
_templates_cache_path: Optional[str] = None


def l2_normalize(embedding: np.ndarray) -> np.ndarray:
    """L2 归一化 embedding"""
    norm = np.linalg.norm(embedding)
    if norm == 0:
        return embedding
    return embedding / norm


def cosine_similarity(first: np.ndarray, second: np.ndarray) -> float:
    """Compare validated face vectors without depending on enrollment CLI tools."""
    denominator = np.linalg.norm(first) * np.linalg.norm(second)
    if not denominator:
        return 0.0
    # Float32 round-off on identical templates can exceed 1 by one ULP.
    return float(np.clip(np.dot(first, second) / denominator, -1.0, 1.0))


def _read_image(image_path: str) -> Optional[np.ndarray]:
    """Read images safely on Windows paths containing non-ASCII characters."""
    try:
        data = np.fromfile(image_path, dtype=np.uint8)
    except OSError:
        return None
    if data.size == 0:
        return None
    return cv2.imdecode(data, cv2.IMREAD_COLOR)


def _load_templates(templates_dir: str | None = None) -> Dict[str, np.ndarray]:
    return load_templates(templates_dir)


def _get_templates(templates_dir: str | None = None) -> Dict[str, np.ndarray]:
    global _templates_cache, _templates_cache_path
    directory = str(Path(templates_dir or configured_templates_dir()).resolve())
    if _templates_cache is None or _templates_cache_path != directory:
        _templates_cache = _load_templates(directory)
        _templates_cache_path = directory
    return _templates_cache


def _get_detector(conf_threshold: float = 0.5) -> DnnFaceDetector:
    """获取检测器（带缓存）"""
    global _detector_cache
    directory = str(models_dir().resolve())
    if (
        _detector_cache is None
        or _detector_cache.conf_threshold != conf_threshold
        or _detector_cache.model_dir != directory
    ):
        _detector_cache = DnnFaceDetector(model_dir=directory, conf_threshold=conf_threshold)
    return _detector_cache


@serialized_inference
def face_count(image):
    return len(_get_detector().detect(image))


@serialized_inference
def recognize_entry_frame(image):
    from enrollment import template_revision

    count, identity, similarity, liveness = analyze_frame(image)
    if count != 1:
        return {"reason": "MULTIPLE_FACES" if count else "FACE_MISSING"}
    revision = template_revision(_get_templates()[identity]) if identity else None
    return dict(username=identity, similarity=similarity, liveness=liveness, revision=revision)


@serialized_inference
def analyze_frame(image: np.ndarray):
    """Reuse the identity detector for this frame only. PAD still verifies its own box."""
    try:
        from .anti_spoof import score_frame
    except ImportError:
        from anti_spoof import score_frame
    detector = _get_detector()
    faces = detector.detect(image)
    if len(faces) != 1:
        return len(faces), None, 0.0, 0.0
    identity, confidence = _match_face(image, faces[0], _get_templates())
    return 1, identity, confidence, score_frame(image, detector, faces=faces)


def recognize_with_pad(image: np.ndarray):
    return analyze_frame(image)[1:]


@serialized_inference
def recognize(
    image: np.ndarray,
    templates_dir: str | None = None,
    conf_threshold: float = 0.5,
    margin_ratio: float = 0.2,
    match_threshold: float = 0.90,
) -> Tuple[Optional[str], float]:
    if templates_dir is None:
        templates_dir = str(configured_templates_dir())
    # 1. 加载模板库
    templates = _get_templates(templates_dir)
    if not templates:
        return None, 0.0

    # 2. 人脸检测
    detector = _get_detector(conf_threshold)
    faces = detector.detect(image)
    if len(faces) != 1:
        return None, 0.0

    return _match_face(image, faces[0], templates, margin_ratio, match_threshold)


def _match_face(image, best_face, templates, margin_ratio=0.2, match_threshold=0.90):
    if not templates:
        return None, 0.0
    # 3. 提取 embedding
    embeddings_result = compute_embeddings(image, [best_face], margin_ratio=margin_ratio)

    if not embeddings_result:
        return None, 0.0

    # 提取并归一化 embedding
    embedding = np.array(embeddings_result[0]["embedding"], dtype=np.float32)
    embedding = l2_normalize(embedding)

    # 4. 与所有模板比对，计算余弦相似度
    best_user_id = None
    best_similarity = -1.0

    for user_id, template in templates.items():
        if template.shape != embedding.shape:
            continue

        similarity = float(cosine_similarity(template, embedding))

        if similarity > best_similarity:
            best_similarity = similarity
            best_user_id = user_id

    # 5. 根据阈值判断是否通过身份认证
    if best_similarity >= match_threshold:
        return best_user_id, best_similarity
    else:
        return None, best_similarity


def recognize_from_path(
    image_path: str,
    templates_dir: str | None = None,
    conf_threshold: float = 0.5,
    margin_ratio: float = 0.2,
    match_threshold: float = 0.90,
) -> Tuple[Optional[str], float]:
    """
    从图片文件路径进行识别

    Args:
        image_path: 图片文件路径
        templates_dir: 模板文件目录
        conf_threshold: 人脸检测置信度阈值
        margin_ratio: 裁剪时的 margin 比例
        match_threshold: 身份匹配阈值（余弦相似度）

    Returns:
        (user_id, confidence)
    """
    image = _read_image(image_path)
    if image is None:
        return None, 0.0

    return recognize(
        image,
        templates_dir=templates_dir,
        conf_threshold=conf_threshold,
        margin_ratio=margin_ratio,
        match_threshold=match_threshold,
    )


@serialized_inference
def reload_templates(templates_dir: str | None = None):
    """重新加载模板库（当模板文件更新后调用）"""
    global _templates_cache
    if templates_dir is None:
        templates_dir = str(configured_templates_dir())
    _templates_cache = None
    _get_templates(templates_dir)  # 触发重新加载
