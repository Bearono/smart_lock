"""Resident access and administrator-supervised camera enrollment."""

from datetime import datetime, timedelta
import hmac
import re
import uuid

import requests
from flask import Blueprint, abort, jsonify, request
from flask_jwt_extended import jwt_required, verify_jwt_in_request
from smartlock_protocol.command_auth import signature
from smartlock_protocol.transport import json_object, read_limited
from sqlalchemy.exc import IntegrityError

from app.authenticators import lock_account
from app.device_commands import signed_command
from app.extensions import db
from app.models import (
    AccessLog,
    Device,
    DeviceGrant,
    DeviceProvisioning,
    FaceEnrollment,
    FaceEnrollmentRequest,
    MFACredential,
    User,
)
from app.permissions import current_user
from app.provisioning import device_password, validate_device_id
from app.routes.admin import admin_required
from app.time_contract import timestamp
from app.validation import valid_row_id, validate_username

enrollments_bp = Blueprint("enrollments", __name__)


def resident():
    user = current_user()
    if user.role != "user":
        abort(403, description="Resident account required")
    return user


def door_names(ids):
    return {
        door.device_id: door.display_name or door.device_id
        for door in Device.query.filter(Device.device_id.in_(ids)).all()
    }


def enrollment_status(row):
    if row.status == "capturing" and row.updated_at < datetime.now() - timedelta(minutes=2):
        return "failed"
    return row.status


@enrollments_bp.get("/resident/overview")
@jwt_required()
def resident_overview():
    user = resident()
    pending = db.session.get(FaceEnrollmentRequest, user.id)
    grants = {d.device_id for d in DeviceGrant.query.filter_by(user_id=user.id)}
    rows = {r.device_id: r for r in FaceEnrollment.query.filter_by(user_id=user.id)}
    ids = sorted(grants | rows.keys())
    names = door_names(ids)
    locked = {
        device_id
        for (device_id,) in db.session.query(MFACredential.device_id).filter_by(
            user_id=user.id, credential_type="device", is_locked=True
        )
    }
    enabled = {
        p.device_id
        for p in DeviceProvisioning.query.filter(
            DeviceProvisioning.device_id.in_(ids), DeviceProvisioning.enabled.is_(True)
        )
    }
    return jsonify(
        doors=[
            dict(
                device_id=i,
                display_name=names.get(i, i),
                granted=i in grants and i in enabled,
                enabled=i in enabled,
                locked=i in locked,
                enrolled=bool(rows[i].revision) if i in rows else False,
                enrollment_status=enrollment_status(rows[i]) if i in rows else "none",
                request_ref=rows[i].updated_at.isoformat()
                if i in rows and rows[i].status == "requested"
                else None,
            )
            for i in ids
        ],
        pending_request=bool(pending),
        request_ref=pending.requested_at.isoformat() if pending else None,
    )


@enrollments_bp.post("/resident/enrollments")
@jwt_required()
def request_enrollment():
    user = resident()
    lock_account(user.id)
    db.session.refresh(user)
    if user.status != "approved":
        abort(403, description="Approved resident required")
    door = (request.get_json() or {}).get("device_id")
    if door is None:
        assigned_request = FaceEnrollment.query.filter_by(
            user_id=user.id, status="requested"
        ).first()
        jobs = FaceEnrollment.query.filter_by(user_id=user.id).filter(
            FaceEnrollment.status.in_(("activating", "capturing"))
        )
        if any(enrollment_status(job) != "failed" for job in jobs):
            abort(409, description="Registration in progress")
        if not assigned_request and not db.session.get(FaceEnrollmentRequest, user.id):
            db.session.add(FaceEnrollmentRequest(user_id=user.id))
    else:
        if not validate_device_id(door):
            abort(400, description="Invalid device ID")
        row = db.session.get(FaceEnrollment, (user.id, door))
        if not row and not db.session.get(DeviceGrant, (user.id, door)):
            abort(403, description="Door not assigned")
        provision = db.session.get(DeviceProvisioning, door)
        if not provision or not provision.enabled:
            abort(409, description="Device disabled")
        if not row:
            db.session.add(FaceEnrollment(user_id=user.id, device_id=door))
        elif row.status in ("activating", "capturing") and enrollment_status(row) != "failed":
            abort(409, description="Registration in progress")
        else:
            row.status = "requested"
        FaceEnrollmentRequest.query.filter_by(user_id=user.id).delete()
    db.session.commit()
    return jsonify(status="requested")


