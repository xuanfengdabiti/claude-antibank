from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from client import clash_dns
from client.config import ClientConfig
from client.engine import Engine

try:
    import yaml
except ImportError:  # pragma: no cover
    yaml = None


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


@unittest.skipIf(yaml is None, "PyYAML not installed")
class DnsAlignTestBase(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory(prefix="cec-dns-test-")
        root = Path(self.temp.name)
        self.verge = root / "verge"
        (self.verge / "profiles").mkdir(parents=True)
        self.runtime = root / "runtime" / "config.yaml"
        self.runtime.parent.mkdir(parents=True)
        self.home = root / "home"
        self.profiles_path = self.verge / "profiles.yaml"
        self.profile_file = self.verge / "profiles" / "sub1.yaml"
        self.merge_file = self.verge / "profiles" / "m1.yaml"
        self.dns_config_file = self.verge / "dns_config.yaml"

        _write(self.profiles_path, yaml.safe_dump({
            "current": "sub1",
            "items": [
                {"uid": "m1", "type": "merge", "file": "m1.yaml"},
                {
                    "uid": "sub1",
                    "type": "remote",
                    "file": "sub1.yaml",
                    "option": {"allow_auto_update": True, "update_interval": 24, "merge": "m1"},
                },
            ],
        }, sort_keys=False))
        _write(self.profile_file, yaml.safe_dump({
            "ipv6": True,
            "dns": {
                "enable": True,
                "enhanced-mode": "redir-host",
                "ipv6": True,
                "nameserver": ["https://1.1.1.1/dns-query#PROXY"],
                "nameserver-policy": {"geosite:cn": "system"},
            },
            "tun": {"enable": True, "strict-route": False},
            "proxies": [{"name": "node", "type": "vless"}],
            "rules": ["MATCH,PROXY"],
        }, sort_keys=False))
        _write(self.merge_file, "# Profile Enhancement Merge Template for Clash Verge\n")
        _write(self.dns_config_file, yaml.safe_dump({
            "dns": {
                "enable": True,
                "ipv6": True,
                "enhanced-mode": "fake-ip",
                "nameserver": ["https://1.1.1.1/dns-query#PROXY"],
                "fake-ip-filter-mode": "blacklist",
            },
        }, sort_keys=False))
        _write(self.runtime, yaml.safe_dump({
            "mode": "rule",
            "ipv6": True,
            "find-process-mode": "off",
            "dns": {
                "enable": True,
                "enhanced-mode": "fake-ip",
                "fake-ip-range": "198.18.0.1/16",
                "ipv6": False,
                "nameserver": ["https://1.1.1.1/dns-query#PROXY"],
                "nameserver-policy": {"geosite:cn": ["system"]},
            },
            "tun": {"enable": True, "strict-route": False, "ipv6": True, "dns-hijack": ["any:53"]},
        }, sort_keys=False))

        self.env = mock.patch.dict(os.environ, {
            "CLAUDE_ENV_HOME": str(self.home),
            "CLAUDE_ENV_VERGE_DIR": str(self.verge),
            "CLAUDE_ENV_RUNTIME_CONFIG": str(self.runtime),
        }, clear=False)
        self.env.start()
        for key in ("CLAUDE_ENV_CLASH_GROUP", "CLAUDE_ENV_CLASH_CONTROLLER", "CLAUDE_ENV_CLASH_SECRET"):
            os.environ.pop(key, None)
        self.config = ClientConfig(group="Claude")

    def tearDown(self) -> None:
        self.env.stop()
        self.temp.cleanup()

    def _load(self, path: Path) -> dict:
        return yaml.safe_load(path.read_text(encoding="utf-8")) or {}


class DnsMatchTests(unittest.TestCase):
    def test_canonical_block_matches(self) -> None:
        block = clash_dns.dns_block({}, "Claude")
        self.assertTrue(clash_dns.dns_matches(block, "Claude"))
        self.assertFalse(clash_dns.dns_matches(block, "Other"))
        self.assertEqual(block["nameserver"], ["https://1.1.1.1/dns-query#Claude"])
        self.assertEqual(block["nameserver-policy"]["geosite:cn"], ["system"])
        self.assertEqual(block["nameserver-policy"]["+.anthropic.com"], ["https://1.1.1.1/dns-query#Claude"])

    def test_group_name_is_used_everywhere(self) -> None:
        block = clash_dns.dns_block({}, "Claude2")
        self.assertIn("https://1.1.1.1/dns-query#Claude2", block["nameserver"])
        self.assertTrue(clash_dns.dns_matches(block, "Claude2"))
        self.assertFalse(clash_dns.dns_matches(block, "Claude"))

    def test_leaky_fields_are_rejected(self) -> None:
        base = clash_dns.dns_block({}, "Claude")
        cases = []
        item = yaml.safe_load(yaml.safe_dump(base)); item["nameserver"] = ["https://1.1.1.1/dns-query#PROXY"]; cases.append(item)
        item = yaml.safe_load(yaml.safe_dump(base)); item["ipv6"] = True; cases.append(item)
        item = yaml.safe_load(yaml.safe_dump(base)); item["enhanced-mode"] = "redir-host"; cases.append(item)
        item = yaml.safe_load(yaml.safe_dump(base)); item["fake-ip-range"] = "198.19.0.1/16"; cases.append(item)
        item = yaml.safe_load(yaml.safe_dump(base)); item["nameserver-policy"].pop("geosite:cn"); cases.append(item)
        item = yaml.safe_load(yaml.safe_dump(base)); item["nameserver-policy"]["geosite:cn"] = ["https://1.1.1.1/dns-query#Claude"]; cases.append(item)
        item = yaml.safe_load(yaml.safe_dump(base)); item["nameserver-policy"].pop("geosite:anthropic"); cases.append(item)
        item = yaml.safe_load(yaml.safe_dump(base)); item["direct-nameserver"] = ["https://1.1.1.1/dns-query"]; cases.append(item)
        item = yaml.safe_load(yaml.safe_dump(base)); item["default-nameserver"] = ["8.8.8.8"]; cases.append(item)
        item = yaml.safe_load(yaml.safe_dump(base)); item["direct-nameserver-follow-policy"] = True; cases.append(item)
        for index, case in enumerate(cases):
            with self.subTest(index=index):
                self.assertFalse(clash_dns.dns_matches(case, "Claude"))

    def test_tun_requires_strict_route_and_hijack(self) -> None:
        good = {"enable": True, "ipv6": False, "strict-route": True, "dns-hijack": ["any:53"]}
        self.assertTrue(clash_dns.tun_matches(good))
        self.assertTrue(clash_dns.tun_matches(good, require_enabled=True))
        self.assertFalse(clash_dns.tun_matches({**good, "strict-route": False}))
        self.assertFalse(clash_dns.tun_matches({**good, "dns-hijack": []}))
        self.assertFalse(clash_dns.tun_matches({**good, "ipv6": True}))
        self.assertFalse(clash_dns.tun_matches({**good, "enable": False}, require_enabled=True))

    def test_classify_dns_ip(self) -> None:
        self.assertTrue(clash_dns.classify_dns_ip("198.18.0.41"))
        self.assertFalse(clash_dns.classify_dns_ip("160.79.104.10"))
        self.assertFalse(clash_dns.classify_dns_ip("not-an-ip"))

    def test_live_dns_check(self) -> None:
        fake = [(2, 1, 6, "", ("198.18.0.41", 443))]
        with mock.patch("client.clash_dns.socket.getaddrinfo", return_value=fake):
            result = clash_dns.live_dns_check()
        self.assertTrue(result["ok"])
        self.assertTrue(result["fakeIp"])
        real = [(2, 1, 6, "", ("160.79.104.10", 443))]
        with mock.patch("client.clash_dns.socket.getaddrinfo", return_value=real):
            result = clash_dns.live_dns_check()
        self.assertFalse(result["ok"])
        self.assertFalse(result["fakeIp"])
        with mock.patch("client.clash_dns.socket.getaddrinfo", side_effect=OSError("dns down")):
            result = clash_dns.live_dns_check()
        self.assertFalse(result["ok"])
        self.assertIn("dns down", result["error"])


class DnsAlignTests(DnsAlignTestBase):
    def test_status_detects_leaks_before_align(self) -> None:
        status = clash_dns.dns_status(self.config)
        self.assertTrue(status["ok"])
        self.assertFalse(status["aligned"])
        joined = "；".join(status["issues"])
        self.assertIn("自动更新", joined)
        self.assertIn("dns_config.yaml", joined)
        self.assertIn("运行时", joined)
        self.assertTrue(status["tunEnabled"])

    def test_apply_aligns_all_layers_and_disables_autoupdate(self) -> None:
        result = clash_dns.apply_dns_align(self.config, reload_clash=False)
        self.assertTrue(result["ok"])
        self.assertTrue(result["runtimeChanged"])
        self.assertFalse(result["reloaded"])
        self.assertEqual(result["reloadError"], "")
        self.assertEqual(len(result["backupMap"]), 5)
        for item in result["backupMap"]:
            self.assertTrue(Path(item["backup"]).exists())

        profiles = self._load(self.profiles_path)
        current = next(item for item in profiles["items"] if item["uid"] == "sub1")
        self.assertIs(current["option"]["allow_auto_update"], False)
        self.assertEqual(current["option"]["update_interval"], 0)

        profile = self._load(self.profile_file)
        self.assertTrue(clash_dns.layer_matches(profile, "Claude"))
        self.assertEqual(profile["proxies"], [{"name": "node", "type": "vless"}])
        self.assertEqual(profile["rules"], ["MATCH,PROXY"])

        merge = self._load(self.merge_file)
        self.assertTrue(clash_dns.layer_matches(merge, "Claude"))

        dns_config = self._load(self.dns_config_file)
        self.assertTrue(clash_dns.dns_matches(dns_config["dns"], "Claude"))
        self.assertEqual(dns_config["dns"]["fake-ip-filter-mode"], "blacklist")

        runtime = self._load(self.runtime)
        self.assertTrue(clash_dns.layer_matches(runtime, "Claude"))
        self.assertEqual(runtime["mode"], "rule")
        self.assertIs(runtime["tun"]["enable"], True)
        self.assertIs(runtime["tun"]["strict-route"], True)
        self.assertIn("any:53", runtime["tun"]["dns-hijack"])

        status = clash_dns.dns_status(self.config)
        self.assertTrue(status["aligned"])
        self.assertEqual(status["issues"], [])
        self.assertFalse(clash_dns.dns_needs_alignment(self.config))

    def test_apply_is_idempotent(self) -> None:
        clash_dns.apply_dns_align(self.config, reload_clash=False)
        before = {p: p.read_text(encoding="utf-8") for p in (self.profiles_path, self.profile_file, self.merge_file, self.dns_config_file, self.runtime)}
        second = clash_dns.apply_dns_align(self.config, reload_clash=False)
        self.assertEqual(second["changed"], [])
        self.assertFalse(second["runtimeChanged"])
        self.assertFalse(second["reloaded"])
        after = {p: p.read_text(encoding="utf-8") for p in before}
        self.assertEqual(before, after)

    def test_restore_dns_restores_original_files(self) -> None:
        originals = {p: p.read_text(encoding="utf-8") for p in (self.profiles_path, self.profile_file, self.merge_file, self.dns_config_file, self.runtime)}
        result = clash_dns.apply_dns_align(self.config, reload_clash=False)
        self.assertNotEqual(self.runtime.read_text(encoding="utf-8"), originals[self.runtime])
        with mock.patch("client.clash_dns._reload_clash", return_value=(True, "")) as reload:
            errors = clash_dns.restore_dns(result, self.config)
        self.assertEqual(errors, [])
        reload.assert_called_once()
        for path, text in originals.items():
            self.assertEqual(path.read_text(encoding="utf-8"), text)

    def test_apply_restores_files_when_write_fails_midway(self) -> None:
        originals = {p: p.read_text(encoding="utf-8") for p in (self.profiles_path, self.profile_file, self.merge_file, self.dns_config_file, self.runtime)}
        calls = {"count": 0}
        real = clash_dns.apply_dns_fields

        def flaky(config, group):
            calls["count"] += 1
            if calls["count"] == 2:
                raise RuntimeError("disk full")
            return real(config, group)

        with mock.patch("client.clash_dns.apply_dns_fields", side_effect=flaky):
            with self.assertRaises(RuntimeError):
                clash_dns.apply_dns_align(self.config, reload_clash=False)
        for path, text in originals.items():
            self.assertEqual(path.read_text(encoding="utf-8"), text)

    def test_tun_disabled_is_warned_not_hidden(self) -> None:
        runtime = self._load(self.runtime)
        runtime["tun"]["enable"] = False
        _write(self.runtime, yaml.safe_dump(runtime, sort_keys=False))
        result = clash_dns.apply_dns_align(self.config, reload_clash=False)
        self.assertFalse(result["tunEnabled"])
        self.assertTrue(any("TUN 未开启" in text for text in result["warnings"]))
        status = clash_dns.dns_status(self.config)
        self.assertTrue(status["aligned"])
        self.assertTrue(any("TUN 未开启" in text for text in status["warnings"]))

    def test_reload_failure_is_reported(self) -> None:
        with mock.patch("client.clash_dns._reload_clash", return_value=(False, "controller down")):
            result = clash_dns.apply_dns_align(self.config, reload_clash=True)
        self.assertFalse(result["ok"])
        self.assertEqual(result["reloadError"], "controller down")
        self.assertFalse(result["reloaded"])

    def test_missing_verge_dir_reports_error(self) -> None:
        with mock.patch.dict(os.environ, {"CLAUDE_ENV_VERGE_DIR": str(self.verge / "missing")}):
            status = clash_dns.dns_status(self.config)
            needs = clash_dns.dns_needs_alignment(self.config)
        self.assertFalse(status["ok"])
        self.assertIn("未找到 Clash Verge 配置", status["error"])
        self.assertFalse(needs)


class DnsEngineTests(DnsAlignTestBase):
    def _preflight(self) -> dict:
        return {
            "ok": True,
            "clash": {"country": "GB", "group": "Claude", "currentNode": "node", "chainVerified": True},
        }

    def _dns_options(self) -> dict:
        return {"system": False, "location": False, "fonts": False, "chrome": False, "ipv6": False, "dns": True}

    def test_plan_includes_dns_item_and_becomes_unchanged_after_align(self) -> None:
        engine = Engine(self.config)
        plan = engine.create_plan(self._preflight(), "AUTO", "", self._dns_options(), save=False)
        self.assertEqual([item["operation"] for item in plan["items"]], ["dns"])
        self.assertTrue(plan["items"][0]["changed"])
        self.assertTrue(plan["changed"])
        self.assertIn("DNS 防泄漏", plan["items"][0]["title"])

        clash_dns.apply_dns_align(self.config, reload_clash=False)
        plan = engine.create_plan(self._preflight(), "AUTO", "", self._dns_options(), save=False)
        self.assertFalse(plan["items"][0]["changed"])
        self.assertEqual(plan["status"], "NO_CHANGES")

    def test_plan_warns_when_tun_disabled(self) -> None:
        runtime = self._load(self.runtime)
        runtime["tun"]["enable"] = False
        _write(self.runtime, yaml.safe_dump(runtime, sort_keys=False))
        engine = Engine(self.config)
        plan = engine.create_plan(self._preflight(), "AUTO", "", self._dns_options(), save=False)
        self.assertTrue(any("TUN 未开启" in text for text in plan["warnings"]))

    def test_apply_commits_and_records_dns_operation(self) -> None:
        import main

        engine = Engine(self.config)
        plan = engine.create_plan(self._preflight(), "AUTO", "", self._dns_options(), save=True)
        fake_clash = SimpleNamespace(probe=lambda: {
            "country": "GB", "group": "Claude", "currentNode": "node", "chainVerified": True,
        })
        with mock.patch("client.engine.is_admin", return_value=True), \
                mock.patch("client.engine.ClashClient.discover", return_value=fake_clash), \
                mock.patch("client.engine.apply_dns_align",
                           side_effect=lambda config, reload_clash=True: clash_dns.apply_dns_align(config, reload_clash=False)), \
                mock.patch.dict(os.environ, {"CLAUDE_ENV_RESTORE_POINT_DONE": "1"}):
            state = engine.apply_plan(Path(plan["planPath"]))
        self.assertEqual(state["status"], "COMMITTED")
        self.assertTrue(any(entry["operation"] == "dns" for entry in state["completed"]))
        summary = main.build_apply_summary(plan, state)
        self.assertEqual(summary["items"][0]["operation"], "dns")
        self.assertEqual(summary["items"][0]["result"], "success")
        self.assertTrue(clash_dns.dns_status(self.config)["aligned"])

    def test_options_no_dns_flag(self) -> None:
        import main

        args = SimpleNamespace(no_location=False, no_fonts=False, no_chrome=False, allow_ipv6=False, no_dns=True)
        self.assertIs(main._options(args)["dns"], False)
        args = SimpleNamespace(no_location=False, no_fonts=False, no_chrome=False, allow_ipv6=False, no_dns=False)
        self.assertIs(main._options(args)["dns"], True)


if __name__ == "__main__":
    unittest.main(verbosity=2)
