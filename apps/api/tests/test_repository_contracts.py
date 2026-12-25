"""Regression guards for architecture boundaries and release independence."""

import importlib.util
import json
from pathlib import Path
import re
from tempfile import TemporaryDirectory
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[3]
spec = importlib.util.spec_from_file_location(
    "repository_checks", ROOT / "tools/check_repository.py"
)
checks = importlib.util.module_from_spec(spec)
spec.loader.exec_module(checks)


class RepositoryContracts(unittest.TestCase):
    def test_deployment_layout_retains_one_default_entry(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            self.assertTrue(checks.check_deployment_layout(root, []))
            default = root / "compose.yaml"
            default.touch()
            valid = [
                default,
                root / "deploy/compose/device.yaml",
                root / "deploy/docker/web.Dockerfile",
            ]
            self.assertEqual(checks.check_deployment_layout(root, valid), [])
            stray = [
                root / "compose.extra.yaml",
                root / "docker-compose.yml",
                root / "deploy/web.Dockerfile",
            ]
            self.assertEqual(len(checks.check_deployment_layout(root, valid + stray)), len(stray))

    def test_shared_and_business_layers_reject_reverse_imports(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            files = {
                "packages/protocol/impl.py": "from flask import request\n",
                "apps/api/app/service.py": "from app.routes.mfa import mfa_bp\n",
                "apps/api/app/model.py": "from app import db\n",
                "apps/api/app/relative.py": "from .routes.auth import auth_bp\n",
                "apps/api/app/__init__.py": "from app.routes.mfa import mfa_bp\n",
            }
            for name, body in files.items():
                path = root / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(body, encoding="utf-8")
            errors = checks.check_imports(root, [root / name for name in files])
            self.assertEqual(len(errors), 4)
            self.assertTrue(any("Shared protocol" in error for error in errors))
            self.assertTrue(any("Business service" in error for error in errors))

    def test_local_links_cannot_escape_release_or_hide_missing_targets(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            doc = root / "README.md"
            doc.write_text(
                "[bad](missing.md) [escape](../outside.md) [ok](#title) [web](https://example.com)",
                encoding="utf-8",
            )
            self.assertEqual(len(checks.check_documents(root, [doc])), 2)

    def test_source_archive_scan_does_not_depend_on_git(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "README.md").write_text("source", encoding="utf-8")
            (root / "build").mkdir()
            (root / "build/stale.py").write_text("stale", encoding="utf-8")
            with patch.object(checks.subprocess, "run", side_effect=FileNotFoundError):
                self.assertEqual(checks.source_files(root), [root / "README.md"])

    def test_document_urls_do_not_swallow_adjacent_prose_in_github(self):
        cases = [
            ("浏览器访问 **https://localhost:8443**。管理员密码交互设置。", True),
            ("浏览器访问 [https://localhost:8443](https://localhost:8443)。", False),
            ("浏览器访问 **[本地服务](https://localhost:8443)**。", False),
            ("示例：`**https://localhost:8443**`。", False),
            ("```md\n**https://localhost:8443**\n```\n", False),
        ]
        with TemporaryDirectory() as directory:
            root = Path(directory)
            doc = root / "README.md"
            for content, rejected in cases:
                with self.subTest(content=content):
                    doc.write_text(content, encoding="utf-8")
                    self.assertEqual(bool(checks.check_documents(root, [doc])), rejected)

    def route_map(self):
        sys.path.insert(0, str(ROOT / "apps/api"))
        from app import create_app

        app = create_app(
            {
                "TESTING": True,
                "SQLALCHEMY_DATABASE_URI": "sqlite://",
                "SECRET_KEY": "isolated-route-map-key-00000000000",
                "JWT_SECRET_KEY": "isolated-route-map-jwt-00000000000",
            }
        )
        return app.url_map

    def test_api_reference_matches_registered_methods_and_paths(self):
        reference = (ROOT / "docs/reference/api.md").read_text(encoding="utf-8")
        documented = {
            (method, re.sub(r"\{[^}]+\}", "{}", path))
            for method, path in re.findall(r"`(GET|POST|PUT|PATCH|DELETE) (/[^`\s]*)`", reference)
        }
        actual = {
            (method, re.sub(r"<[^>]+>", "{}", rule.rule))
            for rule in self.route_map().iter_rules()
            for method in rule.methods - {"HEAD", "OPTIONS"}
        }
        self.assertEqual(actual, documented)

    def test_current_mfa_contract_excludes_legacy_manual_door_routes(self):
        routes = self.route_map()
        expected = json.loads((Path(__file__).parent / "contracts/mfa_routes.json").read_text())
        actual = {
            rule.endpoint: (str(rule), sorted(rule.methods - {"HEAD", "OPTIONS"}))
            for rule in routes.iter_rules()
            if rule.endpoint.startswith("mfa.")
        }
        self.assertFalse(
            any(
                "open-door" in rule.rule or rule.rule == "/api/lock/control"
                for rule in routes.iter_rules()
            )
        )
        self.assertEqual(
            actual, {item["endpoint"]: (item["rule"], sorted(item["methods"])) for item in expected}
        )


if __name__ == "__main__":
    unittest.main()