@enrollments_bp.post("/resident/enrollments/cancel")
@jwt_required()
def cancel_request():
    return close_request(resident().id, "ENROLLMENT_CANCELLED")


@enrollments_bp.post("/admin/enrollments/decline")
@admin_required
def decline_request():
    return close_request(request.get_json().get("user_id"), "ENROLLMENT_DECLINED")


def close_request(user_id, action):
    data = request.get_json()
    door, ref = data.get("device_id"), data.get("request_ref")
    if (
        not valid_row_id(user_id)
        or not isinstance(ref, str)
        or (door is not None and not validate_device_id(door))
    ):
        abort(400, description="Invalid enrollment request")
    lock_account(user_id)
    actor = current_user().username
    user = db.session.get(User, user_id)
    if not user:
        abort(404, description="User not found")
    # A stale browser tab must never close a newer request or cancel a capture.
    if door is None:
        pending = db.session.get(FaceEnrollmentRequest, user_id)
        if not pending or pending.requested_at.isoformat() != ref:
            abort(409, description="Enrollment request changed")
        db.session.delete(pending)
    else:
        row = db.session.get(FaceEnrollment, (user_id, door))
        if not row or row.status != "requested" or row.updated_at.isoformat() != ref:
            abort(409, description="Enrollment request changed")
        row.status = "completed" if row.revision else "none"
    db.session.add(AccessLog(action=f"{action}:{user.username}", username=actor, device_id=door))
    db.session.commit()
    return jsonify(status="closed")


@enrollments_bp.get("/admin/enrollments")
@admin_required
def list_enrollments():
    target = request.args.get("user_id", type=int)
    if "user_id" in request.args and (
        not valid_row_id(target) or len(request.args.getlist("user_id")) != 1
    ):
        abort(400, description="Invalid user_id")
    records = db.session.query(FaceEnrollment, User.username).join(User)
    waiting = db.session.query(FaceEnrollmentRequest, User.username).join(User)
    if target is not None:
        records = records.filter(FaceEnrollment.user_id == target)
        waiting = waiting.filter(FaceEnrollmentRequest.user_id == target)
    records = records.all()
    names = door_names([r.device_id for r, _ in records])
    items = [
        dict(
            user_id=r.user_id,
            username=name,
            device_id=r.device_id,
            display_name=names.get(r.device_id, r.device_id),
            enrolled=bool(r.revision),
            status=enrollment_status(r),
            resume_attempt=r.attempt if r.status == "activating" else None,
            request_ref=r.updated_at.isoformat() if r.status == "requested" else None,
            updated_at=timestamp(r.updated_at),
        )
        for r, name in records
    ]
    items.extend(
        dict(
            user_id=r.user_id,
            username=name,
            device_id=None,
            display_name=None,
            enrolled=False,
            status="requested",
            request_ref=r.requested_at.isoformat(),
            updated_at=timestamp(r.requested_at),
        )
        for r, name in waiting
    )
    return jsonify(items=sorted(items, key=lambda r: r["updated_at"], reverse=True))


class PreparationExpired(ValueError):
    """Only an explicit expiry reply allows a fresh capture after activation started."""


def device_operation(device_id, origin, operation, payload):
    path = "/enrollment/" + operation
    secret = device_password(device_id)
    body, headers = signed_command(device_id, path, payload)
    db.session.rollback()
    with requests.post(
        origin + path,
        data=body,
        headers=headers,
        allow_redirects=False,
        stream=True,
        timeout=(3, 32 if operation == "prepare" else 8),
    ) as result:
        if result.status_code == 409:
            conflict = json_object(read_limited(result, 4096))
            # Older devices reported the message without a machine-readable code.
            if (
                conflict.get("code") == "ENROLLMENT_EXPIRED"
                or conflict.get("msg") == "Prepared enrollment expired"
            ):
                raise PreparationExpired()
        result.raise_for_status()
        if result.status_code != 200:
            raise ValueError("Unexpected enrollment response")
        raw = read_limited(result, 4096)
        supplied = result.headers.get("X-Enrollment-Proof", "")
    proof = signature(
        secret,
        "RESPONSE",
        path,
        headers["X-Command-Time"],
        headers["X-Command-Nonce"],
        raw,
    )
    if not re.fullmatch("[0-9a-f]{64}", supplied) or not hmac.compare_digest(supplied, proof):
        raise ValueError("Invalid device response")
    reply = json_object(raw)
    if reply.get("attempt") != payload["attempt"]:
        raise ValueError("Incorrect enrollment attempt")
    revision = reply.get("revision")
    if not isinstance(revision, str) or not re.fullmatch("[a-f0-9]{64}", revision):
        raise ValueError("No verified template")
    return revision


