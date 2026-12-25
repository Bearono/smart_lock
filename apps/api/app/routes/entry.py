"""Device-originated admission and role-scoped, metadata-only event listings."""

import re
import time

from flask import Blueprint, jsonify, request
from flask_jwt_extended import jwt_required
from smartlock_protocol.v2 import SecureResponse
from smartlock_protocol.v3 import VERSION
from sqlalchemy.orm import joinedload
from werkzeug.exceptions import BadRequest, Unauthorized

from app.entry_flow import EntryAttempt, finish_attempt, start_attempt
from app.models import User
from app.permissions import current_user
from app.routes.admin import admin_required
from app.secure_payload import decrypt_secure_payload
from app.security_store import load_session
from app.validation import pagination

entry_bp = Blueprint("entry", __name__)


def device_request():
    packet = request.get_json()
    if (
        not isinstance(packet, dict)
        or not isinstance(packet.get("header"), dict)
        or packet["header"].get("version") != VERSION
    ):
        raise Unauthorized("Authenticated v3 device request required")
    data = decrypt_secure_payload(packet)
    if not isinstance(data.get("attempt_id"), str) or not re.fullmatch(
        r"[0-9a-f]{32}", data["attempt_id"]
    ):
        raise BadRequest("Invalid entry attempt ID")
    return packet, data


def reply(packet, body):
    header = packet["header"]
    return jsonify(
        SecureResponse.sign(load_session(header["session_id"]), header, request.path, body)
    )


@entry_bp.post("/api/device/entry/challenge")
def challenge():
    packet, data = device_request()
    return reply(packet, start_attempt(data["device_id"], data["attempt_id"]))


@entry_bp.post("/api/device/entry/result")
def result():
    packet, data = device_request()
    nonce = data.get("nonce")
    if not isinstance(nonce, str) or not re.fullmatch(r"[0-9a-f]{48}", nonce):
        raise BadRequest("Missing challenge nonce")
    return reply(packet, finish_attempt(data["device_id"], data["attempt_id"], nonce, data))


def entries(query):
    device = request.args.get("device_id")
    if device:
        query = query.filter_by(device_id=device)
    page, limit = pagination(request.args, default=20)
    result = (
        query.options(
            joinedload(EntryAttempt.user).load_only(User.username),
            joinedload(EntryAttempt.command),
        )
        .order_by(
            EntryAttempt.created_at.desc(),
            EntryAttempt.attempt_id.desc(),
            EntryAttempt.device_id.desc(),
        )
        .paginate(page=page, per_page=limit, error_out=False)
    )
    now = time.time()
    return jsonify(
        items=[row.result(now) for row in result.items],
        total=result.total,
        page=page,
        per_page=limit,
    )


@entry_bp.get("/api/resident/entries")
@jwt_required()
def personal_entries():
    return entries(EntryAttempt.query.filter_by(user_id=current_user().id))


@entry_bp.get("/api/admin/entries")
@admin_required
def all_entries():
    return entries(EntryAttempt.query)
