from __future__ import annotations

import unittest

import main


def _plan(items, warnings=None):
    return {
        "transactionId": "a1b2c3d4e5f6a1b2c3d4e5f6a1b2c3d4",
        "items": [
            {"operation": op, "title": title, "changed": changed}
            for op, title, changed in items
        ],
        "warnings": list(warnings or []),
    }


class ApplySummaryTests(unittest.TestCase):
    def test_committed_reports_success_and_unchanged(self) -> None:
        plan = _plan([
            ("system", "系统区域/时区", True),
            ("fonts", "字体", True),
            ("chrome", "Chrome 策略", False),
        ])
        state = {
            "transactionId": plan["transactionId"],
            "status": "COMMITTED",
            "completed": [{"operation": "system", "data": {}}, {"operation": "fonts", "data": {}}],
            "errors": [],
        }
        summary = main.build_apply_summary(plan, state)
        self.assertTrue(summary["ok"])
        self.assertEqual(summary["statusLabel"], "已提交")
        results = {item["operation"]: item["result"] for item in summary["items"]}
        self.assertEqual(results, {"system": "success", "fonts": "success", "chrome": "unchanged"})

    def test_rolled_back_marks_completed_failed_and_not_run(self) -> None:
        plan = _plan([
            ("system", "系统区域/时区", True),
            ("location", "定位", True),
            ("fonts", "字体", True),
            ("chrome", "Chrome 策略", True),
        ])
        state = {
            "transactionId": plan["transactionId"],
            "status": "ROLLED_BACK",
            "completed": [{"operation": "system", "data": {}}, {"operation": "location", "data": {}}],
            "errors": ["字体安装失败"],
        }
        summary = main.build_apply_summary(plan, state)
        self.assertFalse(summary["ok"])
        self.assertEqual(summary["statusLabel"], "已按快照回滚")
        results = [item["result"] for item in summary["items"]]
        self.assertEqual(results, ["rolled_back", "rolled_back", "failed", "not_run"])
        self.assertEqual(summary["items"][2]["detail"], "字体安装失败")

    def test_rollback_failed_uses_same_marking(self) -> None:
        plan = _plan([("system", "系统区域/时区", True), ("chrome", "Chrome 策略", True)])
        state = {
            "transactionId": plan["transactionId"],
            "status": "ROLLBACK_FAILED",
            "completed": [{"operation": "system", "data": {}}],
            "errors": ["回滚失败：注册表被占用"],
        }
        summary = main.build_apply_summary(plan, state)
        self.assertFalse(summary["ok"])
        self.assertEqual(summary["statusLabel"], "回滚失败")
        self.assertEqual([item["result"] for item in summary["items"]], ["rolled_back", "failed"])

    def test_no_changes_marks_everything_unchanged(self) -> None:
        plan = _plan([("system", "系统区域/时区", False), ("fonts", "字体", False)])
        summary = main.build_apply_summary(plan, {"status": "NO_CHANGES", "transactionId": "x"})
        self.assertTrue(summary["ok"])
        self.assertEqual([item["result"] for item in summary["items"]], ["unchanged", "unchanged"])

    def test_warnings_are_carried_through(self) -> None:
        plan = _plan([("chrome", "Chrome 策略", True)], warnings=["Chrome 扩展 ID 未配置"])
        state = {"status": "COMMITTED", "completed": [{"operation": "chrome", "data": {}}], "errors": []}
        summary = main.build_apply_summary(plan, state)
        self.assertEqual(summary["warnings"], ["Chrome 扩展 ID 未配置"])

    def test_format_apply_summary_is_human_readable(self) -> None:
        plan = _plan([("system", "系统区域/时区", True), ("fonts", "字体", True)])
        state = {
            "transactionId": plan["transactionId"],
            "status": "ROLLED_BACK",
            "completed": [{"operation": "system", "data": {}}],
            "errors": ["字体安装失败"],
        }
        text = main.format_apply_summary(
            main.build_apply_summary(plan, state),
            {"created": True, "sequenceNumber": 12},
        )
        self.assertIn("系统还原点：已创建（序号 12）", text)
        self.assertIn("[已回滚] 系统区域/时区", text)
        self.assertIn("[失败] 字体（字体安装失败）", text)
        self.assertIn("已按快照回滚", text)


if __name__ == "__main__":
    unittest.main(verbosity=2)
