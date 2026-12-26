"""Read-only, same-origin access to the latest device observation and camera frame."""

from datetime import datetime, timezone
import time

from flask import Blueprint, Response, abort
import requests
from smartlock_protocol.transport import json_object, read_limited

from app.device_commands import signed_command
from app.extensions import db
from app.models import DeviceProvisioning
from app.routes.admin import admin_required

demo_bp = Blueprint("demo", __name__)


def device_read(device_id, path, media_type, max_bytes):
    provision = db.session.get(DeviceProvisioning, device_id)
    if not provision or not provision.enabled:
        abort(404)
    url = provision.service_url + path
    body, headers = signed_command(device_id, path, {})
    db.session.rollback()
    try:
        with requests.post(
            url, data=body, headers=headers, stream=True, timeout=(2, 3), allow_redirects=False
        ) as response:
            if (
                response.status_code != 200
                or response.headers.get("Content-Type", "").split(";")[0] != media_type
            ):
                abort(503, description="Device observation unavailable")
            return read_limited(response, max_bytes), response.headers
    except ValueError:
        abort(502, description="Invalid device response")
    except requests.RequestException:
        abort(503, description="Device unavailable")


def fresh_time(value, max_age):
    try:
        instant = float(value)
    except (TypeError, ValueError, OverflowError):
        abort(502, description="Invalid device timestamp")
    age = time.time() - instant
    if not -2 <= age <= max_age:
        abort(503, description="Device observation expired")
    # Report remaining life as a duration so the browser needs no clock sync.
    return instant, str(int(1000 * (max_age - max(0, age))))


@demo_bp.get("/devices/<device_id>/preview")
@admin_required
def preview(device_id):
    image, headers = device_read(device_id, "/entry/preview", "image/jpeg", 1024 * 1024)
    instant, ttl = fresh_time(headers.get("X-Captured-At"), 5)
    sequence = headers.get("X-Frame-Sequence", "")
    if (
        not sequence.isascii()
        or not sequence.isdecimal()
        or not image.startswith(b"\xff\xd8")
        or not image.endswith(b"\xff\xd9")
    ):
        abort(502, description="Invalid device frame")
    return Response(
        image,
        mimetype="image/jpeg",
        headers={
            "X-Observation-TTL-Ms": ttl,
            "X-Frame-Sequence": sequence,
            "X-Captured-At": str(instant),
        },
    )


@demo_bp.get("/devices/<device_id>/demo")
@admin_required
def observation(device_id):
    raw, _ = device_read(device_id, "/entry/status", "application/json", 4096)
    try:
        state = json_object(raw)
    except ValueError:
        abort(502)
    if (
        state.get("reported_status") not in ("LOCKED", "UNLOCKED", "UNKNOWN")
        or state.get("execution_mode") not in ("SIMULATED", "PHYSICAL", "UNKNOWN")
        or state.get("stage")
        not in (
            "waiting",
            "verifying",
            "authorized",
            "denied",
            "enrolling",
            "diagnostic",
            "awaiting_departure",
            "unavailable",
            "offline",
        )
    ):
        abort(502, description="Invalid device observation")
    instant, ttl = fresh_time(state.get("observed_at"), 10)
    return {
        "device_id": device_id,
        "reported_status": state["reported_status"],
        "execution_mode": state["execution_mode"],
        "stage": state["stage"],
        "observed_at": datetime.fromtimestamp(instant, timezone.utc).isoformat(),
    }, {"X-Observation-TTL-Ms": ttl}
