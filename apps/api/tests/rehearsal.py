"""Loopback-only walkthrough using a temporary backend and a synthetic presence input."""

from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from io import BytesIO
import os
from pathlib import Path
import secrets
import sys
from tempfile import TemporaryDirectory
from threading import Event, Lock
import time
from unittest.mock import patch

from flask import Flask, Response, abort, jsonify, send_from_directory
from PIL import Image, ImageDraw, ImageFont
import pyotp

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "apps/api"))
from app import create_app, db
from app.models import Device, DeviceProvisioning, FaceEnrollment, MFACredential, User
from app.passwords import hash_password
from app.security_store import _cipher
from loopback import serve

# Isolated test harness composes the same device transport, executor and bolt store as deployments.
sys.path.extend(str(ROOT / "apps" / part) for part in ("device", "lock_sim"))
from automatic_entry import EntryWorker
from command_executor import CommandExecutor
from command_guard import register_command_guard
from live_camera import CameraFeed
from runtime import CommandWorker, HeartbeatWorker
from state import StateStore
from transmit import NetworkTransmitter

DOOR = "demo_door"
OWNER = "demo_admin"
RESIDENT = "demo_resident"


class Scene:
    capture_timeout = 1

    def __init__(self):
        self.present = Event()

    def capture_frame(self):
        return self.present.is_set()

    def close(self):
        pass


class SimulatedBolt:
    configured = True
    execution_mode = "SIMULATED"

    def __init__(self, store):
        self.store = store

    def read_state(self):
        return self.store.read()["reported_status"]

    def execute_command(self, command):
        return self.store.execute(command)


def preview_card(present):
    canvas = Image.new("RGB", (640, 480), "#172633")
    draw = ImageDraw.Draw(canvas)
    draw.rounded_rectangle((32, 32, 608, 448), radius=24, outline="#78909e", width=2)
    draw.text((58, 58), "SOFTWARE REHEARSAL", font=ImageFont.load_default(size=24), fill="#d6eaf5")
    draw.ellipse((58, 216, 90, 248), fill="#7edcbb" if present else "#8298a5")
    draw.text(
        (108, 209),
        "Resident in view" if present else "No resident in view",
        font=ImageFont.load_default(size=36),
        fill="white",
    )
    draw.text(
        (58, 382), "Synthetic camera input", font=ImageFont.load_default(size=20), fill="#c2d4dd"
    )
    output = BytesIO()
    canvas.save(output, format="JPEG", quality=80)
    return output.getvalue()


def device_app(transport, feed, entry, bolt):
    device = Flask("rehearsal-device")
    device.config["TRUSTED_HOSTS"] = ["127.0.0.1"]
    register_command_guard(device, transport)
    cards = {present: preview_card(present) for present in (False, True)}

    @device.post("/entry/preview")
    def preview():
        frame = feed.latest()
        if not frame:
            abort(503)
        return Response(
            cards[frame.image],
            mimetype="image/jpeg",
            headers={
                "Cache-Control": "no-store",
                "X-Captured-At": str(frame.captured_at),
                "X-Frame-Sequence": str(frame.sequence),
            },
        )

    @device.post("/entry/status")
    def status():
        return jsonify(
            stage=entry.stage,
            observed_at=time.time(),
            execution_mode=bolt.execution_mode,
            reported_status=bolt.read_state(),
        )

    return device


@dataclass
class Rehearsal:
    url: str
    scene: Scene
    admin_password: str
    resident_password: str
    totp: pyotp.TOTP


