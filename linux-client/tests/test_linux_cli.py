from __future__ import annotations

import json
import os
import shutil
import socket
import struct
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from cec_linux import chrome, clash_align, engine as engine_mod, firefox, fonts, ipv6, licensing, nm_ipv6, proxyenv, regions, system_identity, watcher  # noqa: E402

try:
    import yaml as _yaml  # noqa: F401
except ImportError:  # pragma: no cover
    _yaml = None
from cec_linux.clash import controller_parts  # noqa: E402
from cec_linux.config import ClientConfig  # noqa: E402
from cec_linux.engine import Engine  # noqa: E402


class LinuxCliTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = Path(tempfile.mkdtemp(prefix="cec-linux-test-"))
        self.sysroot = self.temp / "sysroot"
        self.home = self.temp / "home"
        self.state = self.temp / "state"
        self.config = self.temp / "config"
        for path in (self.sysroot, self.home, self.state, self.config):
            path.mkdir(parents=True, exist_ok=True)
        self.env = mock.patch.dict(os.environ, {
            "CLAUDE_ENV_SYSROOT": str(self.sysroot),
            "CLAUDE_ENV_USER_HOME": str(self.home),
            "CLAUDE_ENV_HOME": str(self.state),
            "CLAUDE_ENV_CONFIG_HOME": str(self.config),
        })
        self.env.start()

    def tearDown(self) -> None:
        self.env.stop()
        shutil.rmtree(self.temp, ignore_errors=True)


class RegionTests(LinuxCliTestCase):
    def test_gb_profile(self) -> None:
        profile = regions.get_region("GB")
        self.assertEqual(profile.timezone, "Europe/London")
        self.assertEqual(profile.locale, "en-GB")
        self.assertEqual(profile.linux_locale, "en_GB.UTF-8")
        self.assertEqual(profile.chrome_languages, "en-GB,en")

    def test_us_requires_timezone(self) -> None:
        with self.assertRaises(ValueError):
            regions.get_region("US")
        profile = regions.get_region("US", "America/New_York")
        self.assertEqual(profile.timezone, "America/New_York")
        self.assertEqual(profile.locale, "en-US")
        self.assertEqual(profile.linux_locale, "en_US.UTF-8")

    def test_unknown_country(self) -> None:
        with self.assertRaises(ValueError):
            regions.get_region("CN")


class ConfigTests(LinuxCliTestCase):
    def test_defaults_point_to_production(self) -> None:
        config = ClientConfig.load()
        self.assertEqual(config.license_server, "https://new.chenbo.cc:18443")
        self.assertEqual(config.group, "Claude")
        self.assertFalse(config.require_license)
        self.assertTrue(config.public_key_path().exists())

    def test_user_override_cannot_change_license_server(self) -> None:
        (self.config / "client_config.json").write_text(json.dumps({
            "licenseServer": "http://127.0.0.1:18765",
            "group": "Claude-Test",
        }), encoding="utf-8")
        config = ClientConfig.load()
        self.assertEqual(config.license_server, "https://new.chenbo.cc:18443")
        self.assertEqual(config.group, "Claude-Test")


class SystemIdentityTests(LinuxCliTestCase):
    def test_apply_and_restore(self) -> None:
        profile = regions.get_region("GB")
        before = system_identity.capture_system(self.home)
        self.assertFalse(system_identity.system_matches(profile, self.home))
        system_identity.apply_system(profile, self.home)
        self.assertTrue(system_identity.system_matches(profile, self.home))
        self.assertEqual(system_identity.read_timezone(), "Europe/London")
        self.assertEqual(system_identity.read_locale(), "en_GB.UTF-8")
        env_d = system_identity.env_d_path(self.home).read_text(encoding="utf-8")
        self.assertIn("LANG=en_GB.UTF-8", env_d)
        system_identity.restore_system(before, self.home)
        self.assertFalse(system_identity.system_matches(profile, self.home))
        self.assertFalse((self.sysroot / "etc" / "locale.conf").exists())


class Ipv6Tests(LinuxCliTestCase):
    def test_apply_and_restore(self) -> None:
        self.assertFalse(ipv6.ipv6_matches())
        before = ipv6.capture_ipv6()
        ipv6.apply_ipv6()
        self.assertTrue(ipv6.ipv6_matches())
        self.assertTrue(ipv6.conf_path().exists())
        ipv6.restore_ipv6(before)
        self.assertFalse(ipv6.ipv6_matches())
        self.assertFalse(ipv6.conf_path().exists())


class ProxyEnvTests(LinuxCliTestCase):
    def test_apply_and_restore(self) -> None:
        self.assertFalse(proxyenv.proxyenv_matches(self.home, 7897))
        backup = proxyenv.apply_proxyenv(self.home, 7897)
        self.assertTrue(proxyenv.proxyenv_matches(self.home, 7897))
        text = proxyenv.conf_path(self.home).read_text(encoding="utf-8")
        self.assertIn("HTTPS_PROXY=http://127.0.0.1:7897", text)
        self.assertIn("NO_PROXY=127.0.0.1,localhost,::1", text)
        proxyenv.restore_proxyenv(backup)
        self.assertFalse(proxyenv.proxyenv_matches(self.home, 7897))
        self.assertFalse(proxyenv.conf_path(self.home).exists())


class ChromeTests(LinuxCliTestCase):
    def test_policy_apply_and_restore(self) -> None:
        (self.sysroot / "etc" / "opt" / "chrome").mkdir(parents=True)
        (self.sysroot / "etc" / "chromium").mkdir(parents=True)
        config = ClientConfig.load()
        profile = regions.get_region("GB")
        self.assertFalse(chrome.chrome_matches(profile, config))
        backups = chrome.apply_chrome(profile, config)
        self.assertEqual(len(backups), 2)
        self.assertTrue(chrome.chrome_matches(profile, config))
        data = json.loads((self.sysroot / "etc/opt/chrome/policies/managed" / chrome.POLICY_FILE).read_text(encoding="utf-8"))
        self.assertEqual(data["AcceptLanguages"], "en-GB,en")
        self.assertEqual(data["DnsOverHttpsMode"], "off")
        self.assertFalse(data["QuicAllowed"])
        self.assertEqual(data["DefaultGeolocationSetting"], 2)
        self.assertNotIn("ExtensionInstallForcelist", data)
        chrome.restore_chrome(backups)
        self.assertFalse(chrome.chrome_matches(profile, config))
        self.assertFalse((self.sysroot / "etc/opt/chrome/policies/managed" / chrome.POLICY_FILE).exists())

    def test_extension_id_adds_forcelist(self) -> None:
        config = ClientConfig(chrome_extension_id="a" * 32)
        policy = chrome.policy_dict(regions.get_region("GB"), config)
        self.assertEqual(policy["ExtensionInstallForcelist"], [f"{'a' * 32};{config.chrome_extension_update_url}"])


