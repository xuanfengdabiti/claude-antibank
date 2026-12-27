from __future__ import annotations

import os
import tempfile
import unittest
from types import SimpleNamespace
from unittest import mock

from client import engine as engine_module
from client.config import ClientConfig
from client.engine import Engine, restore_point_for_apply
from client.system_settings import create_restore_point, restore_point_description


class RestorePointDescriptionTests(unittest.TestCase):
    def test_ascii_tag_kept(self) -> None:
        self.assertEqual(restore_point_description("pre-20261227-154500"), "ClaudeEnvClient pre-20261227-154500")

    def test_unsafe_and_non_ascii_chars_stripped(self) -> None:
        self.assertEqual(restore_point_description("a'b\"c中文/..;"), "ClaudeEnvClient abc..")

    def test_empty_falls_back(self) -> None:
        self.assertEqual(restore_point_description(""), "ClaudeEnvClient pre-apply")
        self.assertEqual(restore_point_description("中文"), "ClaudeEnvClient pre-apply")

    def test_bounded_length(self) -> None:
        self.assertEqual(len(restore_point_description("x" * 200)), len("ClaudeEnvClient ") + 60)


class RestorePointDecisionTests(unittest.TestCase):
    def test_done_env_reuses(self) -> None:
        with mock.patch.dict(os.environ, {"CLAUDE_ENV_RESTORE_POINT_DONE": "1"}, clear=False):
            os.environ.pop("CLAUDE_ENV_SKIP_RESTORE_POINT", None)
            with mock.patch.object(engine_module, "create_restore_point") as create:
                result = restore_point_for_apply("t")
        self.assertEqual(result, {"created": True, "reused": True})
        create.assert_not_called()

    def test_skip_env_skips(self) -> None:
        with mock.patch.dict(os.environ, {"CLAUDE_ENV_SKIP_RESTORE_POINT": "1"}, clear=False):
            os.environ.pop("CLAUDE_ENV_RESTORE_POINT_DONE", None)
            with mock.patch.object(engine_module, "create_restore_point") as create:
                result = restore_point_for_apply("t")
        self.assertEqual(result, {"created": False, "skipped": True})
        create.assert_not_called()

    def test_default_creates(self) -> None:
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("CLAUDE_ENV_RESTORE_POINT_DONE", None)
            os.environ.pop("CLAUDE_ENV_SKIP_RESTORE_POINT", None)
            with mock.patch.object(
                engine_module, "create_restore_point", return_value={"created": True, "sequenceNumber": 7}
            ) as create:
                result = restore_point_for_apply("t-1")
        create.assert_called_once_with("t-1")
        self.assertEqual(result["sequenceNumber"], 7)


class CreateRestorePointTests(unittest.TestCase):
    def test_success_parses_json_and_sends_sanitized_description(self) -> None:
        completed = SimpleNamespace(
            returncode=0,
            stdout='{"created":true,"sequenceNumber":12,"creationTime":"x","error":"","problems":[]}',
            stderr="",
        )
        with mock.patch("client.system_settings.run_powershell", return_value=completed) as run:
            data = create_restore_point("pre-1")
        self.assertTrue(data["created"])
        self.assertEqual(data["description"], "ClaudeEnvClient pre-1")
        self.assertEqual(data["sequenceNumber"], 12)
        script = run.call_args[0][0]
        self.assertIn("ClaudeEnvClient pre-1", script)
        self.assertIn("srclient.dll", script)
        self.assertIn("SystemRestorePointCreationFrequency", script)

    def test_failure_raises_with_diagnosis(self) -> None:
        completed = SimpleNamespace(
            returncode=1,
            stdout='{"created":false,"error":"系统还原组件缺失或未注册","problems":["缺少系统还原组件 srclient.dll"]}',
            stderr="",
        )
        with mock.patch("client.system_settings.run_powershell", return_value=completed):
            with self.assertRaises(RuntimeError) as ctx:
                create_restore_point("pre-2")
        message = str(ctx.exception)
        self.assertIn("系统还原组件缺失或未注册", message)
        self.assertIn("srclient.dll", message)

    def test_created_false_with_zero_exit_is_failure(self) -> None:
        completed = SimpleNamespace(
            returncode=0,
            stdout='{"created":false,"error":"no point","problems":[]}',
            stderr="",
        )
        with mock.patch("client.system_settings.run_powershell", return_value=completed):
            with self.assertRaises(RuntimeError):
                create_restore_point("pre-3")

    def test_garbage_output_is_failure(self) -> None:
        completed = SimpleNamespace(returncode=0, stdout="not json", stderr="boom")
        with mock.patch("client.system_settings.run_powershell", return_value=completed):
            with self.assertRaises(RuntimeError):
                create_restore_point("pre-4")


class ApplyRestorePointGateTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory(prefix="cec-rp-test-")
        self.env = mock.patch.dict(os.environ, {"CLAUDE_ENV_HOME": self.temp.name}, clear=False)
        self.env.start()
        os.environ.pop("CLAUDE_ENV_RESTORE_POINT_DONE", None)
        os.environ.pop("CLAUDE_ENV_SKIP_RESTORE_POINT", None)
        self.engine = Engine(ClientConfig())

    def tearDown(self) -> None:
        self.env.stop()
        self.temp.cleanup()

    def _args(self, **overrides):
        base = {
            "skip_restore_point": False,
            "country": "AUTO",
            "us_timezone": "",
            "no_location": False,
            "no_fonts": False,
            "no_chrome": False,
            "allow_ipv6": False,
        }
        base.update(overrides)
        return SimpleNamespace(**base)

    def test_ensure_skip_flag(self) -> None:
        import main

        with mock.patch("client.util.is_admin", return_value=True):
            result = main._ensure_restore_point(self._args(skip_restore_point=True), self.engine)
        self.assertEqual(result, {"created": False, "skipped": True})

    def test_ensure_done_env_reuses(self) -> None:
        import main

        with mock.patch.dict(os.environ, {"CLAUDE_ENV_RESTORE_POINT_DONE": "1"}), mock.patch(
            "client.util.is_admin", return_value=True
        ), mock.patch("client.system_settings.create_restore_point") as create:
            result = main._ensure_restore_point(self._args(), self.engine)
        self.assertEqual(result, {"created": True, "reused": True})
        create.assert_not_called()

    def test_ensure_admin_creates_and_records(self) -> None:
        import main

        with mock.patch("client.util.is_admin", return_value=True), mock.patch(
            "client.system_settings.create_restore_point", return_value={"created": True, "sequenceNumber": 3}
        ) as create:
            result = main._ensure_restore_point(self._args(), self.engine)
        self.assertTrue(result["created"])
        create.assert_called_once()
        self.assertTrue((self.engine.root / "restore-point.json").exists())

    def test_ensure_failure_is_reported_not_raised(self) -> None:
        import main

        with mock.patch("client.util.is_admin", return_value=True), mock.patch(
            "client.system_settings.create_restore_point", side_effect=RuntimeError("boom")
        ):
            result = main._ensure_restore_point(self._args(), self.engine)
        self.assertFalse(result["created"])
        self.assertIn("boom", result["error"])

    def test_apply_aborts_when_restore_point_fails(self) -> None:
        import main

        with mock.patch("client.util.is_admin", return_value=True), mock.patch(
            "client.system_settings.create_restore_point", side_effect=RuntimeError("no restore")
        ), mock.patch("client.clash.preflight") as preflight, mock.patch("main.print_json") as print_json:
            code = main._cmd_apply(self._args(), ClientConfig(), self.engine)
        self.assertEqual(code, 1)
        preflight.assert_not_called()
        payload = print_json.call_args[0][0]
        self.assertFalse(payload["ok"])
        self.assertEqual(payload["stage"], "restore-point")
        self.assertFalse(payload["restorePoint"]["created"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
