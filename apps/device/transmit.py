import base64
import os
import time
from pathlib import Path
from threading import RLock

import requests
from requests import HTTPError

from smartlock_protocol.v2 import SecureResponse
from smartlock_protocol.v3 import Envelope as SecureEnvelope, Client as Spake2Client


class NetworkTransmitter:
    def __init__(self, remote_url, device_id=None, device_password=None):
        self.remote_url = remote_url.rstrip("/")
        self.device_id = device_id or os.getenv("SMART_LOCK_DEVICE_ID", "door_01")
        self.device_password = device_password or os.getenv(
            "SMART_LOCK_DEVICE_PASSWORD",
            "ChangeMe-Spake2-Device-Password",
        )
        if not device_password and os.getenv("SMART_LOCK_DEVICE_PASSWORD_FILE"):
            self.device_password = (
                Path(os.environ["SMART_LOCK_DEVICE_PASSWORD_FILE"]).read_text().strip()
            )
        if os.getenv("SMART_LOCK_ENV") == "production":
            if not self.remote_url.startswith("https://"):
                raise ValueError("Production device requires a verified HTTPS backend")
            if (
                len(self.device_password.encode()) < 32
                or self.device_password == "ChangeMe-Spake2-Device-Password"
            ):
                raise ValueError(
                    "Production requires an independent device secret of at least 32 bytes"
                )
            if os.getenv("SMART_LOCK_ALLOW_TEST_IMAGES", "false").lower() == "true":
                raise ValueError("Production forbids test-image fallback")
        self.security_session = None
        self.ca_bundle = os.getenv("SMART_LOCK_CA_BUNDLE") or True
        self._session_lock = RLock()

    def _post(self, endpoint, body):
        response = requests.post(
            self.remote_url + endpoint,
            json=body,
            timeout=10,
            verify=self.ca_bundle,
            allow_redirects=False,
        )
        if 300 <= response.status_code < 400:
            raise ValueError("Unexpected redirect from device backend")
        return response

    def _ensure_secure_session(self):
        if self.security_session and self.security_session.expires_at > time.time() + 10:
            return self.security_session

        client = Spake2Client(self.device_id, self.device_password)
        state, start_msg = client.begin()
        response = self._post("/api/security/spake2/start", start_msg)
        response.raise_for_status()
        session = client.finish(state, response.json())
        confirmation = self._post("/api/security/spake2/confirm", client.confirmation(session))
        confirmation.raise_for_status()
        client.confirm(session, confirmation.json())
        self.security_session = session
        return self.security_session

    def _send_secure(self, endpoint, data_dict, unlock_token=None):
        for attempt in range(2):
            with self._session_lock:
                session = self._ensure_secure_session()
            packet = SecureEnvelope.seal(
                session, data_dict, endpoint=endpoint, unlock_token=unlock_token
            )
            response = self._post(endpoint, packet)
            try:
                payload = response.json()
            except ValueError:
                response.raise_for_status()
                raise ValueError("Backend returned invalid JSON")
            if not isinstance(payload, dict):
                raise ValueError("Backend returned a non-object response")
            # Only this rejection guarantees the business operation was not executed.
            if (
                attempt == 0
                and response.status_code == 401
                and payload.get("code") == "SECURITY_SESSION_INVALID"
            ):
                with self._session_lock:
                    if self.security_session is session:
                        self.security_session = None
                continue
            response.raise_for_status()
            if payload.get("status") == "error":
                raise ValueError(payload.get("msg") or "Backend rejected secure request")
            if endpoint in (
                "/api/lock/sync",
                "/api/device/entry/challenge",
                "/api/device/entry/result",
            ):
                payload = SecureResponse.verify(session, packet["header"], endpoint, payload)
            return payload

    def entry_challenge(self, attempt_id):
        return self._send_secure("/api/device/entry/challenge", {"attempt_id": attempt_id})

    def entry_result(self, attempt_id, nonce, outcome):
        return self._send_secure(
            "/api/device/entry/result",
            {
                "attempt_id": attempt_id,
                "nonce": nonce,
                **outcome,
            },
        )

    def _send_encrypted(self, endpoint, data_dict, unlock_token=None):
        try:
            return self._send_secure(endpoint, data_dict, unlock_token=unlock_token)
        except HTTPError as exc:
            response = exc.response
            if response is not None:
                try:
                    payload = response.json()
                except ValueError:
                    payload = {"msg": response.text or str(exc)}
                if not isinstance(payload, dict):
                    payload = {"msg": "Backend rejected request"}
                payload["status"] = "error"
                payload["http_status"] = response.status_code
                return payload

            return {"status": "error", "msg": str(exc), "http_status": 502}
        except (requests.RequestException, ValueError, KeyError, TypeError) as exc:
            return {"status": "error", "msg": str(exc), "http_status": 502}

    def upload_image(self, frame):
        import cv2

        success, buffer = cv2.imencode(".jpg", frame)
        if not success:
            return {"status": "error", "msg": "Failed to encode image"}

        img_base64 = base64.b64encode(buffer).decode("utf-8")
        data = {
            "type": "image_upload",
            "image": img_base64,
            "timestamp": int(time.time()),
        }
        return self._send_encrypted("/api/secure/upload", data)

    def heartbeat(self, lock_status, **status):
        return self._send_secure(
            "/api/device/heartbeat", dict(status, device_id=self.device_id, lock_status=lock_status)
        )

    def sync_lock(self):
        return self._send_secure("/api/lock/sync", {"device_id": self.device_id})

    def acknowledge_command(
        self,
        command_id,
        status,
        reported_status=None,
        failure_reason=None,
        execution_mode="UNKNOWN",
        executed_at=None,
    ):
        return self._send_secure(
            "/api/lock/ack",
            dict(
                device_id=self.device_id,
                command_id=command_id,
                status=status,
                reported_status=reported_status,
                failure_reason=failure_reason,
                executed_at=executed_at,
                execution_mode=execution_mode,
            ),
        )