class FirefoxTests(LinuxCliTestCase):
    def test_user_js_merge_and_restore(self) -> None:
        profile_dir = self.home / ".mozilla" / "firefox" / "abc.default-release"
        profile_dir.mkdir(parents=True)
        (profile_dir / "prefs.js").write_text('user_pref("browser.startup.homepage", "about:home");\n', encoding="utf-8")
        (profile_dir / "user.js").write_text('user_pref("browser.tabs.warnOnClose", false);\n', encoding="utf-8")
        profile = regions.get_region("GB")
        self.assertFalse(firefox.firefox_matches(profile, self.home))
        backups = firefox.apply_firefox(profile, self.home)
        self.assertTrue(firefox.firefox_matches(profile, self.home))
        text = (profile_dir / "user.js").read_text(encoding="utf-8")
        self.assertIn("browser.tabs.warnOnClose", text)
        self.assertIn('intl.locale.requested", "en-GB"', text)
        self.assertEqual(text.count(firefox.BLOCK_START), 1)
        firefox.apply_firefox(profile, self.home)
        self.assertEqual((profile_dir / "user.js").read_text(encoding="utf-8").count(firefox.BLOCK_START), 1)
        firefox.restore_firefox(backups)
        self.assertFalse(firefox.firefox_matches(profile, self.home))
        self.assertEqual((profile_dir / "user.js").read_text(encoding="utf-8"), 'user_pref("browser.tabs.warnOnClose", false);\n')


class EngineTests(LinuxCliTestCase):
    def _fake_preflight(self, country: str = "GB") -> dict:
        return {
            "ok": True,
            "clash": {
                "controller": "127.0.0.1:9097",
                "proxyPort": 7897,
                "mode": "rule",
                "group": "Claude",
                "currentNode": "UK-Node-01",
                "exitIp": "203.0.113.10",
                "country": country,
                "chainVerified": True,
                "observedChains": [["Claude", "UK-Node-01"]],
                "tun": {"enable": True},
            },
        }

    def test_plan_apply_rollback(self) -> None:
        (self.sysroot / "etc" / "opt" / "chrome").mkdir(parents=True)
        profile_dir = self.home / ".mozilla" / "firefox" / "abc.default-release"
        profile_dir.mkdir(parents=True)
        (profile_dir / "prefs.js").write_text("", encoding="utf-8")

        engine = Engine(ClientConfig.load(), home=self.home)
        plan = engine.create_plan(self._fake_preflight(), country="AUTO", options={"ipv6": True}, save=True)
        self.assertTrue(plan["changed"])
        ops = {item["operation"]: item["changed"] for item in plan["items"]}
        self.assertTrue(ops["system"])
        self.assertTrue(ops["ipv6"])
        self.assertTrue(ops["chrome"])
        self.assertTrue(ops["firefox"])
        self.assertNotIn("fonts", ops)  # no CJK fonts in fake sysroot -> item skipped
        self.assertTrue(plan["warnings"])

        fake_clash = mock.Mock()
        fake_clash.discover.return_value.probe.return_value = self._fake_preflight()["clash"]
        with mock.patch.object(engine_mod, "ClashClient", fake_clash), mock.patch.object(engine_mod, "is_root", return_value=True):
            state = engine.apply_plan(Path(plan["planPath"]))
        self.assertEqual(state["status"], "COMMITTED", state.get("errors"))
        self.assertEqual(system_identity.read_timezone(), "Europe/London")
        self.assertTrue(chrome.chrome_matches(regions.get_region("GB"), engine.config))
        self.assertTrue(firefox.firefox_matches(regions.get_region("GB"), self.home))

        with mock.patch.object(engine_mod, "is_root", return_value=True):
            rolled = engine.rollback(plan["transactionId"])
        self.assertEqual(rolled["status"], "ROLLED_BACK", rolled.get("errors"))
        self.assertEqual(system_identity.read_timezone(), "")
        self.assertFalse(chrome.chrome_matches(regions.get_region("GB"), engine.config))
        self.assertFalse(firefox.firefox_matches(regions.get_region("GB"), self.home))

    def test_plan_rejects_country_mismatch(self) -> None:
        engine = Engine(ClientConfig.load(), home=self.home)
        with self.assertRaises(RuntimeError):
            engine.create_plan(self._fake_preflight("GB"), country="US", timezone="America/New_York")


class FontTests(LinuxCliTestCase):
    def _pick_source_font(self) -> Path | None:
        candidates = []
        if os.name == "nt":
            windows_fonts = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "Fonts"
            candidates = [windows_fonts / "simhei.ttf", windows_fonts / "simsun.ttc", windows_fonts / "msyh.ttc"]
        else:
            candidates = list(Path("/usr/share/fonts").glob("**/*.ttf"))[:1]
        for path in candidates:
            if path.exists():
                return path
        return None

    def test_clone_and_rollback(self) -> None:
        try:
            import fontTools  # noqa: F401
        except ImportError:
            self.skipTest("fontTools not installed")
        source = self._pick_source_font()
        if source is None:
            self.skipTest("no source font on this machine")
        target_dir = self.sysroot / "usr" / "share" / "fonts" / "truetype" / "test"
        target_dir.mkdir(parents=True)
        suffix = source.suffix.lower()
        target = target_dir / ("NotoSansCJK-Regular" + suffix)
        shutil.copyfile(source, target)
        self.assertTrue(fonts.discover_sources())
        manager = fonts.FontManager(self.home)
        self.assertFalse(manager.matches())
        manifest = manager.install_all()
        self.assertTrue(manifest["fonts"])
        self.assertTrue(manager.matches())
        destination = manager.destination(target.resolve())
        self.assertTrue(destination.exists())
        descriptions = fonts.describe_clone(destination)
        self.assertTrue(all(item["family"] == "CEC Sans" for item in descriptions))
        manager.rollback(manifest)
        self.assertFalse(destination.exists())
        self.assertFalse(manager.matches())

    def test_fontconfig_hide(self) -> None:
        try:
            import fontTools  # noqa: F401
        except ImportError:
            self.skipTest("fontTools not installed")
        source = self._pick_source_font()
        if source is None:
            self.skipTest("no source font on this machine")
        target_dir = self.sysroot / "usr" / "share" / "fonts" / "truetype" / "test"
        target_dir.mkdir(parents=True)
        target = target_dir / ("NotoSansCJK-Regular" + source.suffix.lower())
        shutil.copyfile(source, target)
        self.assertFalse(fonts.fontconfig_matches(self.home))
        backup = fonts.apply_fontconfig(self.home)
        self.assertTrue(fonts.fontconfig_matches(self.home))
        text = fonts.fontconfig_conf_path(self.home).read_text(encoding="utf-8")
        self.assertIn("<rejectfont>", text)
        self.assertIn("<prefer><family>CEC Sans</family></prefer>", text)
        fonts.restore_fontconfig(backup)
        self.assertFalse(fonts.fontconfig_matches(self.home))
        self.assertFalse(fonts.fontconfig_conf_path(self.home).exists())


