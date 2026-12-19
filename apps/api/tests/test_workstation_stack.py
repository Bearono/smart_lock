"""Exercise the workstation lifecycle without a Docker daemon or real deployment files."""

import importlib.util
from pathlib import Path
from tempfile import TemporaryDirectory
import subprocess
import sys
import unittest
from unittest.mock import patch

spec = importlib.util.spec_from_file_location(
    "workstation_stack", Path(__file__).resolve().parents[3] / "deploy/stack.py"
)
stack = importlib.util.module_from_spec(spec)
spec.loader.exec_module(stack)


class WorkstationStackTests(unittest.TestCase):
    def setUp(self):
        self.initialized = "exited/0"
        self.notifications = ""
        self.legacy = ""
        self.commands = []
        self.enterContext(
            patch.object(stack, "ROOT", Path(self.enterContext(TemporaryDirectory())))
        )
        self.enterContext(patch.dict("os.environ", {"SMART_LOCK_VERIFICATION_DIR": "verification"}))
        self.enterContext(patch.object(stack, "REQUIRED_FILES", ()))
        self.enterContext(patch.object(stack, "output", side_effect=self.docker_output))
        self.launch = self.enterContext(
            patch.object(stack, "run", side_effect=self.commands.append)
        )

    def docker_output(self, command):
        if command[:2] == ["docker", "ps"]:
            self.assertIn("label=com.docker.compose.project=smart-lock", command)
            self.assertIn("label=com.docker.compose.service=tls", command)
            return self.legacy
        return {"init": self.initialized, "notifications": self.notifications}[command[-1]]

    def find_command(self, operation, service):
        matches = [cmd for cmd in self.commands if operation in cmd and service in cmd]
        self.assertEqual(len(matches), 1, (operation, service, self.commands))
        return matches[0]

    def test_daily_start_reuses_initialized_database(self):
        stack.start(build=False)
        web = self.find_command("up", "web")
        self.assertIn("--no-deps", web)
        self.assertIn("backend", web)
        self.assertIn("--wait", web)
        self.assertIn("smart-lock-arm-simulator", self.find_command("up", "lock-sim"))
        self.assertFalse(
            any("build" in cmd or "stop" in cmd or "init" in cmd for cmd in self.commands)
        )

    def test_first_start_and_upgrade_quiesce_writers_for_schema_changes(self):
        for state, build, worker in [
            ("", False, ""),
            ("exited/1", False, ""),
            ("exited/0", True, "worker-id"),
        ]:
            with self.subTest(state=state, build=build):
                self.commands.clear()
                self.initialized, self.notifications = state, worker
                stack.start(build=build)
                stop = self.find_command("stop", "backend")
                self.assertIn("notifications", stop)
                up = self.find_command("up", "web")
                self.assertNotIn("--no-deps", up)
                self.assertIn("--wait", up)
                self.assertLess(self.commands.index(stop), self.commands.index(up))
                if worker:
                    restore = self.find_command("up", "notifications")
                    self.assertLess(self.commands.index(up), self.commands.index(restore))
                else:
                    self.assertFalse(
                        any("up" in cmd and "notifications" in cmd for cmd in self.commands)
                    )

    def test_old_proxy_removed_only_after_successful_gateway_check(self):
        self.legacy = "old-proxy-id"
        stack.start(build=False)
        stop = self.commands.index(["docker", "stop", self.legacy])
        up = self.find_command("up", "web")
        self.assertIn("--wait", up)
        self.assertLess(stop, self.commands.index(up))
        self.assertLess(self.commands.index(up), self.commands.index(["docker", "rm", self.legacy]))

        def fail_gateway(command):
            self.commands.append(command)
            if "up" in command and "web" in command:
                raise subprocess.CalledProcessError(1, command)

        self.commands.clear()
        self.launch.side_effect = fail_gateway
        with self.assertRaises(subprocess.CalledProcessError):
            stack.start(build=False)
        self.assertFalse(any("rm" in cmd and self.legacy in cmd for cmd in self.commands))

    def test_status_and_stop_apply_to_both_explicit_projects(self):
        for action, operation in [("status", "ps"), ("stop", "stop")]:
            with (
                self.subTest(action=action),
                patch.object(sys, "argv", ["stack.py", action]),
                patch.object(
                    subprocess, "run", return_value=subprocess.CompletedProcess([], 0)
                ) as run,
            ):
                self.assertEqual(stack.main(), 0)
                commands = [call.args[0] for call in run.call_args_list]
                projects = [cmd[cmd.index("-p") + 1] for cmd in commands]
                self.assertCountEqual(projects, ["smart-lock", "smart-lock-arm-simulator"])
                for cmd in commands:
                    self.assertIn(operation, cmd)
                self.assertIn("notifications", commands[projects.index("smart-lock")])
