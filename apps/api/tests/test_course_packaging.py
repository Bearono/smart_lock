"""Course release must include new clients without leaking SDKs or local keys."""

import importlib.util
import os
import hashlib
import json
from pathlib import Path
import subprocess
import sqlite3
from contextlib import closing
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
import zipfile

ROOT = Path(__file__).resolve().parents[3]
SPEC = importlib.util.spec_from_file_location(
    "course_package_release", ROOT / "tools/package_release.py"
)
PACKAGE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(PACKAGE)


class CoursePackagingTests(unittest.TestCase):
    def test_docker_review_uses_only_matching_sources_and_always_cleans_its_project(self):
        with patch.object(sys, "path", [str(ROOT / "tools"), *sys.path]):
            import verify_docker

        with TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            stage = root / "stage"
            stage.mkdir()
            (root / ".env").write_text("operator-only", encoding="utf-8")
            (root / "compose.yaml").write_bytes(b"services: {}")
            with patch.object(verify_docker, "ROOT", root):
                files = {"compose.yaml": hashlib.sha256(b"services: {}").hexdigest()}
                verify_docker.snapshot(stage, files)
                self.assertEqual(list(stage.iterdir()), [stage / "compose.yaml"])
                (root / "compose.yaml").write_bytes(b"changed")
                with self.assertRaisesRegex(ValueError, "changed"):
                    verify_docker.snapshot(stage, files)

            def run(*args, capture=False):
                commands.append(args)
                if capture:
                    return "0.0.0.0:19443"

            commands = []
            with self.assertRaisesRegex(ValueError, "loopback"):
                verify_docker.check_simulator(run, "fixture-project", "fixture:test", root, stage)
            self.assertEqual(commands[-1][:4], ("docker", "compose", "-p", "fixture-project"))
            self.assertEqual(commands[-1][-2:], ("down", "--volumes"))
            self.assertFalse(any("tools/verify_lock_sim.py" in cmd for cmd in commands))

    def test_android_build_validates_endpoint_before_packaging(self):
        spec = importlib.util.spec_from_file_location(
            "android_build", ROOT / "apps/android/build_sdk.py"
        )
        build = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(build)
        self.assertEqual(
            build.validate_endpoint("https://LOCK.example:443/"), "https://lock.example"
        )
        self.assertEqual(build.validate_endpoint("https://[::1]:8443/"), "https://[::1]:8443")
        for value in (
            "http://lock",
            "https://@lock",
            "https://lock:",
            "https://lock?",
            "https://lock#",
            "https://lock:0",
            "https://lock:65536",
            "https://bad host",
            "https://bad_host",
            "https://lock/a",
            "https://lock\n.example",
        ):
            with self.subTest(value=value), self.assertRaises(ValueError):
                build.validate_endpoint(value)

    def test_rejected_pad_export_never_publishes_a_model_or_blocks_retry(self):
        spec = importlib.util.spec_from_file_location("course_pad", ROOT / "deploy/export_pad.py")
        pad = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(pad)
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            output = root / "models"

            def invalid(cache, staging):
                (staging / "minifasnet-v2.onnx").write_bytes(b"partial")
                raise ValueError("parity failed")

            def valid(cache, staging):
                for name in ("minifasnet-v2.onnx", "MINIFASNET-LICENSE", "pad-export.json"):
                    (staging / name).write_bytes(b"fixture")
                return {"parity_passed": True}

            with (
                patch.object(
                    sys,
                    "argv",
                    ["export_pad", "--cache", str(root / "cache"), "--output", str(output)],
                ),
                patch.object(pad, "ASSETS", {}),
            ):
                with (
                    patch.object(pad, "export", side_effect=invalid),
                    self.assertRaisesRegex(ValueError, "parity"),
                ):
                    pad.main()
                self.assertEqual(list(output.iterdir()), [])
                with patch.object(pad, "export", side_effect=valid):
                    pad.main()
                self.assertEqual((output / "minifasnet-v2.onnx").read_bytes(), b"fixture")

    def test_backup_is_retryable_and_only_keeps_referenced_legacy_photos(self):
        spec = importlib.util.spec_from_file_location("course_backup", ROOT / "deploy/backup.py")
        backup = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(backup)
        with TemporaryDirectory() as tmp:
            source = Path(tmp) / "data"
            folder = source / "captures"
            folder.mkdir(parents=True)
            archive = Path(tmp) / "snapshot.zip"
            old, migrated, orphan = [c * 32 + ".jpg" for c in "abc"]
            with closing(sqlite3.connect(source / "smart_lock.db")) as con, con:
                con.execute("CREATE TABLE media_assets(filename TEXT, encrypted_content BLOB)")
                con.executemany(
                    "INSERT INTO media_assets VALUES (?,?)", [(old, None), (migrated, b"stored")]
                )
            for name in (migrated, orphan):
                (folder / name).write_bytes(b"fixture")
            with self.assertRaisesRegex(ValueError, "missing"):
                backup.backup(source, archive, folder)
            self.assertFalse(archive.exists())
            (folder / old).write_bytes(b"legacy")
            backup.backup(source, archive, folder)
            if os.name != "nt":
                self.assertEqual(archive.stat().st_mode & 0o077, 0)
            restored = Path(tmp) / "restore"
            backup.restore(archive, restored)
            self.assertEqual({p.name for p in (restored / "captures").iterdir()}, {old})
            with self.assertRaises(FileExistsError):
                backup.backup(source, archive, folder)

    def test_restore_never_publishes_empty_or_partially_verified_files(self):
        spec = importlib.util.spec_from_file_location("course_backup", ROOT / "deploy/backup.py")
        backup = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(backup)
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / "source"
            source.mkdir()
            archive = root / "snapshot.zip"
            target = root / "restored"
            database = source / "smart_lock.db"
            database.touch()
            with self.assertRaises(ValueError):
                backup.backup(source, archive)
            with closing(sqlite3.connect(database)) as con, con:
                con.execute("CREATE TABLE example(id INTEGER)")
            (source / "manifest.json").write_text("conflict")
            with self.assertRaises(ValueError):
                backup.backup(source, archive)
            self.assertFalse(archive.exists())
            raw = database.read_bytes()
            for name in ("a/../b", "captures/b.jpg", "C:/example"):
                with zipfile.ZipFile(archive, "w") as out:
                    out.writestr("smart_lock.db", raw)
                    out.writestr(name, b"damaged")
                    out.writestr(
                        "manifest.json",
                        json.dumps(
                            {"smart_lock.db": hashlib.sha256(raw).hexdigest(), name: "0" * 64}
                        ),
                    )
                with self.assertRaisesRegex(
                    ValueError, "checksum mismatch" if name.startswith("captures") else "Unsafe"
                ):
                    backup.restore(archive, target)
                self.assertEqual(list(target.iterdir()), [])

    def test_evidence_lifecycle_and_authenticated_artifact_list(self):
        with patch.dict(sys.modules, {"package_release": PACKAGE}):
            spec = importlib.util.spec_from_file_location("course_verify", ROOT / "tools/verify.py")
            verify = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(verify)
        checks = [(name, [name], ROOT) for name in PACKAGE.CHECK_NAMES]
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            evidence = root / "verification"
            source = root / "demo.py"
            source.write_text("print(1)\n")

            def execute(command, **kwargs):
                if command[0] == "git":
                    return subprocess.CompletedProcess(command, 0, "a" * 40, "")
                return subprocess.CompletedProcess(command, 0, b"ok", b"")

            with (
                patch.object(PACKAGE, "ROOT", root),
                patch.object(verify.platform, "system", return_value="Test"),
                patch.object(PACKAGE, "collect_files", return_value=[source]),
                patch.object(verify, "commands", return_value=checks),
                patch.object(verify.subprocess, "run", side_effect=execute) as runner,
            ):
                self.assertEqual(verify.verify(evidence), 0)
                (evidence / "extra.json").write_text('{"private":true}')
                (evidence / "tls-stack.log").write_text("unrelated")
                archive = root / "release.zip"
                PACKAGE.package(archive, evidence)
                with zipfile.ZipFile(archive) as bundle:
                    self.assertIn("verification/public/security-report.json", bundle.namelist())
                    self.assertNotIn("verification/extra.json", bundle.namelist())
                    self.assertNotIn("verification/tls-stack.log", bundle.namelist())
                    self.assertFalse(any(name.endswith(".log") for name in bundle.namelist()))
                with patch.object(sys, "path", [str(ROOT / "tools"), *sys.path]):
                    from verify_release import check_archive

                digest = PACKAGE.source_digest(PACKAGE.source_hashes())
                verified = check_archive(archive, digest)
                verified["checks"][0]["exit_code"] = False
                with self.assertRaises(ValueError):
                    PACKAGE.validate_manifest(verified, PACKAGE.source_hashes())
                # Rebuilding the ZIP index must not hide a missing or unrelated summary.
                with zipfile.ZipFile(archive) as bundle:
                    files = {key: bundle.read(key) for key in bundle.namelist()}
                summary = "verification/public/security-report.json"
                for replacement in (None, b"{}"):
                    changed = root / "incomplete.zip"
                    manifest = json.loads(files["RELEASE_MANIFEST.json"])
                    if replacement is None:
                        del manifest["files"][summary]
                    else:
                        manifest["files"][summary] = hashlib.sha256(replacement).hexdigest()
                    with zipfile.ZipFile(changed, "w") as bundle:
                        for key in manifest["files"]:
                            bundle.writestr(key, replacement if key == summary else files[key])
                        bundle.writestr("RELEASE_MANIFEST.json", json.dumps(manifest))
                    with self.assertRaises(ValueError):
                        check_archive(changed, digest)
                (evidence / "backend.log").write_text("different run")
                with self.assertRaisesRegex(ValueError, "artifact changed"):
                    PACKAGE.package(root / "stale.zip", evidence)
                first = json.loads((evidence / "security-report.json").read_bytes())["run_id"]
                runner.side_effect = lambda cmd, **kwargs: (
                    execute(cmd, **kwargs)
                    if cmd[0] == "git"
                    else subprocess.CompletedProcess(cmd, 1, b"failed", b"")
                )
                self.assertEqual(verify.verify(evidence), 1)
                archived = json.loads(
                    (evidence / "runs" / first / "verification.json").read_bytes()
                )
                self.assertEqual(archived["state"], "passed")
                self.assertEqual((evidence / "runs" / first / "backend.log").read_bytes(), b"ok")
                for name in (
                    "security-report.json",
                    "public/security-report.json",
                    "verification.json",
                ):
                    report = json.loads((evidence / name).read_bytes())
                    self.assertEqual(report["state"], "failed")
                    self.assertFalse(report["passed"])
                    self.assertNotEqual(report["run_id"], first)
                with self.assertRaises(ValueError):
                    PACKAGE.package(root / "failed.zip", evidence)

    def test_components_and_rebuild_resources_are_included(self):
        names = {path.relative_to(ROOT).as_posix() for path in PACKAGE.collect_files()}
        for required in (
            "compose.yaml",
            "deploy/compose/server.tls.yaml",
            "deploy/compose/lock-sim.yaml",
            "deploy/compose/device.yaml",
            "deploy/compose/device.tls.yaml",
            "deploy/compose/device.simulator.yaml",
            "deploy/docker/device.Dockerfile",
            "deploy/docker/backend.Dockerfile",
            "deploy/docker/web.Dockerfile",
            "deploy/docker/lock-sim.Dockerfile",
            "deploy/nginx/web.conf",
            "deploy/nginx/web.tls.conf",
            "deploy/nginx/device.tls.conf",
            "tools/check_compose.py",
            "tools/verify.py",
            "tools/package_release.py",
            "apps/api/app/verification_checks.json",
            "requirements-dev.txt",
            "pyproject.toml",
            "apps/android/build_sdk.py",
            "apps/android/app/src/main/AndroidManifest.xml",
            "apps/android/app/src/main/java/org/smartlock/course/OriginPolicy.java",
            "apps/android/app/src/main/res/xml/network_security_config.xml",
            "apps/web/public/favicon.ico",
            "apps/web/public/favicon.svg",
            "apps/web/src/shared/styles/entryway.webp",
            "apps/web/src/shared/styles/living-room.webp",
            "apps/web/tests/browser/run.cjs",
            "apps/api/tests/verify_browser.py",
            "apps/api/tests/browser_fixture.py",
            "apps/web/.prettierignore",
            "apps/device/requirements.txt",
            "docs/reference/api.md",
            ".github/CONTRIBUTING.md",
            ".github/SECURITY.md",
        ):
            self.assertIn(required, names)
        self.assertFalse(any(name.startswith(("examples/", "docs/archive/")) for name in names))
        self.assertNotIn(
            "apps/android/app/src/main/java/org/smartlock/course/OfdmCodec.java", names
        )

    def test_local_toolchains_keys_and_build_outputs_are_excluded(self):
        for path in PACKAGE.collect_files():
            relative = path.relative_to(ROOT)
            self.assertFalse(
                {".tools", ".gradle", "build", "instance", ".venv-course"} & set(relative.parts)
            )
            self.assertNotIn(path.suffix, {".apk", ".keystore", ".jks", ".key", ".db", ".sqlite3"})

    def test_all_release_inputs_including_documentation_have_hashes(self):
        names = {path.relative_to(ROOT).as_posix() for path in PACKAGE.collect_files()}
        self.assertEqual(names, set(PACKAGE.source_hashes()))


if __name__ == "__main__":
    unittest.main()