class LicensingTests(LinuxCliTestCase):
    def test_unactivated_status(self) -> None:
        manager = licensing.LicenseManager(ClientConfig.load())
        self.assertEqual(manager.status(allow_network=False)["state"], "unactivated")

    def test_installation_id_persisted(self) -> None:
        manager = licensing.LicenseManager(ClientConfig.load())
        first = manager.installation_id()
        second = licensing.LicenseManager(ClientConfig.load()).installation_id()
        self.assertEqual(first, second)
        self.assertEqual(len(first), 32)

    def test_verify_payload_rejects_tamper(self) -> None:
        try:
            from cryptography.hazmat.primitives import serialization
            from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
        except ImportError:
            self.skipTest("cryptography not installed")
        private = Ed25519PrivateKey.generate()
        public = serialization.load_pem_public_key(
            private.public_key().public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo)
        )
        raw = json.dumps({"licenseId": "x", "exp": "2099-01-01T00:00:00+00:00"}).encode()
        import base64
        b64 = lambda data: base64.urlsafe_b64encode(data).rstrip(b"=").decode()  # noqa: E731
        token = b64(raw) + "." + b64(private.sign(raw))
        self.assertEqual(licensing.verify_payload(token, public)["licenseId"], "x")
        bad = b64(raw.replace(b"x", b"y")) + "." + b64(private.sign(raw))
        with self.assertRaises(Exception):
            licensing.verify_payload(bad, public)


@unittest.skipUnless(_yaml is not None, "PyYAML not installed")
class ClashAlignTests(LinuxCliTestCase):
    def _seed(self, strict_route: bool = False, auto_update: bool = True) -> None:
        data_dir = self.home / ".local" / "share" / clash_align.APP_ID
        (data_dir / "profiles").mkdir(parents=True)
        (data_dir / "profiles" / "Rbg.yaml").write_text(
            "find-process-mode: strict\n"
            "ipv6: false\n"
            "dns:\n"
            "  enable: true\n"
            "  ipv6: false\n"
            "  nameserver-policy:\n"
            "    \"geosite:cn\": system\n"
            "    \"geosite:anthropic\": https://1.1.1.1/dns-query#Claude\n"
            "rules:\n"
            "- DOMAIN-KEYWORD,host,DIRECT\n"
            "- PROCESS-NAME,claude.exe,Claude\n"
            "- PROCESS-NAME,claude,Claude\n"
            "- DOMAIN-SUFFIX,anthropic.com,Claude\n"
            "- MATCH,DIRECT\n",
            encoding="utf-8",
        )
        (data_dir / "profiles" / "merge.yaml").write_text(
            "dns:\n  ipv6: true\n  nameserver:\n  - https://1.1.1.1/dns-query#PROXY\n"
            "tun:\n  strict-route: false\n",
            encoding="utf-8",
        )
        (data_dir / "profiles" / "rules.yaml").write_text(
            "prepend:\n- PROCESS-NAME,claude,Claude\n- DOMAIN-KEYWORD,host,DIRECT\nappend: []\ndelete: []\n",
            encoding="utf-8",
        )
        (data_dir / "profiles.yaml").write_text(
            "current: Rbg\nitems:\n- uid: Rbg\n  type: remote\n  file: Rbg.yaml\n"
            f"  option:\n    allow_auto_update: {'true' if auto_update else 'false'}\n"
            "    update_interval: 24\n    merge: merge\n    rules: rules\n",
            encoding="utf-8",
        )
        (data_dir / "config.yaml").write_text(
            f"mode: rule\nipv6: false\ntun:\n  enable: true\n  strict-route: {'true' if strict_route else 'false'}\n",
            encoding="utf-8",
        )
        (data_dir / "clash-verge.yaml").write_text(
            f"mode: rule\nipv6: false\ntun:\n  enable: true\n  strict-route: {'true' if strict_route else 'false'}\n",
            encoding="utf-8",
        )
        self.runtime = self.temp / "runtime.yaml"
        self.runtime.write_text(
            f"mode: rule\nipv6: false\ntun:\n  enable: true\n  strict-route: {'true' if strict_route else 'false'}\n",
            encoding="utf-8",
        )
        self.env.stop()
        self.env = mock.patch.dict(os.environ, {
            "CLAUDE_ENV_SYSROOT": str(self.sysroot),
            "CLAUDE_ENV_USER_HOME": str(self.home),
            "CLAUDE_ENV_HOME": str(self.state),
            "CLAUDE_ENV_CONFIG_HOME": str(self.config),
            "CLAUDE_ENV_RUNTIME_CONFIG": str(self.runtime),
        })
        self.env.start()

    def test_align_fixes_dns_tun_rules_and_reboot_drift(self) -> None:
        self._seed()
        result = clash_align.align_clash(ClientConfig.load(), reload_clash=False)
        self.assertTrue(result["ok"])
        self.assertTrue(result["runtimeChanged"])
        data_dir = self.home / ".local" / "share" / clash_align.APP_ID
        for name in ("config.yaml", "clash-verge.yaml", "profiles/Rbg.yaml", "profiles/merge.yaml"):
            parsed = clash_align.yaml.safe_load((data_dir / name).read_text(encoding="utf-8"))
            self.assertEqual(parsed["find-process-mode"], "strict", name)
            self.assertFalse(parsed["ipv6"], name)
            self.assertEqual(parsed["tun"]["strict-route"], True, name)
            self.assertFalse(parsed["tun"]["ipv6"], name)
            self.assertFalse(parsed["dns"]["ipv6"], name)
            self.assertEqual(parsed["dns"]["nameserver-policy"]["geosite:cn"], "system", name)
            self.assertEqual(parsed["dns"]["nameserver"][0], "https://1.1.1.1/dns-query#Claude", name)
        runtime = clash_align.yaml.safe_load(self.runtime.read_text(encoding="utf-8"))
        self.assertEqual(runtime["tun"]["strict-route"], True)
        self.assertFalse(runtime["tun"]["ipv6"])
        sub = clash_align.yaml.safe_load((data_dir / "profiles/Rbg.yaml").read_text(encoding="utf-8"))
        rules = sub["rules"]
        self.assertEqual(rules[0], "PROCESS-NAME,claude-desktop,Claude")
        self.assertFalse(any("claude.exe" in r for r in rules))
        self.assertEqual(sum(1 for r in rules if r == "PROCESS-NAME,claude,Claude"), 1)
        self.assertEqual(rules.index("DOMAIN-KEYWORD,host,DIRECT") > rules.index("DOMAIN-SUFFIX,anthropic.com,Claude"), True)
        enh = clash_align.yaml.safe_load((data_dir / "profiles/rules.yaml").read_text(encoding="utf-8"))
        self.assertEqual(enh["prepend"], [])
        profiles = clash_align.yaml.safe_load((data_dir / "profiles.yaml").read_text(encoding="utf-8"))
        self.assertFalse(profiles["items"][0]["option"]["allow_auto_update"])
        self.assertEqual(profiles["items"][0]["option"]["update_interval"], 0)

    def test_align_idempotent(self) -> None:
        self._seed()
        clash_align.align_clash(ClientConfig.load(), reload_clash=False)
        second = clash_align.align_clash(ClientConfig.load(), reload_clash=False)
        for name in ("config.yaml", "profiles/Rbg.yaml", "profiles/merge.yaml", "profiles/rules.yaml", "profiles.yaml"):
            self.assertFalse(any(name in path for path in second["changed"]), name)
        self.assertFalse(second["runtimeChanged"])

    def test_align_creates_backup(self) -> None:
        self._seed()
        result = clash_align.align_clash(ClientConfig.load(), reload_clash=False)
        backup = Path(result["backup"])
        self.assertTrue(backup.is_dir())
        self.assertTrue(any(p.name.endswith("Rbg.yaml") for p in backup.iterdir()))


