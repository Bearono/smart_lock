"""On-site enrollment from fresh camera frames. Candidate vectors stay on the device."""

import hashlib
import hmac
import re
import secrets
import time
from functools import partial

import numpy as np
from flask import jsonify, request
from smartlock_protocol.command_auth import signature


def template_revision(vector):
    return hashlib.sha256(np.asarray(vector, dtype="<f4").tobytes()).hexdigest()


def capture_candidate(feed, username):
    from anti_spoof import score_frame
    from face_detector import compute_embeddings
    from recognize import _get_detector, cosine_similarity
    from resource_guard import serialized_inference
    from template_store import load_templates, normalize

    @serialized_inference
    def sample(image):
        detector = _get_detector()
        faces = detector.detect(image)
        if len(faces) != 1 or not score_frame(image, detector, faces=faces) >= 0.80:
            return None
        values = compute_embeddings(image, faces)
        return normalize(values[0]["embedding"]) if len(values) == 1 else None

    vectors, images_seen = [], set()
    current = feed.latest()
    sequence = current.sequence if current else 0
    deadline = time.monotonic() + 24
    while len(vectors) < 3 and time.monotonic() < deadline:
        frame = feed.next_after(sequence, timeout=1)
        if frame is None:
            continue
        sequence = frame.sequence
        digest = hashlib.sha256(frame.image.tobytes()).digest()
        if digest in images_seen:
            continue
        vector = sample(frame.image)
        if vector is None:
            continue
        if vectors and cosine_similarity(vector, vectors[0]) < 0.90:
            raise ValueError("Enrollment subjects changed")
        vectors.append(vector)
        images_seen.add(digest)
    if len(vectors) != 3:
        raise ValueError("Three distinct live face samples are required")
    candidate = normalize(np.mean(vectors, axis=0))
    if any(
        name != username and cosine_similarity(candidate, other) >= 0.90
        for name, other in load_templates().items()
    ):
        raise ValueError("Face already registered to another account")
    # Last-frame inference or reading the template directory can finish after the budget.
    # Never stage a candidate from a request that has already timed out upstream.
    if time.monotonic() >= deadline:
        raise ValueError("Enrollment capture timed out")
    return candidate


def register_enrollment(app, camera_feed, entry_gate, transmitter):
    from paths import templates_dir
    from recognize import reload_templates
    from template_store import install_template, normalize, read_template, validate_username

    staged = {}

    def enrollment_active():
        # Called while the enrollment gate is held, including from the entry loop.
        if staged and time.monotonic() >= staged["deadline"]:
            staged.clear()
        return bool(staged)

    def reply(revision):
        response = jsonify(attempt=request.json["attempt"], revision=revision)
        response.headers["X-Enrollment-Proof"] = signature(
            transmitter.device_password,
            "RESPONSE",
            request.path,
            request.headers["X-Command-Time"],
            request.headers["X-Command-Nonce"],
            response.get_data(),
        )
        return response

    def handle(operation):
        if app.config.get("ENTRY_MODE") == "diagnostic":
            return jsonify(msg="Enrollment is paused during camera diagnostics"), 409
        data = request.get_json() or {}
        attempt = data.get("attempt")
        try:
            username = validate_username(data.get("username"))
        except ValueError:
            return jsonify(msg="Invalid enrollment account"), 400
        if (
            not isinstance(attempt, str)
            or len(attempt) != 32
            or any(c not in "0123456789abcdef" for c in attempt)
        ):
            return jsonify(msg="Invalid enrollment attempt"), 400
        if not entry_gate.acquire(timeout=2):
            return jsonify(msg="Camera is busy"), 409
        try:
            enrollment_active()
            if operation == "prepare":
                if staged:
                    if staged["attempt"] == attempt and staged["username"] == username:
                        return reply(staged["revision"])
                    return jsonify(msg="Enrollment already in progress"), 409
                vector = capture_candidate(camera_feed, username)
                revision = template_revision(normalize(normalize(vector)))
                staged.update(
                    username=username,
                    attempt=attempt,
                    vector=vector,
                    revision=revision,
                    deadline=time.monotonic() + 60,
                )
                return reply(revision)
            target = templates_dir() / f"template_{username}.npy"
            current = template_revision(read_template(target)) if target.exists() else None
            if operation == "inspect":
                return reply(current)
            expected = data.get("revision")
            if not isinstance(expected, str) or not re.fullmatch("[0-9a-f]{64}", expected):
                return jsonify(msg="Invalid enrollment revision"), 400
            if current and hmac.compare_digest(current, expected):
                if staged.get("attempt") == attempt and staged.get("username") == username:
                    staged.clear()
                reload_templates()
                return reply(current)
            if (
                staged.get("attempt") != attempt
                or staged.get("username") != username
                or not secrets.compare_digest(staged.get("revision", ""), expected)
            ):
                return jsonify(code="ENROLLMENT_EXPIRED", msg="Prepared enrollment expired"), 409
            install_template(username, staged["vector"], replace=True)
            staged.clear()
            reload_templates()
            return reply(template_revision(read_template(target)))
        except (ValueError, RuntimeError, OSError):
            return jsonify(msg="Unable to verify or install the face samples"), 422
        finally:
            entry_gate.release()

    for operation in ("prepare", "activate", "inspect"):
        app.add_url_rule(
            "/enrollment/" + operation,
            "enrollment_" + operation,
            partial(handle, operation),
            methods=["POST"],
        )
    return enrollment_active
