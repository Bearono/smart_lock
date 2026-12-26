"""Review both positive and negative paths without requiring Docker or SDKs in backend CI."""

import base64
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[3]
with patch.object(sys, "path", [str(ROOT / "tools"), *sys.path]):
    from check_runtime import check_runtime
    from inventory import build_inputs, inventory, npm_components
    from verify_release import check_delivery, validate_operations, review, checksum, FILES, STEPS


class ReleaseReviewTests(unittest.TestCase):
    def test_service_logs_are_checked_independently_of_readiness(self):
        check_runtime("api-1 | [INFO] Serving\nweb-1 | source=proxy status=401 duration_s=0.01")
        for line in (
            "",
            "[ERROR] Control server error: read-only",
            "[warn] config",
            "dep.py:20: DeprecationWarning: legacy",
            "Traceback (most recent call last):",
        ):
            with self.assertRaises(ValueError):
                check_runtime(line)

    def test_supply_chain_is_reproducible_and_covers_both_package_managers(self):
        first = inventory()
        components = first["components"]
        self.assertEqual(inventory(), first)
        self.assertEqual(len(components), len({item["bom-ref"] for item in components}))
        for prefix in ("pkg:npm/", "pkg:pypi/", "docker:", "action:"):
            self.assertTrue(any(item["bom-ref"].startswith(prefix) for item in components))

    def test_registry_integrity_and_immutable_build_pins(self):
        item = {
            "version": "1.0.0",
            "resolved": "https://registry.npmjs.org/test/-/test-1.0.0.tgz",
            "integrity": "sha512-" + base64.b64encode(bytes(64)).decode(),
        }
        lock = {
            "lockfileVersion": 3,
            "packages": {"": {"name": "project"}, "node_modules/test": item},
        }
        self.assertEqual(len(npm_components(lock)), 1)
        for bad in ({"resolved": "https://example.invalid/file"}, {"integrity": "sha512-YWJj"}):
            with patch.dict(item, bad), self.assertRaises(ValueError):
                npm_components(lock)
        with TemporaryDirectory() as temp:
            root = Path(temp)
            docker = root / "deploy/docker/example.Dockerfile"
            job = root / ".github/workflows/check.yml"
            for file in (docker, job):
                file.parent.mkdir(parents=True)
            docker.write_text("FROM python:3.12")
            job.write_text("  - uses: actions/checkout@main")
            with self.assertRaisesRegex(ValueError, "image digest"):
                build_inputs(root)
            docker.write_text("FROM python:3.12@sha256:" + "a" * 64)
            with self.assertRaisesRegex(ValueError, "exact commit"):
                build_inputs(root)

    def test_soak_is_bound_to_source_workload_and_renewals(self):
        rows = {
            name: {"p95_ms": 500, "requests": 100}
            for name in ("alarms", "heartbeat", "transition", "history", "evidence", "status")
        }
        load = {
            "workers": 8,
            "target_seconds": 310,
            "elapsed_seconds": 310.1,
            "requests": 600,
            "requests_by_operation": rows,
            "min_renewals_per_worker": 1,
            "min_cycles_per_worker": 10,
            "passed": True,
        }
        result = {
            "source_digest": "current",
            "passed": True,
            "load": load,
            "recovery": {
                "records": {"transitions": 100},
                "checks": ["key_rotation", "quarantine", "disabled_devices"],
            },
        }
        validate_operations(result, "current")
        with self.assertRaises(ValueError):
            validate_operations(result, "other")
        for data, changes in (
            (load, {"min_renewals_per_worker": 0}),
            (rows["alarms"], {"p95_ms": 501}),
            (load, {"requests": 599}),
            (result["recovery"], {"checks": []}),
        ):
            with patch.dict(data, changes), self.assertRaises(ValueError):
                validate_operations(result, "current")

    def test_partial_or_modified_delivery_fails_offline(self):
        with TemporaryDirectory() as temp:
            directory = Path(temp)
            with self.assertRaisesRegex(ValueError, "missing files"):
                check_delivery(directory)
            for name in FILES:
                (directory / name).write_bytes(b"fixture")
            manifest = {
                "files": {name: checksum(directory / name) for name in FILES},
                "source_digest": "current",
                "passed": True,
                "steps": dict.fromkeys(STEPS),
            }
            (directory / "evidence.json").write_text(json.dumps(manifest))
            (directory / "app-debug.apk").write_bytes(b"modified")
            with self.assertRaisesRegex(ValueError, "file changed"):
                check_delivery(directory)

    def test_failure_before_install_leaves_no_delivery_and_refuses_reuse(self):
        with (
            TemporaryDirectory() as temp,
            patch("verify_release.shutil.which", return_value="/test/npm"),
        ):
            path = Path(temp) / "review"
            with patch(
                "verify_release.subprocess.run", side_effect=RuntimeError("input check failed")
            ):
                with self.assertRaisesRegex(RuntimeError, "input check failed"):
                    review(path, None)
                self.assertFalse((path / "delivery").exists())
                with self.assertRaises(FileExistsError):
                    review(path, None)