class NetworkManagerTests(unittest.TestCase):
    def _row(self, name: str, method: str) -> dict:
        return {"name": name, "type": "802-11-wireless", "uuid": name, "method": method}

    def test_apply_disables_all_wifi_and_restores(self) -> None:
        rows = [self._row("a", "auto"), self._row("b", "disabled"), self._row("c", "auto")]
        backup = {"supported": True, "connections": rows}
        with mock.patch.object(nm_ipv6, "available", return_value=True), \
             mock.patch.object(nm_ipv6, "_connections", side_effect=[rows, rows, [self._row("a", "disabled"), self._row("b", "disabled"), self._row("c", "disabled")], [self._row("a", "disabled"), self._row("b", "disabled"), self._row("c", "disabled")]]), \
             mock.patch.object(nm_ipv6, "run", return_value=mock.Mock(returncode=0)) as run_mock:
            changed = nm_ipv6.apply()
        self.assertEqual(changed, ["a", "c"])
        calls = [call.args[0] for call in run_mock.call_args_list]
        self.assertIn(["nmcli", "connection", "modify", "a", "ipv6.method", "disabled"], calls)
        self.assertNotIn(["nmcli", "connection", "modify", "b", "ipv6.method", "disabled"], calls)
        current = [self._row("a", "disabled"), self._row("b", "disabled"), self._row("c", "disabled")]
        with mock.patch.object(nm_ipv6, "available", return_value=True), \
             mock.patch.object(nm_ipv6, "_connections", return_value=current), \
             mock.patch.object(nm_ipv6, "run", return_value=mock.Mock(returncode=0)) as run_mock:
            restored = nm_ipv6.restore(backup)
        self.assertEqual(sorted(restored), ["a", "c"])
        calls = [call.args[0] for call in run_mock.call_args_list]
        self.assertIn(["nmcli", "connection", "modify", "a", "ipv6.method", "auto"], calls)


class GuardConfigTests(unittest.TestCase):
    def test_example_config_loads(self) -> None:
        example = json.loads((ROOT / "scripts" / "guard" / "guardian.config.example.json").read_text(encoding="utf-8"))
        cfg = watcher.GuardConfig.from_dict(example)
        self.assertEqual(cfg.claude_procs, ["claude", "claude-desktop"])
        self.assertEqual(cfg.client_procs, ["agentero", "Agentero"])
        self.assertEqual(cfg.claude_cmd_patterns, ["@anthropic-ai/claude-code", "claude-code/cli.js"])
        self.assertTrue(cfg.strict_network)
        self.assertFalse(cfg.require_tun)
        self.assertFalse(cfg.allow_root)
        self.assertEqual(cfg.block_mode, "dest")
        self.assertIn("160.79.104.0/21", cfg.block_cidrs)
        self.assertIn("2607:6bc0::/32", cfg.block_cidrs)
        self.assertEqual(cfg.expect_country, "GB")
        self.assertEqual(cfg.reconcile_sec, 10.0)
        self.assertEqual(cfg.fail_threshold, 2)
        self.assertEqual(cfg.ws_dead_sec, 3.0)
        self.assertEqual(cfg.dial_fail_threshold, 2)
        self.assertEqual(cfg.controller, "auto")

    def test_root_service_socket_discovery(self) -> None:
        from cec_linux import clash as clash_mod
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            sock = root / "run" / "clash-verge-service" / "users" / "1000" / "verge-mihomo.sock"
            sock.parent.mkdir(parents=True)
            sock.write_text("")
            fake_config = self.config if hasattr(self, "config") else ClientConfig()
            with mock.patch.object(clash_mod, "sysroot", return_value=root):
                candidates = clash_mod._candidate_configs(fake_config)
            controllers = [item["controller"] for item in candidates]
            self.assertIn("unix://" + str(sock), controllers)

    def test_list_values_accept_comma_string(self) -> None:
        cfg = watcher.GuardConfig.from_dict({"clientProcs": "agentero, Agentero", "claudeCmdPatterns": ["cli.js"]})
        self.assertEqual(cfg.client_procs, ["agentero", "Agentero"])
        self.assertEqual(cfg.claude_cmd_patterns, ["cli.js"])

    def test_controller_host_port(self) -> None:
        self.assertEqual(watcher.GuardConfig(controller="127.0.0.1:9097").controller_host_port(), ("127.0.0.1", 9097))
        self.assertEqual(watcher.GuardConfig(controller="http://10.0.0.2:9090/").controller_host_port(), ("10.0.0.2", 9090))
        self.assertEqual(controller_parts("unix:///run/clash-verge-service/users/1000/verge-mihomo.sock")[0], "unix")