@contextmanager
def rehearsal(dist):
    if not (dist / "index.html").is_file():
        raise SystemExit("请先构建网页：python manage.py web-build")
    with TemporaryDirectory(prefix="smartlock-rehearsal-") as folder, ExitStack() as stack:
        root = Path(folder)
        stack.enter_context(
            patch.dict(
                os.environ,
                {
                    "SMART_LOCK_ENV": "development",
                    "DEVICE_STATE_DIR": str(root / "device"),
                    "NO_PROXY": "127.0.0.1,localhost",
                    "no_proxy": "127.0.0.1,localhost",
                },
            )
        )
        backend = create_app(
            dict(
                TESTING=True,
                DEPLOYMENT_ENV="development",
                ALLOW_DEMO_DEVICES=False,
                TRUSTED_HOSTS=["127.0.0.1"],
                TRUST_PROXY=False,
                SECRET_KEY=secrets.token_hex(32),
                JWT_SECRET_KEY=secrets.token_hex(32),
                SQLALCHEMY_DATABASE_URI="sqlite:///" + (root / "backend.db").as_posix(),
                UPLOAD_FOLDER=str(root / "captures"),
                JWT_COOKIE_SECURE=False,
                SENDER_EMAIL="",
                RECEIVER_EMAIL="",
            )
        )

        def close_db():
            with backend.app_context():
                db.session.remove()
                db.engine.dispose()

        stack.callback(close_db)

        @backend.get("/<path:route>")
        def web_client(route=""):
            if route.partition("/")[0] in ("", "resident", "admin", "guest", "dashboard"):
                return send_from_directory(dist, "index.html")
            if route.startswith("assets/") or route == "favicon.ico":
                return send_from_directory(dist, route)
            abort(404)

        # Production serves the SPA through nginx. The rehearsal shares a single origin
        # and uses its existing root route for the built client instead of the API banner.
        backend.view_functions["video.index"] = web_client
        url = stack.enter_context(serve(backend))
        scene = Scene()
        feed = CameraFeed(scene)
        bolt = SimulatedBolt(StateStore(root / "lock.db"))
        secret, revision = secrets.token_hex(32), secrets.token_hex(32)
        transport = NetworkTransmitter(url, DOOR, secret)
        entry = EntryWorker(feed, transport, Lock(), int, lambda _: (RESIDENT, 1.0, 1.0, revision))
        device_url = stack.enter_context(serve(device_app(transport, feed, entry, bolt)))
        demo = Rehearsal(
            url,
            scene,
            secrets.token_urlsafe(14),
            secrets.token_urlsafe(14),
            pyotp.TOTP(pyotp.random_base32()),
        )
        with backend.app_context():
            admin = User(
                username=OWNER,
                role="admin",
                status="approved",
                password_hash=hash_password(demo.admin_password),
            )
            resident = User(
                username=RESIDENT,
                role="user",
                status="approved",
                password_hash=hash_password(demo.resident_password),
            )
            db.session.add_all(
                [
                    admin,
                    resident,
                    Device(device_id=DOOR, display_name="演练正门"),
                    DeviceProvisioning(
                        device_id=DOOR,
                        service_url=device_url,
                        enabled=True,
                        encrypted_password=_cipher().encrypt(secret.encode()),
                    ),
                ]
            )
            db.session.flush()
            db.session.add_all(
                [
                    MFACredential(
                        user_id=admin.id,
                        credential_type="totp",
                        credential_data=demo.totp.secret,
                        is_active=True,
                    ),
                    FaceEnrollment(
                        user_id=resident.id,
                        device_id=DOOR,
                        status="completed",
                        revision=revision,
                        template_name=RESIDENT,
                    ),
                ]
            )
            db.session.commit()
        executor = CommandExecutor(transport, bolt, root / "device" / "executions.db")
        commands = CommandWorker(executor, interval=0.4)
        heartbeat = HeartbeatWorker(transport, feed, interval=2, actuator=bolt)
        feed.start()
        stack.callback(feed.close)
        entry.start(root / "device")
        stack.callback(entry.stop)
        commands.start()
        stack.callback(commands.stop)
        heartbeat.start()
        stack.callback(heartbeat.stop)
        yield demo


def main():
    with rehearsal(ROOT / "apps/web/dist") as demo:
        print(
            f"电脑彩排  {demo.url}\n管理员  {OWNER} / {demo.admin_password}\n住户    {RESIDENT} / {demo.resident_password}"
        )
        print(
            "在浏览器用管理员登录，打开「住户与权限」，给 demo_resident 授予「演练正门」的权限，再打开「门口实况」。"
        )
        print("终端命令：code 查看管理员动态码，enter 模拟住户入镜，leave 离开画面，quit 退出。")
        try:
            while True:
                command = input("> ").strip().lower()
                if command == "quit":
                    break
                if command == "enter":
                    demo.scene.present.set()
                    print("住户已入镜，请查看门口实况。")
                elif command == "leave":
                    demo.scene.present.clear()
                    print("画面已清空。等实况恢复为等待状态后，可以再次入镜。")
                elif command == "code":
                    print(demo.totp.now())
                else:
                    print("可用命令：enter、leave、code、quit。")
        except (EOFError, KeyboardInterrupt):
            pass


if __name__ == "__main__":
    main()
