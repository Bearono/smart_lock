"""Explicit adapter to an authenticated, simulated lock. No physical claims."""

from pathlib import Path
from smartlock_protocol.transport import json_object, read_limited, service_origin

import requests
from smartlock_protocol.command_auth import sign


class RemoteSimulatedActuator:
    configured = True
    execution_mode = "SIMULATED"

    def __init__(self, endpoint, secret_file, ca_bundle, session=None):
        self.endpoint = service_origin(endpoint).geturl().rstrip("/")
        self.secret = Path(secret_file).read_text().strip()
        if len(self.secret.encode()) < 32:
            raise ValueError("Simulated actuator secret is too short")
        if not ca_bundle or not Path(ca_bundle).is_file():
            raise ValueError("A trusted CA file is required")
        self.ca_bundle = str(ca_bundle)
        self.http = session or requests.Session()
        self.http.trust_env = False

    def _post(self, path, payload):
        body, headers = sign(self.secret, path, payload)
        with self.http.post(
            self.endpoint + path,
            data=body,
            headers=headers,
            verify=self.ca_bundle,
            timeout=(2, 3),
            allow_redirects=False,
            stream=True,
        ) as response:
            if response.status_code != 200:
                raise RuntimeError("Simulated actuator request failed")
            value = json_object(read_limited(response, 4096))
        if value.get("execution_mode") != "SIMULATED":
            raise ValueError("Invalid simulated actuator response")
        return value

    def execute_command(self, command):
        return self._post("/commands", command)

    def lookup_receipt(self, command):
        # Only an explicit null in a valid reply establishes absence.
        return self._post("/receipt", {"id": command["id"]})["receipt"]

    def confirm_receipt(self, command_id):
        self._post("/receipt/confirm", {"id": command_id})

    def set_state(self, target):
        raise ValueError("Simulated actuation requires a bounded command identity")

    def read_state(self):
        state = self._post("/state", {}).get("reported_status")
        if state not in ("LOCKED", "UNLOCKED", "UNKNOWN"):
            raise ValueError("Invalid simulated feedback")
        return state


def configured_actuator(environ):
    from command_executor import UnavailableActuator

    mode = environ.get("SMART_LOCK_ACTUATOR", "unavailable")
    if mode == "unavailable":
        return UnavailableActuator()
    if mode != "remote-simulator" or environ.get("SMART_LOCK_ALLOW_SIMULATED_ACTUATOR") != "true":
        raise ValueError("Unknown actuator or simulation was not explicitly enabled")
    return RemoteSimulatedActuator(
        environ["SMART_LOCK_SIMULATOR_URL"],
        environ["SMART_LOCK_SIMULATOR_SECRET_FILE"],
        environ["SMART_LOCK_CA_BUNDLE"],
    )