class WatcherMatchTests(unittest.TestCase):
    cfg = watcher.GuardConfig()

    def test_claude_desktop(self) -> None:
        info = watcher.ProcInfo(pid=100, ppid=1, comm="claude", cmdline="/usr/bin/claude --version")
        self.assertEqual(watcher.classify(info, self.cfg, self_pid=999), "claudeProcs")

    def test_claude_code_npm(self) -> None:
        info = watcher.ProcInfo(101, 1, "node", "node /usr/lib/node_modules/@anthropic-ai/claude-code/cli.js")
        self.assertEqual(watcher.classify(info, self.cfg, self_pid=999), "claudeCmdPatterns")
        other = watcher.ProcInfo(102, 1, "node", "node /home/u/app/server.js")
        self.assertIsNone(watcher.classify(other, self.cfg, self_pid=999))
        bash = watcher.ProcInfo(103, 1, "bash", "grep @anthropic-ai/claude-code")
        self.assertIsNone(watcher.classify(bash, self.cfg, self_pid=999))

    def test_agentero_root(self) -> None:
        info = watcher.ProcInfo(200, 1, "agentero", "/usr/bin/agentero")
        self.assertEqual(watcher.classify(info, self.cfg, self_pid=999), "clientProcs")

    def test_client_tree_descendant(self) -> None:
        table = {
            1: watcher.ProcInfo(1, 0, "systemd", ""),
            200: watcher.ProcInfo(200, 1, "agentero", "/usr/bin/agentero"),
            201: watcher.ProcInfo(201, 200, "claude", "claude"),
        }
        with mock.patch.object(watcher, "read_proc", side_effect=lambda pid: table.get(pid)):
            info = watcher.ProcInfo(205, 201, "codex", "codex")
            self.assertEqual(watcher.classify(info, self.cfg, self_pid=999), "clientProcs-tree")

    def test_self_commands_and_self_pid_excluded(self) -> None:
        guard = watcher.ProcInfo(300, 1, "claude", "/bin/bash /opt/guard.sh")
        self.assertIsNone(watcher.classify(guard, self.cfg, self_pid=999))
        watcher_self = watcher.ProcInfo(301, 1, "python3", "python3 main.py watch")
        self.assertIsNone(watcher.classify(watcher_self, self.cfg, self_pid=999))
        same = watcher.ProcInfo(302, 1, "claude", "claude")
        self.assertIsNone(watcher.classify(same, self.cfg, self_pid=302))

    def test_collect_tree(self) -> None:
        table = {
            1: watcher.ProcInfo(1, 0, "init", ""),
            10: watcher.ProcInfo(10, 1, "agentero", ""),
            11: watcher.ProcInfo(11, 10, "bash", ""),
            12: watcher.ProcInfo(12, 11, "claude", ""),
            20: watcher.ProcInfo(20, 1, "other", ""),
        }
        self.assertEqual(watcher.collect_tree(table, {10}), {10, 11, 12})


class NetlinkParseTests(unittest.TestCase):
    @staticmethod
    def _proc_msg(what: int, data: bytes) -> bytes:
        cn = struct.pack("=IIIIHH", watcher.CN_IDX_PROC, watcher.CN_VAL_PROC, 0, 0, 16 + len(data), 0)
        body = cn + struct.pack("=IIQ", what, 0, 0) + data
        return struct.pack("=IHHII", 16 + len(body), watcher.NLMSG_DONE, 0, 0, 1234) + body

    def test_parse_fork_exec_exit(self) -> None:
        fork = self._proc_msg(watcher.PROC_EVENT_FORK, struct.pack("=IIII", 100, 100, 200, 200))
        exec_ = self._proc_msg(watcher.PROC_EVENT_EXEC, struct.pack("=II", 200, 200))
        exit_ = self._proc_msg(watcher.PROC_EVENT_EXIT, struct.pack("=IIII", 200, 200, 0, 9))
        self.assertEqual(
            watcher.parse_proc_events(fork + exec_ + exit_),
            [("fork", 200, 200), ("exec", 200, 200), ("exit", 200, 200)],
        )

    def test_ignore_foreign_messages(self) -> None:
        foreign = struct.pack("=IHHII", 16 + 20, watcher.NLMSG_DONE, 0, 0, 1) + struct.pack("=IIIIHH", 9, 9, 0, 0, 0, 0)
        self.assertEqual(watcher.parse_proc_events(foreign), [])

    def test_parse_link_and_route(self) -> None:
        link_body = struct.pack("=BBHiII", 0, 0, 1, 3, watcher.IFF_UP | watcher.IFF_RUNNING, 0)
        link = struct.pack("=IHHII", 16 + len(link_body), watcher.RTM_NEWLINK, 0, 0, 0) + link_body
        route_body = struct.pack("=BBBBBBBB", 2, 0, 0, 0, 254, 3, 0, 1) + struct.pack("=I", 0)
        route = struct.pack("=IHHII", 16 + len(route_body), watcher.RTM_DELROUTE, 0, 0, 0) + route_body
        self.assertEqual(
            watcher.parse_route_events(link + route),
            [("link", 3, watcher.IFF_UP | watcher.IFF_RUNNING), ("route", 0, 1)],
        )


class WebSocketParseTests(unittest.TestCase):
    def test_text_and_ping(self) -> None:
        buf = watcher.WSBuffer()
        self.assertEqual(buf.feed(bytes([0x81, 0x05]) + b"hello"), [("text", "hello")])
        self.assertEqual(buf.feed(bytes([0x89, 0x02]) + b"hi"), [("ping", b"hi")])

    def test_partial_and_fragmented(self) -> None:
        buf = watcher.WSBuffer()
        self.assertEqual(buf.feed(bytes([0x81, 0x05]) + b"he"), [])
        self.assertEqual(buf.feed(b"llo"), [("text", "hello")])
        buf2 = watcher.WSBuffer()
        self.assertEqual(buf2.feed(bytes([0x01, 0x03]) + b"abc"), [])
        self.assertEqual(buf2.feed(bytes([0x80, 0x03]) + b"def"), [("text", "abcdef")])

    def test_extended_length(self) -> None:
        buf = watcher.WSBuffer()
        payload = b"x" * 200
        frame = bytes([0x81, 126]) + struct.pack("!H", 200) + payload
        events = buf.feed(frame)
        self.assertEqual(events[0][0], "text")
        self.assertEqual(len(events[0][1]), 200)

    def test_close_frame(self) -> None:
        buf = watcher.WSBuffer()
        self.assertEqual(buf.feed(bytes([0x88, 0x00])), [("close", b"")])


