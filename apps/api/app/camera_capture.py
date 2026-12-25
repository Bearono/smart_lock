"""Capture a fresh, device-scoped snapshot; expose diagnostic captures to local operators."""

import base64
from datetime import datetime
import re
import time

from flask import current_app
import requests
from smartlock_protocol.transport import json_object, read_limited

from app.device_commands import signed_command
from app.extensions import db
from app.media_storage import read_asset
from app.models import DeviceProvisioning, MediaAsset
from app.time_contract import timestamp


def device_request(provision, path):
    url = provision.service_url + path
    body, headers = signed_command(provision.device_id, path, {})
    # The device uploads its image through a different request and transaction.
    db.session.rollback()
    with requests.post(
        url,
        data=body,
        headers=headers,
        allow_redirects=False,
        stream=True,
        timeout=current_app.config["DEVICE_SERVICE_TIMEOUT"],
    ) as result:
        if result.status_code != 200:
            raise ValueError(f"Device refused {path} (HTTP {result.status_code})")
        return json_object(read_limited(result, 16384))


def capture_asset(provision, *, diagnostic=False):
    device_id = provision.device_id
    started = datetime.now()
    reply = device_request(provision, "/diagnostics/capture" if diagnostic else "/capture_and_send")
    info = reply.get("info")
    path = info.get("snapshot") if isinstance(info, dict) else None
    if reply.get("status") != "image_sent" or not isinstance(path, str):
        raise ValueError("Invalid camera receipt")
    match = re.fullmatch(r"/api/media/([a-f0-9]{32}\.jpg)", path)
    asset = db.session.get(MediaAsset, match[1]) if match else None
    if not asset or asset.device_id != device_id or asset.created_at < started:
        raise ValueError("Upload receipt does not match fresh device media")
    return asset


def diagnostic_command(operation, device_id):
    provision = DeviceProvisioning.query.filter_by(device_id=device_id, enabled=True).first()
    if provision is None:
        raise ValueError("Camera device is not enabled")
    if operation == "check":
        stage = device_request(provision, "/entry/status").get("stage")
        if stage != "diagnostic":
            raise ValueError("Device is not in camera diagnostic mode")
        return {"stage": stage}
    started = time.monotonic()
    asset = capture_asset(provision, diagnostic=True)
    return {
        "image64": base64.b64encode(read_asset(asset)).decode("ascii"),
        "received_at": timestamp(asset.created_at),
        "capture_seconds": round(time.monotonic() - started, 3),
        "snapshot": "/api/media/" + asset.filename,
    }
