from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from client.config import ClientConfig
from client.engine import Engine


class ConfigLicenseTests(unittest.TestCase):
    def test_require_license_default_off(self) -> None:
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("CLAUDE_ENV_REQUIRE_LICENSE", None)
            self.assertFalse(ClientConfig.load().require_license)

    def test_require_license_env_override(self) -> None:
        with mock.patch.dict(os.environ, {"CLAUDE_ENV_REQUIRE_LICENSE": "1"}):
            self.assertTrue(ClientConfig.load().require_license)


class PlanWithoutLicenseTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory(prefix="cec-win-test-")
        self.env = mock.patch.dict(os.environ, {"CLAUDE_ENV_HOME": self.temp.name})
        self.env.start()
        self.config = ClientConfig()
        self.engine = Engine(self.config)

    def tearDown(self) -> None:
        self.env.stop()
        self.temp.cleanup()

    def test_chrome_extension_id_missing_is_warning_not_error(self) -> None:
        preflight = {
            "ok": True,
            "clash": {"country": "GB", "group": "Claude", "currentNode": "node", "chainVerified": True},
        }
        plan = self.engine.create_plan(
            preflight,
            "AUTO",
            "",
            {"system": False, "location": False, "fonts": False, "chrome": True, "ipv6": False, "dns": False},
            save=False,
        )
        operations = [item["operation"] for item in plan["items"]]
        self.assertEqual(operations, ["chrome"])
        self.assertTrue(any("扩展 ID" in text for text in plan.get("warnings", [])))

    def test_plan_has_no_license_dependency(self) -> None:
        preflight = {
            "ok": True,
            "clash": {"country": "GB", "group": "Claude", "currentNode": "node", "chainVerified": True},
        }
        plan = self.engine.create_plan(
            preflight,
            "AUTO",
            "",
            {"system": False, "location": False, "fonts": False, "chrome": True, "ipv6": False, "dns": False},
            save=True,
        )
        self.assertTrue(Path(plan["planPath"]).exists())
        self.assertEqual(plan["status"], "PLANNED")


if __name__ == "__main__":
    unittest.main(verbosity=2)
