"""Run the human-operated rehearsal through the same loopback routes used by the portal."""

from pathlib import Path
import re
from tempfile import TemporaryDirectory
import time
import unittest
import requests

from rehearsal import DOOR, OWNER, RESIDENT, ROOT, rehearsal


class RehearsalTests(unittest.TestCase):
    def test_rehearsal_grant_appearance_relock_and_revocation(self):
        with TemporaryDirectory() as folder:
            dist = ROOT / "apps/web/dist"
            if not (dist / "index.html").is_file():
                # API-only CI runs before the web build. Exercise the same asset routing
                # with a minimal module; local builds exercise the shipped Vue entrypoint.
                dist = Path(folder)
                (dist / "assets").mkdir()
                (dist / "assets/main.js").write_text("export default 'fixture'", encoding="utf-8")
                (dist / "index.html").write_text(
                    '<script type="module" src="/assets/main.js"></script>', encoding="utf-8"
                )
            with rehearsal(dist) as demo, requests.Session() as session:
                session.trust_env = False

                def api(method, path, **kwargs):
                    reply = session.request(method, demo.url + path, timeout=5, **kwargs)
                    self.assertEqual(reply.status_code, 200, reply.text)
                    return reply

                home = api("GET", "/")
                self.assertIn("text/html", home.headers["Content-Type"])
                script = re.search(r'<script\b[^>]*\bsrc="([^"]+\.js)"', home.text)
                self.assertIsNotNone(script)
                asset = api("GET", script.group(1))
                self.assertTrue(asset.content)
                self.assertIn("javascript", asset.headers["Content-Type"])
                self.assertEqual(api("GET", "/resident").text, home.text)
                self.assertEqual(api("GET", "/admin/demo").text, home.text)
                missing = session.get(demo.url + "/api/not-a-route", timeout=5)
                self.assertEqual(missing.status_code, 404)
                self.assertIsInstance(missing.json(), dict)
                challenge = api(
                    "POST",
                    "/api/login/pre",
                    json={"username": OWNER, "password": demo.admin_password},
                ).json()
                access = api(
                    "POST",
                    "/api/login/mfa/verify",
                    json={"pre_token": challenge["pre_token"], "code": demo.totp.now()},
                ).json()
                session.headers["Authorization"] = "Bearer " + access["access_token"]
                resident = next(
                    user
                    for user in api("GET", "/api/admin/users").json()
                    if user["username"] == RESIDENT
                )
                permission = f"/api/admin/users/{resident['id']}/devices/{DOOR}"
                self.assertEqual(
                    api("GET", f"/api/admin/devices/{DOOR}/preview").headers["Content-Type"],
                    "image/jpeg",
                )
                api("PUT", permission, json={"granted": True})
                demo.scene.present.set()

                def until(read, expected):
                    deadline = time.monotonic() + 12
                    while time.monotonic() < deadline:
                        if read() == expected:
                            return
                        time.sleep(0.15)
                    self.fail(f"Timeout waiting for {expected}")

                def lock():
                    return api("GET", f"/api/admin/devices/{DOOR}/demo").json()["reported_status"]

                def latest():
                    entries = api("GET", "/api/admin/entries").json()["items"]
                    return entries[0]["status"] if entries else None

                until(lock, "UNLOCKED")
                until(latest, "executed")
                until(lock, "LOCKED")
                self.assertEqual(len(api("GET", "/api/admin/entries").json()["items"]), 1)
                demo.scene.present.clear()
                until(
                    lambda: api("GET", f"/api/admin/devices/{DOOR}/demo").json()["stage"], "waiting"
                )
                api("PUT", permission, json={"granted": False})
                demo.scene.present.set()
                until(latest, "denied")
                self.assertEqual(lock(), "LOCKED")