class MiniWSTest(unittest.TestCase):
    def test_handshake_and_message(self) -> None:
        import base64
        import hashlib

        server = socket.socket()
        server.bind(("127.0.0.1", 0))
        server.listen(1)
        port = server.getsockname()[1]
        received: dict[str, str] = {}

        def serve() -> None:
            conn, _addr = server.accept()
            data = b""
            while b"\r\n\r\n" not in data:
                chunk = conn.recv(4096)
                if not chunk:
                    break
                data += chunk
            text = data.decode("utf-8", errors="replace")
            received["req"] = text
            key = ""
            for line in text.split("\r\n"):
                if line.lower().startswith("sec-websocket-key:"):
                    key = line.split(":", 1)[1].strip()
            accept = base64.b64encode(
                hashlib.sha1((key + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode()).digest()
            ).decode()
            conn.sendall((
                "HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                f"Sec-WebSocket-Accept: {accept}\r\n\r\n"
            ).encode())
            conn.sendall(bytes([0x81, 0x0B]) + b"hello world")
            time.sleep(0.3)
            conn.close()
            server.close()

        thread = threading.Thread(target=serve, daemon=True)
        thread.start()
        ws = watcher.MiniWS("127.0.0.1", port, "/logs", "s3cret", connect_timeout=3.0)
        ws.connect()
        events: list[tuple[str, object]] = []
        deadline = time.time() + 3
        while time.time() < deadline and not events:
            try:
                events.extend(ws.recv_events())
            except watcher.WSClosed:
                break
            if not events:
                time.sleep(0.02)
        ws.close()
        thread.join(timeout=2)
        self.assertIn("GET /logs HTTP/1.1", received.get("req", ""))
        self.assertIn("Authorization: Bearer s3cret", received.get("req", ""))
        self.assertEqual(events[0], ("text", "hello world"))

    def test_handshake_rejected(self) -> None:
        server = socket.socket()
        server.bind(("127.0.0.1", 0))
        server.listen(1)
        port = server.getsockname()[1]

        def serve() -> None:
            conn, _addr = server.accept()
            conn.recv(4096)
            conn.sendall(b"HTTP/1.1 401 Unauthorized\r\nContent-Length: 0\r\n\r\n")
            conn.close()
            server.close()

        thread = threading.Thread(target=serve, daemon=True)
        thread.start()
        ws = watcher.MiniWS("127.0.0.1", port, "/logs", "", connect_timeout=3.0)
        with self.assertRaises(watcher.WSClosed):
            ws.connect()
        thread.join(timeout=2)


class MihomoPayloadTests(unittest.TestCase):
    cfg = watcher.GuardConfig()

    def test_chain_violation(self) -> None:
        bad = {"connections": [{"metadata": {"process": "claude", "host": "api.anthropic.com"}, "chains": ["DIRECT"]}]}
        violation, details, activity = watcher.check_connections(bad, self.cfg)
        self.assertTrue(violation)
        self.assertTrue(activity)
        self.assertIn("claude->api.anthropic.com", details[0])

    def test_chain_ok_and_transient(self) -> None:
        ok = {"connections": [{"metadata": {"process": "claude"}, "chains": ["Claude", "UK-Node-01"]}]}
        self.assertEqual(watcher.check_connections(ok, self.cfg), (False, [], True))
        empty = {"connections": [{"metadata": {"process": "claude"}, "chains": []}]}
        self.assertEqual(watcher.check_connections(empty, self.cfg), (False, [], False))
        other = {"connections": [{"metadata": {"process": "firefox"}, "chains": ["DIRECT"]}]}
        self.assertEqual(watcher.check_connections(other, self.cfg), (False, [], False))
        agentero = {"connections": [{"metadata": {"process": "agentero"}, "chains": ["DIRECT"]}]}
        # A third-party client's non-Anthropic traffic is legitimate: it must
        # not trigger a Claude-group chain violation (the 2026-12-25 outage).
        self.assertEqual(watcher.check_connections(agentero, self.cfg), (False, [], False))
        agentero_claude = {
            "connections": [
                {"metadata": {"process": "agentero", "host": "api.anthropic.com"}, "chains": ["PROXY"]}
            ]
        }
        self.assertTrue(watcher.check_connections(agentero_claude, self.cfg)[0])
        claude_github = {
            "connections": [{"metadata": {"process": "claude", "host": "github.com"}, "chains": ["PROXY"]}]
        }
        violation, _details, activity = watcher.check_connections(claude_github, self.cfg)
        self.assertFalse(violation)
        self.assertTrue(activity)

    def test_dial_failure(self) -> None:
        self.assertTrue(watcher.is_dial_failure(
            "[TCP] dial Claude (match Rule) 127.0.0.1:5000 --> claude.ai:443 error: dial tcp 1.2.3.4:443: i/o timeout",
            self.cfg,
        ))
        self.assertTrue(watcher.is_dial_failure("dial DIRECT (match ...) error: connection refused claude.ai:443", self.cfg))
        self.assertFalse(watcher.is_dial_failure("[TCP] dial Claude (match Rule) 127.0.0.1:1 --> x.com:443 ok", self.cfg))
        self.assertFalse(watcher.is_dial_failure("[DNS] resolve failed for unrelated.com", self.cfg))

    def test_ws_log_entry_filter(self) -> None:
        self.assertFalse(watcher.is_ws_log_failure({"type": "info", "payload": "dial Claude error"}, self.cfg))
        self.assertTrue(watcher.is_ws_log_failure({"type": "warning", "payload": "dial Claude (match) error: timeout"}, self.cfg))


class NftRulesetTests(unittest.TestCase):
    def test_default_ruleset(self) -> None:
        text = watcher.nft_ruleset_text(watcher.GuardConfig())
        self.assertIn("table inet claude_guard", text)
        self.assertIn('oifname "lo" accept', text)
        # root (mihomo/guard) is not blanket-allowed by default: sudo must not
        # bypass the destination block.
        self.assertNotIn("meta skuid 0 accept", text)
        # Static Anthropic CIDRs are always blocked even when DNS fails.
        self.assertIn("160.79.104.0/21", text)
        self.assertIn("2607:6bc0::/32", text)
        self.assertIn("counter drop", text)

    def test_no_cidrs_no_ips_never_whole_machine_drop(self) -> None:
        text = watcher.nft_ruleset_text(watcher.GuardConfig(block_cidrs=[]))
        self.assertNotIn("counter drop", text)
        self.assertIn("process kill only", text)

    def test_allow_root_is_explicit_opt_in(self) -> None:
        text = watcher.nft_ruleset_text(watcher.GuardConfig(allow_root=True))
        self.assertIn("meta skuid 0 accept", text)

    def test_full_block_mode_drops_all_non_root(self) -> None:
        text = watcher.nft_ruleset_text(watcher.GuardConfig(block_mode="full"))
        self.assertIn("meta skuid 0 accept", text)
        self.assertIn("    counter drop", text)
        self.assertNotIn("ip daddr", text)

    def test_exit_endpoint_allow(self) -> None:
        text = watcher.nft_ruleset_text(watcher.GuardConfig(exit_ip="203.0.113.10", exit_port=443))
        self.assertIn("ip daddr 203.0.113.10 tcp dport 443 accept", text)
        self.assertIn("ip daddr 203.0.113.10 udp dport 443 accept", text)
        v6 = watcher.nft_ruleset_text(watcher.GuardConfig(exit_ip="2001:db8::1", exit_port=443))
        self.assertIn("ip6 daddr 2001:db8::1 tcp dport 443 accept", v6)

    def test_destination_only_blocks(self) -> None:
        text = watcher.nft_ruleset_text(watcher.GuardConfig(block_cidrs=[]), ["203.0.113.10", "2001:db8::1"])
        self.assertIn("ip daddr { 203.0.113.10 } counter drop", text)
        self.assertIn("ip6 daddr { 2001:db8::1 } counter drop", text)
        self.assertIn('oifname "lo" accept', text)

    def test_usable_ip_keeps_fakeip(self) -> None:
        self.assertTrue(watcher._usable_ip("198.18.0.6"))
        self.assertFalse(watcher._usable_ip("127.0.0.1"))
        self.assertFalse(watcher._usable_ip("172.23.1.1"))
        self.assertFalse(watcher._usable_ip("::1"))
        self.assertTrue(watcher._usable_ip("160.79.104.10"))


class FakeChecker:
    def __init__(self, result: watcher.CheckResult):
        self.result = result
        self.calls = 0

    def check(self) -> watcher.CheckResult:
        self.calls += 1
        return self.result


class WatcherStateMachineTests(LinuxCliTestCase):
    def setUp(self) -> None:
        super().setUp()
        self._patches = [
            mock.patch.object(watcher.GuardActions, "kill_guarded", lambda _self: []),
            mock.patch.object(watcher.GuardActions, "_nft_apply", lambda _self, _text: True),
            mock.patch.object(watcher.GuardActions, "_nft_delete", lambda _self: None),
        ]
        for patcher in self._patches:
            patcher.start()

    def tearDown(self) -> None:
        for patcher in self._patches:
            patcher.stop()
        super().tearDown()

    def _make(self, result: watcher.CheckResult, running: bool = True) -> tuple[watcher.Watcher, FakeChecker, watcher.GuardActions]:
        cfg = watcher.GuardConfig(reconcile_sec=10.0, fail_threshold=2, ok_threshold=2, trace_min_interval_sec=1.0)
        root = self.temp / "guard"
        actions = watcher.GuardActions(cfg, root)
        checker = FakeChecker(result)
        self.now = 100.0
        guarded = {123: ("claudeProcs", watcher.ProcInfo(123, 1, "claude", "claude"))} if running else {}
        obj = watcher.Watcher(
            cfg, root, checker=checker, actions=actions, clock=lambda: self.now, scan=lambda: dict(guarded)
        )
        # Most tests exercise an armed guard (it has verified health at least once).
        obj.armed = True
        return obj, checker, actions

    def test_activation_healthy_keeps_open(self) -> None:
        obj, checker, actions = self._make(watcher.CheckResult(True, loc="GB"))
        self.assertEqual(obj.evaluate("guarded process exec", quick_retry=True), "healthy")
        self.assertEqual(actions.state(), "open")
        self.assertEqual(checker.calls, 1)

    def test_activation_hard_failure_blocks_immediately(self) -> None:
        obj, _checker, actions = self._make(watcher.CheckResult(False, "exit US != GB", hard=True, loc="US"))
        self.assertEqual(obj.evaluate("guarded process exec", quick_retry=True), "blocked")
        self.assertEqual(actions.state(), "blocked")

    def test_idle_skips_check(self) -> None:
        obj, checker, _actions = self._make(watcher.CheckResult(False, "controller unreachable", hard=True), running=False)
        self.assertEqual(obj.evaluate("reconcile"), "idle")
        self.assertEqual(checker.calls, 0)

    def test_soft_failure_counts_then_blocks(self) -> None:
        obj, checker, actions = self._make(watcher.CheckResult(False, "mode=global", hard=False))
        self.assertEqual(obj.evaluate("guarded process exec", quick_retry=True), "failed")
        self.assertIsNotNone(obj.retry_at)
        self.now += 0.5
        self.assertEqual(obj.evaluate("retry"), "blocked")
        self.assertEqual(actions.state(), "blocked")
        self.assertEqual(checker.calls, 2)

    def test_blocked_needs_ok_threshold_to_unblock(self) -> None:
        obj, checker, actions = self._make(watcher.CheckResult(True, loc="GB"))
        actions.block("test")
        self.assertEqual(actions.state(), "blocked")
        self.assertEqual(obj.evaluate("recovery check"), "healthy")
        self.assertEqual(actions.state(), "blocked")
        self.assertEqual(obj.evaluate("recovery check"), "healthy")
        self.assertEqual(actions.state(), "open")

    def test_dial_failures_block(self) -> None:
        obj, _checker, actions = self._make(watcher.CheckResult(True, loc="GB"))
        entry = {"type": "warning", "payload": "[TCP] dial Claude (match Rule) 127.0.0.1:1 --> claude.ai:443 error: timeout"}
        self.assertEqual(obj.on_log(entry), "failed")
        self.assertEqual(actions.state(), "open")
        self.assertEqual(obj.on_log(entry), "blocked")
        self.assertEqual(actions.state(), "blocked")

    def test_connection_chain_violation_blocks(self) -> None:
        obj, _checker, actions = self._make(watcher.CheckResult(True, loc="GB"))
        payload = {"connections": [{"metadata": {"process": "claude", "host": "claude.ai"}, "chains": ["DIRECT"]}]}
        self.assertEqual(obj.on_connections(payload), "blocked")
        self.assertEqual(actions.state(), "blocked")

    def test_connection_activity_triggers_trace(self) -> None:
        obj, checker, actions = self._make(watcher.CheckResult(True, loc="GB"))
        payload = {"connections": [{"metadata": {"process": "claude", "host": "claude.ai"}, "chains": ["Claude", "n"]}]}
        self.assertEqual(obj.on_connections(payload), "healthy")
        self.assertEqual(checker.calls, 1)
        # throttled within traceMinIntervalSec
        self.assertEqual(obj.on_connections(payload), "idle")
        self.assertEqual(checker.calls, 1)
        self.now += 2.0
        obj.on_connections(payload)
        self.assertEqual(checker.calls, 2)
        self.assertEqual(actions.state(), "open")

    def test_ws_dead_blocks_when_guarded_running(self) -> None:
        obj, _checker, actions = self._make(watcher.CheckResult(True, loc="GB"))
        obj.ws_connected = False
        obj.ws_lost_at = 100.0
        self.now = 102.0
        obj.check_ws_deadline()
        self.assertEqual(actions.state(), "open")
        self.now = 104.0
        obj.check_ws_deadline()
        self.assertEqual(actions.state(), "blocked")

    def test_ws_dead_ignored_when_idle(self) -> None:
        obj, _checker, actions = self._make(watcher.CheckResult(True, loc="GB"), running=False)
        obj.ws_lost_at = 100.0
        self.now = 110.0
        obj.check_ws_deadline()
        self.assertEqual(actions.state(), "open")

    def test_network_link_down_blocks(self) -> None:
        obj, checker, actions = self._make(watcher.CheckResult(False, "controller unreachable", hard=True))
        self.assertFalse(obj.on_network_events([("link", 3, 0)]))
        self.assertEqual(actions.state(), "blocked")
        self.assertEqual(checker.calls, 1)

    def test_network_link_up_schedules_verify(self) -> None:
        obj, checker, actions = self._make(watcher.CheckResult(True, loc="GB"))
        self.assertTrue(obj.on_network_events([("link", 3, watcher.IFF_UP | watcher.IFF_RUNNING)]))
        self.assertEqual(actions.state(), "open")
        self.assertEqual(checker.calls, 0)
        self.assertFalse(obj.on_network_events([("route", 0, 1)]))
        self.assertEqual(actions.state(), "open")

    def test_startup_blocks_when_guarded_running_and_unhealthy(self) -> None:
        # Fail-closed: a guarded process may not run when Clash/controller is
        # not up yet — there is no "armed" grace period.
        obj, _checker, actions = self._make(
            watcher.CheckResult(False, "controller unreachable", hard=True), running=True
        )
        self.assertEqual(obj.evaluate("startup"), "blocked")
        self.assertEqual(actions.state(), "blocked")

    def test_startup_does_not_block_when_idle(self) -> None:
        obj, checker, actions = self._make(
            watcher.CheckResult(False, "controller unreachable", hard=True), running=False
        )
        self.assertEqual(obj.evaluate("startup"), "idle")
        self.assertEqual(actions.state(), "open")
        self.assertEqual(checker.calls, 0)

    def test_ws_dead_and_link_down_block_even_before_first_healthy_check(self) -> None:
        obj, _checker, actions = self._make(
            watcher.CheckResult(False, "controller unreachable", hard=True), running=True
        )
        obj.ws_connected = False
        obj.ws_lost_at = 100.0
        self.now = 120.0
        obj.check_ws_deadline()
        self.assertEqual(actions.state(), "blocked")

    def test_unarmed_armed_by_first_healthy_check(self) -> None:
        obj, _checker, actions = self._make(watcher.CheckResult(True, loc="GB"))
        obj.armed = False
        self.assertEqual(obj.evaluate("startup"), "healthy")
        self.assertTrue(obj.armed)
        self.assertEqual(actions.state(), "open")

    def test_cleanup_on_exit_keeps_block_fail_closed(self) -> None:
        obj, _checker, actions = self._make(watcher.CheckResult(True, loc="GB"))
        actions.block("test")
        self.assertEqual(actions.state(), "blocked")
        actions.cleanup_on_exit()
        self.assertEqual(actions.state(), "blocked")

    def test_cleanup_on_exit_removes_table_when_open(self) -> None:
        obj, _checker, actions = self._make(watcher.CheckResult(True, loc="GB"))
        with mock.patch.object(watcher.GuardActions, "_nft_delete") as delete:
            actions.cleanup_on_exit()
        self.assertEqual(actions.state(), "open")
        self.assertTrue(delete.called)

    def test_reset_on_start_keeps_and_reapplies_stale_block(self) -> None:
        obj, _checker, actions = self._make(watcher.CheckResult(True, loc="GB"))
        actions.block("test")
        with mock.patch.object(watcher.GuardActions, "_nft_apply", return_value=True) as apply_rule, \
             mock.patch.object(watcher, "resolve_anthropic_ips", return_value=[]):
            actions.reset_on_start()
        self.assertEqual(actions.state(), "blocked")
        self.assertTrue(apply_rule.called)

    def test_cleanup_on_exit_skips_when_dry(self) -> None:
        obj, _checker, actions = self._make(watcher.CheckResult(True, loc="GB"))
        actions.dry = True
        actions.block("test")
        actions.cleanup_on_exit()
        self.assertEqual(actions.state(), "open")  # dry block wrote nothing

    def test_trace_timeout_is_soft_not_immediate_block(self) -> None:
        # 2026-12-26 01:07: one brief trace timeout used to kill Claude
        # Desktop/Claude Code instantly.  It must take failThreshold strikes.
        obj, _checker, actions = self._make(
            watcher.CheckResult(False, "trace failed (proxy/exit unreachable)", hard=False)
        )
        self.assertEqual(obj.evaluate("connection activity"), "failed")
        self.assertEqual(actions.state(), "open")
        self.now += 1.0
        self.assertEqual(obj.evaluate("connection activity"), "blocked")
        self.assertEqual(actions.state(), "blocked")

    def test_trace_timeout_neutral_never_blocks(self) -> None:
        # Guide §4.2: a bare trace timeout is record-only, not a leak.
        obj, _checker, actions = self._make(
            watcher.CheckResult(False, "trace unavailable (record only)", hard=False, neutral=True)
        )
        self.assertEqual(obj.evaluate("connection activity"), "failed")
        self.now += 1.0
        self.assertEqual(obj.evaluate("connection activity"), "failed")
        self.assertEqual(actions.state(), "open")

    def test_network_down_still_blocks_with_neutral_trace(self) -> None:
        # §7 #19: real link/route loss must still fail closed.
        obj, _checker, actions = self._make(
            watcher.CheckResult(False, "trace unavailable (record only)", hard=False, neutral=True)
        )
        self.assertFalse(obj.on_network_events([("link", 3, 0)]))
        self.assertEqual(actions.state(), "blocked")


class HealthCheckerTests(unittest.TestCase):
    def test_live_mixed_port_overrides_static_config(self) -> None:
        h = watcher.HealthChecker(watcher.GuardConfig(proxy_port=7897))
        seen: dict[str, object] = {}

        def fake_open(port=None):
            seen["port_open"] = port
            return True

        def fake_trace(port=None):
            seen["trace"] = port
            return "GB"

        with mock.patch.object(h, "_api", return_value=(200, json.dumps({"mode": "rule", "mixed-port": 7890}))), \
             mock.patch.object(h, "port_open", side_effect=fake_open), \
             mock.patch.object(h, "trace_loc", side_effect=fake_trace):
            result = h.check()
        self.assertTrue(result.ok)
        self.assertEqual(seen, {"port_open": 7890, "trace": 7890})

    def test_trace_timeout_is_soft(self) -> None:
        h = watcher.HealthChecker(watcher.GuardConfig(strict_network=True))
        with mock.patch.object(h, "_api", return_value=(200, json.dumps({"mode": "rule", "tun": {"enable": True}}))), \
             mock.patch.object(h, "port_open", return_value=True), \
             mock.patch.object(h, "trace_loc", return_value=""):
            result = h.check()
        self.assertFalse(result.ok)
        self.assertFalse(result.hard)

    def test_trace_timeout_neutral_when_strict_network_disabled(self) -> None:
        h = watcher.HealthChecker(watcher.GuardConfig(strict_network=False))
        with mock.patch.object(h, "_api", return_value=(200, json.dumps({"mode": "rule", "tun": {"enable": True}}))), \
             mock.patch.object(h, "port_open", return_value=True), \
             mock.patch.object(h, "trace_loc", return_value=""):
            result = h.check()
        self.assertFalse(result.ok)
        self.assertFalse(result.hard)
        self.assertTrue(result.neutral)


if __name__ == "__main__":
    unittest.main(verbosity=2)
