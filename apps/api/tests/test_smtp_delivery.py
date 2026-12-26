"""A disposable implicit-TLS SMTP peer on loopback. No external mail service or secrets."""

from contextlib import contextmanager
from email import policy
from email.parser import BytesParser
from pathlib import Path
import secrets
from socketserver import StreamRequestHandler, TCPServer
import ssl
import sys
from tempfile import TemporaryDirectory
from threading import Thread
import time
import unittest
from unittest.mock import patch

from verify_operations import deployment
import init_local_tls
from app import db
from app.models import AlarmLog, AlarmDelivery
from app.notifications import deliver_pending, queue_alarm


class Peer(StreamRequestHandler):
    def handle(self):
        self.wfile.write(b"220 localhost\r\n")
        authenticated = False
        for line in self.rfile:
            command = line.partition(b" ")[0].strip().upper()
            if command == b"EHLO":
                reply = b"250-localhost\r\n250 AUTH PLAIN"
            elif command == b"AUTH":
                authenticated = line.startswith(b"AUTH PLAIN ")
                reply = b"235 ok" if authenticated else b"535 invalid"
            elif command in (b"MAIL", b"RCPT") and authenticated:
                reply = b"250 ok"
            elif command == b"DATA" and authenticated:
                self.wfile.write(b"354 data\r\n")
                data = []
                for part in self.rfile:
                    if part == b".\r\n":
                        break
                    data.append(part)
                if self.server.retry:
                    self.server.retry = False
                    reply = b"451 temporary private-recipient"
                else:
                    self.server.messages.append(
                        BytesParser(policy=policy.default).parsebytes(b"".join(data))
                    )
                    reply = b"250 accepted"
            elif command == b"QUIT":
                self.wfile.write(b"221 bye\r\n")
                return
            elif command == b"RSET":
                reply = b"250 ok"
            else:
                reply = b"500 unsupported"
            self.wfile.write(reply + b"\r\n")


@contextmanager
def local_mail(root, app):
    with patch.object(init_local_tls, "ROOT", root), patch.object(sys, "argv", ["init_local_tls"]):
        init_local_tls.main()
    tls = root / "deploy/tls"
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(tls / "server.crt", tls / "server.key")
    with TCPServer(("127.0.0.1", 0), Peer) as server:
        server.messages, server.retry = [], False
        server.socket = context.wrap_socket(server.socket, server_side=True)
        app.config.update(
            SMTP_SERVER="127.0.0.1",
            SMTP_PORT=server.server_address[1],
            SMTP_CA_FILE=str(tls / "ca.crt"),
            SENDER_PASSWORD=secrets.token_hex(24),
            SENDER_EMAIL="sender@example.invalid",
            RECEIVER_EMAIL="to@example.invalid",
        )
        worker = Thread(target=server.serve_forever, args=(0.05,), daemon=True)
        worker.start()
        try:
            yield server
        finally:
            server.shutdown()
            worker.join(timeout=5)


class MailTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory())).resolve()
        data = self.root / "data"
        data.mkdir()
        self.app = self.enterContext(
            deployment(data, (secrets.token_hex(32), secrets.token_hex(32)), initialize=True)
        )
        self.server = self.enterContext(local_mail(self.root, self.app))
        self.enterContext(self.app.app_context())
        alarm = AlarmLog(alarm_type="测试", message="合成事件")
        db.session.add(alarm)
        queue_alarm(alarm)
        db.session.commit()

    def test_retry_then_authenticated_delivery(self):
        self.server.retry = True
        start = time.time()
        with self.assertLogs("app.notifications", level="ERROR") as logs:
            self.assertEqual(deliver_pending(), 1)
        self.assertNotIn("private-recipient", str(logs.output))
        item = AlarmDelivery.query.one()
        self.assertEqual((item.status, item.attempts, item.lease_id), ("pending", 1, None))
        self.assertGreaterEqual(item.next_attempt_at, start + 60)
        self.assertEqual(deliver_pending(), 0)
        item.next_attempt_at = 0
        db.session.commit()
        self.assertEqual(deliver_pending(), 1)
        self.assertEqual(deliver_pending(), 0)
        item = AlarmDelivery.query.one()
        self.assertEqual((item.status, item.attempts), ("sent", 2))
        (message,) = self.server.messages
        self.assertIn("合成事件", message.get_content())
        self.assertIn("测试", message["Subject"])

    def test_untrusted_certificate_blocks_message(self):
        self.app.config["SMTP_CA_FILE"] = None
        with self.assertLogs("app.notifications", level="ERROR") as logs:
            self.assertEqual(deliver_pending(), 1)
        self.assertIn("SSLCertVerificationError", str(logs.output))
        self.assertFalse(self.server.messages)
        self.assertEqual(AlarmDelivery.query.one().status, "pending")

    def test_invalid_settings_leave_attempt_budget_and_health_untouched(self):
        heartbeat = self.root / "alive"
        cli = self.app.test_cli_runner()
        args = ["deliver-alarms", "--heartbeat", str(heartbeat)]
        for bad in ({"SENDER_PASSWORD": ""}, {"SMTP_PORT": 0}, {"RECEIVER_EMAIL": "a@b,c@d"}):
            with patch.dict(self.app.config, bad):
                result = cli.invoke(args=args)
                self.assertNotEqual(result.exit_code, 0)
                self.assertIn("Check SMTP settings", result.output)
                self.assertFalse(heartbeat.exists())
                self.assertEqual(AlarmDelivery.query.one().attempts, 0)
        self.assertEqual(cli.invoke(args=args).exit_code, 0)
        self.assertTrue(heartbeat.is_file())
        self.assertEqual(len(self.server.messages), 1)
