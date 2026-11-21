"""Validate forwarding and reconnect behavior without SSH or host credentials."""

import importlib.util
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import MagicMock, call, patch


spec = importlib.util.spec_from_file_location(
    "pi_tunnel_test", Path(__file__).resolve().parents[3] / "deploy/pi_tunnel.py"
)
tunnel = importlib.util.module_from_spec(spec)
spec.loader.exec_module(tunnel)


class PiTunnelTests(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.identity = Path(self.tmp.name) / "key with spaces"
        self.identity.touch()
        self.args = [
            "pi_tunnel.py",
            "--host",
            "192.0.2.2",
            "--user",
            "operator",
            "--identity",
            str(self.identity),
        ]

    def test_selected_interface_preserves_host_verification_and_loopback_forwarding(self):
        with (
            patch("sys.argv", self.args + ["--bind-address", "192.0.2.1"]),
            patch.object(tunnel.subprocess, "call", return_value=0) as call,
        ):
            with self.assertRaises(SystemExit) as done:
                tunnel.main()
        self.assertEqual(done.exception.code, 0)
        args = call.call_args.args[0]
        self.assertEqual(args[args.index("-b") + 1], "192.0.2.1")
        self.assertEqual(args[args.index("-i") + 1], str(self.identity))
        self.assertIn("StrictHostKeyChecking=yes", args)
        self.assertIn("ConnectTimeout=10", args)
        self.assertIn("127.0.0.1:15443:127.0.0.1:5443", args)
        self.assertIn("127.0.0.1:18443:127.0.0.1:8443", args)
        self.assertEqual(args[-1], "operator@192.0.2.2")

    def test_invalid_bind_addresses_never_launch_ssh(self):
        for address in ("-Fconfig", "localhost", "0.0.0.0", "224.0.0.1", "192.0.2.1;command"):
            with (
                self.subTest(address=address),
                patch("sys.argv", self.args + ["--bind-address=" + address]),
                patch.object(tunnel.subprocess, "call") as call,
                patch("sys.stderr"),
            ):
                with self.assertRaises(SystemExit) as error:
                    tunnel.main()
                self.assertEqual(error.exception.code, 2)
                call.assert_not_called()

    def test_simulator_forwarding_requires_explicit_option_and_stays_on_loopback(self):
        for option in ([], ["--lock-simulator"]):
            with (
                patch("sys.argv", self.args + option),
                patch.object(tunnel.subprocess, "call", return_value=0) as call,
            ):
                with self.assertRaises(SystemExit):
                    tunnel.main()
            self.assertEqual(
                "127.0.0.1:19443:127.0.0.1:19443" in call.call_args.args[0], bool(option)
            )

    def test_failed_session_does_not_retry_by_default(self):
        with (
            patch("sys.argv", self.args),
            patch.object(tunnel.subprocess, "call", return_value=255) as launch,
            patch.object(tunnel.time, "sleep") as sleep,
        ):
            with self.assertRaises(SystemExit) as done:
                tunnel.main()
        self.assertEqual(done.exception.code, 255)
        launch.assert_called_once()
        sleep.assert_not_called()

    def test_reconnect_option_retries_failures_with_capped_delays(self):
        with (
            patch("sys.argv", self.args + ["--reconnect"]),
            patch.object(
                tunnel.subprocess, "call", side_effect=[255, 255, 1, 255, 255, 0]
            ) as launch,
            patch.object(tunnel.time, "sleep") as sleep,
            patch("sys.stderr"),
        ):
            with self.assertRaises(SystemExit) as done:
                tunnel.main()
        self.assertEqual(done.exception.code, 0)
        self.assertEqual(sleep.call_args_list, [call(2), call(4), call(8), call(15), call(15)])
        self.assertEqual(launch.call_count, 6)
        command = launch.call_args.args[0]
        self.assertEqual(launch.call_args_list, [call(command)] * 6)
        self.assertIn("StrictHostKeyChecking=yes", command)

    def test_reconnect_stops_on_normal_exit_or_child_interrupt(self):
        for returncode in (0, 130, -2, -1073741510, 3221225786):
            with (
                self.subTest(returncode=returncode),
                patch.object(tunnel.subprocess, "call", return_value=returncode) as launch,
                patch.object(tunnel.time, "sleep") as sleep,
            ):
                self.assertEqual(tunnel.run_tunnel(["ssh"], reconnect=True), returncode)
                launch.assert_called_once()
                sleep.assert_not_called()

    def test_interrupt_while_waiting_kills_child_and_does_not_retry(self):
        process = MagicMock()
        process.__enter__.return_value = process
        process.wait.side_effect = KeyboardInterrupt
        with (
            patch.object(tunnel.subprocess, "Popen", return_value=process) as launch,
            patch.object(tunnel.time, "sleep") as sleep,
        ):
            self.assertEqual(tunnel.run_tunnel(["ssh"], reconnect=True), 130)
        launch.assert_called_once_with(["ssh"])
        process.kill.assert_called_once_with()
        process.__exit__.assert_called_once()
        sleep.assert_not_called()

    def test_interrupt_during_backoff_stops_before_next_launch(self):
        with (
            patch.object(tunnel.subprocess, "call", return_value=255) as launch,
            patch.object(tunnel.time, "sleep", side_effect=KeyboardInterrupt) as sleep,
            patch("sys.stderr"),
        ):
            self.assertEqual(tunnel.run_tunnel(["ssh"], reconnect=True), 130)
        launch.assert_called_once()
        sleep.assert_called_once_with(2)
