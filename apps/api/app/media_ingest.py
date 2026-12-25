"""Validate, re-encode and persist private device images."""

import base64
from io import BytesIO
import uuid
import cv2
import imagesize
import numpy as np
from app.extensions import db
from app.models import MediaAsset
from app.media_storage import protect

MAX_PIXELS = 4_000_000
PNG = b"\x89PNG\r\n\x1a\n"
JPEG = b"\xff\xd8\xff"
PNG_END = b"\x00\x00\x00\x00IEND\xaeB\x60\x82"
JPEG_END = b"\xff\xd9"


def reencode_snapshot(raw):
    """Read dimensions before allocation. Keep pixels only, never source metadata."""
    if not raw.startswith((PNG, JPEG)):
        raise ValueError("Only JPEG and PNG images are supported")
    # Some decoders tolerate interrupted streams and synthesize missing pixels.
    end = PNG_END if raw.startswith(PNG) else JPEG_END
    if end not in raw:
        raise ValueError("Incomplete snapshot")
    width, height = imagesize.get(BytesIO(raw), exif_rotation=False)
    if width <= 0 or height <= 0 or width * height > MAX_PIXELS or max(width, height) > 65500:
        raise ValueError("Invalid image dimensions")
    try:
        frame = cv2.imdecode(
            np.frombuffer(raw, dtype=np.uint8), cv2.IMREAD_COLOR | cv2.IMREAD_IGNORE_ORIENTATION
        )
        if frame is None or frame.shape[:2] != (height, width):
            raise ValueError("Invalid image data")
        ok, encoded = cv2.imencode(".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, 85])
    except cv2.error as error:
        raise ValueError("Invalid image") from error
    if not ok:
        raise ValueError("Could not encode snapshot")
    return encoded.tobytes()


def save_snapshot_image(image_b64, prefix="snapshot", device_id=None):
    if image_b64 is None or image_b64 == "":
        return None
    if not isinstance(image_b64, str) or not device_id:
        raise ValueError("Image and device identity are required")
    image = reencode_snapshot(base64.b64decode(image_b64, validate=True))
    filename = uuid.uuid4().hex + ".jpg"
    db.session.add(
        MediaAsset(
            filename=filename,
            device_id=device_id,
            encrypted_content=protect(image, filename, device_id),
        )
    )
    return "/api/media/" + filename