def active_job(user_id, door, attempt):
    lock_account(user_id)
    verify_jwt_in_request()
    row = db.session.get(FaceEnrollment, (user_id, door), populate_existing=True)
    provision = db.session.get(DeviceProvisioning, door, populate_existing=True)
    if (
        not row
        or row.attempt != attempt
        or enrollment_status(row) not in ("capturing", "activating", "completed")
        or not provision
        or not provision.enabled
        or db.session.get(User, user_id, populate_existing=True).status != "approved"
    ):
        abort(409, description="Enrollment is no longer active")
    return row


@enrollments_bp.post("/admin/enrollments/start")
@admin_required
def start_enrollment():
    return supervise(importing=False)


@enrollments_bp.post("/admin/enrollments/import")
@admin_required
def import_enrollment():
    return supervise(importing=True)


def supervise(*, importing):
    data = request.get_json() or {}
    user_id, door = data.get("user_id"), data.get("device_id")
    if not valid_row_id(user_id) or not validate_device_id(door):
        abort(400, description="User and device IDs are required")
    actor = current_user().username
    lock_account(user_id)
    user = db.session.get(User, user_id)
    provision = db.session.get(DeviceProvisioning, door)
    if not user or user.status != "approved" or not provision or not provision.enabled:
        abort(409, description="Approved resident and enabled door required")
    username, origin = user.username, provision.service_url
    row = db.session.get(FaceEnrollment, (user_id, door))
    if "resume_attempt" in data:
        if (
            importing
            or not row
            or not row.attempt
            or data["resume_attempt"] != row.attempt
            or row.status not in ("activating", "completed")
        ):
            abort(409, description="Enrollment is no longer active")
        if row.status == "completed":
            return jsonify(status="completed", enrolled=True)
    if importing and row and row.status == "activating":
        abort(409, description="Confirm pending activation first")
    if not row:
        row = FaceEnrollment(user_id=user_id, device_id=door)
        db.session.add(row)
    if row.status == "capturing" and enrollment_status(row) == "capturing":
        abort(409, description="Enrollment already in progress")
    template_name = row.template_name or username
    if importing and "template_name" in data:
        selected = validate_username(data["template_name"])
        if row.template_name and selected != row.template_name:
            abort(409, description="This resident already has a template assigned to this door")
        template_name = selected
    row.template_name = template_name
    resume = row.status == "activating" and not importing
    if not resume:
        row.attempt, row.status, row.candidate = uuid.uuid4().hex, "capturing", None
    attempt, candidate = row.attempt, row.candidate
    payload = {"username": template_name, "attempt": attempt}
    try:
        # Transfer the general request to its door atomically. A later
        # cancellation cannot claim success once camera work has begun.
        if not resume:
            FaceEnrollmentRequest.query.filter_by(user_id=user_id).delete()
        db.session.commit()
    except IntegrityError:
        db.session.rollback()
        abort(409, description="Template is already assigned to another resident")
    try:
        if importing:
            candidate = device_operation(door, origin, "inspect", payload)
        else:
            if not resume:
                candidate = device_operation(door, origin, "prepare", payload)
                row = active_job(user_id, door, attempt)
                row.status, row.candidate = "activating", candidate
                db.session.commit()
            installed = device_operation(
                door, origin, "activate", {**payload, "revision": candidate}
            )
            if installed != candidate:
                raise ValueError("Installed enrollment did not match")
    except (requests.RequestException, ValueError) as exc:
        row = active_job(user_id, door, attempt)
        if row.status == "completed":
            return jsonify(status="completed", enrolled=True)
        # A lost activation reply is recoverable: retry the same prepared revision.
        if row.status != "activating" or isinstance(exc, PreparationExpired):
            row.status, row.candidate = "failed", None
            if not row.revision:
                row.template_name = None
        db.session.commit()
        return jsonify(msg="Camera enrollment was not confirmed; check the camera and retry"), 503
    row = active_job(user_id, door, attempt)
    if row.status == "completed":
        return jsonify(status="completed", enrolled=True)
    row.revision, row.candidate, row.status = candidate, None, "completed"
    action = "ENROLLMENT_IMPORTED" if importing else "ENROLLMENT_COMPLETED"
    db.session.add(AccessLog(action=f"{action}:{username}", username=actor, device_id=door))
    db.session.commit()
    return jsonify(status="completed", enrolled=True)
