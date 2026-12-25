import os
import sys
import time
from pathlib import Path
from threading import Lock

import cv2
from flask import Flask, Response, jsonify

from camera_core import CameraManager
from live_camera import CameraFeed
from automatic_entry import EntryWorker
from transmit import NetworkTransmitter
from command_guard import register_command_guard


BASE_DIR = Path(__file__).resolve().parent
CV_CODE_DIR = BASE_DIR / "cv" / "code"

if str(CV_CODE_DIR) not in sys.path:
    sys.path.insert(0, str(CV_CODE_DIR))

from recognize import face_count, recognize_entry_frame  # noqa: E402
from recognize import reload_templates  # noqa: E402


app = Flask(__name__)
app.config["ENTRY_MODE"] = os.environ.get("SMART_LOCK_ENTRY_MODE", "automatic")
if app.config["ENTRY_MODE"] not in ("automatic", "diagnostic"):
    raise ValueError("SMART_LOCK_ENTRY_MODE must be automatic or diagnostic")

BACKEND_URL = os.getenv("BACKEND_URL", "http://localhost:8000")
transmitter = NetworkTransmitter(remote_url=BACKEND_URL)
camera = CameraFeed(CameraManager())
entry_gate = Lock()
entry_worker = EntryWorker(camera, transmitter, entry_gate, face_count, recognize_entry_frame)
register_command_guard(app, transmitter)

from enrollment import register_enrollment  # noqa: E402

entry_worker.enrollment_active = register_enrollment(app, camera, entry_gate, transmitter)


@app.post("/entry/preview")
def live_preview():
    frame = camera.latest()
    if frame is None:
        return jsonify(msg="Camera unavailable"), 503
    ok, jpeg = cv2.imencode(".jpg", frame.image, [cv2.IMWRITE_JPEG_QUALITY, 75])
    if not ok:
        return jsonify(msg="Preview unavailable"), 503
    return Response(
        jpeg.tobytes(),
        mimetype="image/jpeg",
        headers={
            "Cache-Control": "no-store",
            "X-Frame-Sequence": str(frame.sequence),
            "X-Captured-At": str(frame.captured_at),
        },
    )


_observation_lock = Lock()
_last_observation = None


@app.post("/entry/status")
def entry_status():
    global _last_observation
    actuator = app.extensions.get("actuator")
    if actuator is None:
        return jsonify(msg="Device worker unavailable"), 503
    with _observation_lock:
        if _last_observation is None or time.monotonic() - _last_observation[0] > 1:
            try:
                state = actuator.read_state()
            except Exception:
                state = "UNKNOWN"
            _last_observation = (time.monotonic(), time.time(), state)
        _, observed_at, state = _last_observation
    response = jsonify(
        stage=entry_worker.stage,
        observed_at=observed_at,
        reported_status=state,
        execution_mode=getattr(actuator, "execution_mode", "UNKNOWN"),
    )
    response.headers["Cache-Control"] = "no-store"
    return response


@app.route("/")
def index():
    return "Smart lock device service is running."


@app.route("/health/ready")
def software_readiness():
    """Configuration readiness only; physical camera/lock state comes from heartbeat."""
    from model_manifest import verify_models
    from face_embedding import load_models
    from paths import models_dir
    from template_store import load_templates

    try:
        verify_models(models_dir())
        if os.getenv("SMART_LOCK_ENV") == "production":
            from anti_spoof import verify_pad_model

            verify_pad_model()
        load_models()
        templates = load_templates()
        if not templates:
            return jsonify(status="ok", scope="enrollment", enrolled=0)
    except (OSError, ValueError, RuntimeError, ImportError):
        return jsonify(status="not_ready", reason="face_assets_invalid", scope="software"), 503
    return jsonify(status="ok", scope="software"), 200


@app.route("/reload_templates", methods=["POST"])
def reload_face_templates():
    """录入新人脸模板后，调用此接口刷新进程内缓存，无需重启服务。"""
    reload_templates()
    return jsonify({"status": "success", "msg": "Templates reloaded"}), 200


@app.post("/diagnostics/capture")
def diagnostic_capture():
    if app.config["ENTRY_MODE"] != "diagnostic" or entry_worker.stage != "diagnostic":
        return jsonify(msg="Camera diagnostic mode is required"), 409
    return upload_raw_image()


@app.route("/capture_and_send", methods=["POST"])
def upload_raw_image():
    # The cached preview and the capture in flight may predate the shutter.
    frame = camera.next_after(camera.cursor() + 1)
    if frame is None:
        return jsonify({"status": "error", "message": "Unable to capture image frame"}), 503

    upload_result = transmitter.upload_image(frame.image)
    backend_status = int(upload_result.get("http_status") or 200)
    status_code = backend_status if backend_status >= 400 else 200
    return (
        jsonify(
            {
                "status": "image_sent" if status_code < 400 else "error",
                "info": upload_result,
            }
        ),
        status_code,
    )


if __name__ == "__main__":
    app.run(host="127.0.0.1", port=5000, debug=False)
