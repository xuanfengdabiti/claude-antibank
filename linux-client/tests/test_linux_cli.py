from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from cec_linux import chrome, engine as engine_mod, firefox, fonts, ipv6, licensing, proxyenv, regions, system_identity  # noqa: E402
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


if __name__ == "__main__":
    unittest.main(verbosity=2)
