from __future__ import annotations

import os
import platform
import re
import uuid
from pathlib import Path
from typing import Any

from cec_linux import chrome as chrome_mod
from cec_linux import firefox as firefox_mod
from cec_linux import fonts as fonts_mod
from cec_linux import clash_align as align_mod
from cec_linux import ipv6 as ipv6_mod
from cec_linux import proxyenv as proxyenv_mod
from cec_linux import system_identity as sysid
from cec_linux.clash import ClashClient, preflight as clash_preflight
from cec_linux.config import ClientConfig, state_root
from cec_linux.logs import get_logger
from cec_linux.models import PlanItem
from cec_linux.regions import RegionProfile, get_region
from cec_linux.util import atomic_write_json, chown_tree, is_root, iso_now, read_json, user_home, user_uid

log = get_logger("engine")
TRANSACTION_RE = re.compile(r"^[0-9a-f]{32}$")


class Engine:
    def __init__(self, config: ClientConfig | None = None, home: Path | None = None):
        self.config = config or ClientConfig.load()
        self.home = home or user_home()
        self.root = state_root()
        self.transactions = self.root / "transactions"
        self.transactions.mkdir(parents=True, exist_ok=True)

    # ------------------------------------------------------------------ plan

    def preflight(self) -> dict[str, Any]:
        return clash_preflight(self.config)

    def create_plan(
        self,
        preflight: dict[str, Any],
        country: str = "AUTO",
        timezone: str = "",
        options: dict[str, bool] | None = None,
        save: bool = True,
    ) -> dict[str, Any]:
        if not preflight.get("ok") or not preflight.get("clash"):
            raise RuntimeError(preflight.get("error") or "只读预检未通过。")
        observed = preflight["clash"]
        selected_country = observed["country"] if country in ("", "AUTO") else country.upper()
        if selected_country != observed["country"]:
            raise RuntimeError(f"选择地区 {selected_country} 与实际出口 {observed['country']} 不一致。")
        profile = get_region(selected_country, timezone)
        opts: dict[str, bool] = {
            "system": True,
            "clash": True,
            "ipv6": False,
            "proxyenv": False,
            "fonts": True,
            "fontconfig": False,
            "chrome": True,
            "firefox": True,
        }
        opts.update(options or {})
        warnings: list[str] = []

        if not opts["fonts"] and opts["fontconfig"]:
            opts["fontconfig"] = False
        if opts["fonts"] and not fonts_mod.discover_sources():
            opts["fonts"] = False
            opts["fontconfig"] = False
            warnings.append("未发现可克隆的中文字体（/usr/share/fonts），已跳过字体项。")
        if opts["fontconfig"] and not fonts_mod.discover_sources():
            opts["fontconfig"] = False
            warnings.append("未发现可克隆的中文字体，已跳过 fontconfig 隐藏项。")
        if opts["chrome"] and not chrome_mod.browser_policy_dirs():
            opts["chrome"] = False
            warnings.append("未检测到 Chrome/Chromium/Edge 的系统策略目录（/etc/opt/chrome、/etc/chromium、/etc/opt/edge），已跳过浏览器策略项。")
        if opts["firefox"] and not firefox_mod.firefox_profiles(self.home):
            opts["firefox"] = False
            warnings.append("未发现 Firefox 用户配置目录（~/.mozilla/firefox），已跳过 Firefox 项。")

        items: list[PlanItem] = []
        if opts["system"]:
            items.append(PlanItem(
                "system",
                f"时区 → {profile.timezone}；系统语言 → {profile.linux_locale}（/etc/locale.conf + ~/.config/environment.d）",
                not sysid.system_matches(profile, self.home),
            ))
        if opts.get("clash", True):
            items.append(PlanItem(
                "clash",
                "对齐 Clash 配置（规则置顶/DNS 分流/TUN strict-route/IPv6/进程识别/关闭自动更新）",
                align_mod.clash_needs_alignment(self.config),
            ))
        if opts["ipv6"]:
            items.append(PlanItem(
                "ipv6",
                "系统层禁用 IPv6（/etc/sysctl.d/99-claude-ipv6.conf + sysctl）",
                not ipv6_mod.ipv6_matches(),
            ))
        if opts["proxyenv"]:
            items.append(PlanItem(
                "proxyenv",
                f"写入用户级代理环境变量（~/.config/environment.d/{proxyenv_mod.FILE_NAME}，"
                f"HTTP(S)_PROXY/ALL_PROXY=http://127.0.0.1:{self.config.proxy_port}）供 Claude Code / 第三方客户端使用",
                not proxyenv_mod.proxyenv_matches(self.home, self.config.proxy_port),
            ))
        if opts["fonts"]:
            items.append(PlanItem(
                "fonts",
                "生成当前用户英文家族名字体副本（~/.local/share/fonts/ClaudeEnvClient + fc-cache）",
                not fonts_mod.FontManager(self.home).matches(),
            ))
        if opts["fontconfig"]:
            items.append(PlanItem(
                "fontconfig",
                "写入 fontconfig rejectfont/alias（隐藏中文原名，别名指向 CEC 克隆体）",
                not fonts_mod.fontconfig_matches(self.home),
            ))
        if opts["chrome"]:
            items.append(PlanItem(
                "chrome",
                "写入 Chrome/Chromium/Edge 持久策略（AcceptLanguages / DoH off / WebRTC / 定位拒绝）",
                not chrome_mod.chrome_matches(profile, self.config),
            ))
        if opts["firefox"]:
            items.append(PlanItem(
                "firefox",
                "写入 Firefox profile 的 user.js（语言 / DoH off / HTTP3 off / WebRTC off）",
                not firefox_mod.firefox_matches(profile, self.home),
            ))
        if not items:
            raise RuntimeError("没有选中任何配置项目（可能所有项目都被跳过或关闭）。")
        log.info("plan built: country=%s tz=%s locale=%s options=%s", selected_country, profile.timezone, profile.linux_locale, opts)
        for warning in warnings:
            log.warning("plan warning: %s", warning)
        for item in items:
            log.info("plan item: %s changed=%s desc=%s", item.operation, item.changed, item.description)

        transaction_id = uuid.uuid4().hex
        plan: dict[str, Any] = {
            "version": 1,
            "transactionId": transaction_id,
            "createdAt": iso_now(),
            "profile": profile.to_dict(),
            "options": opts,
            "warnings": warnings,
            "expected": {
                "country": observed["country"],
                "group": observed["group"],
                "currentNode": observed["currentNode"],
            },
            "items": [item.to_dict() for item in items],
            "status": "PLANNED",
        }
        plan["changed"] = any(item["changed"] for item in plan["items"])
        if not plan["changed"]:
            plan["status"] = "NO_CHANGES"
            return plan
        if save:
            directory = self.transactions / transaction_id
            atomic_write_json(directory / "plan.json", plan)
            plan["planPath"] = str(directory / "plan.json")
        return plan

    # ----------------------------------------------------------------- apply

    def _state_path(self, directory: Path) -> Path:
        return directory / "state.json"

    def _save_state(self, directory: Path, state: dict[str, Any]) -> None:
        atomic_write_json(self._state_path(directory), state)

    def apply_plan(self, plan_path: Path) -> dict[str, Any]:
        if not is_root():
            raise RuntimeError("应用配置需要 root 权限（请使用 sudo 运行）。")
        plan = read_json(plan_path, None)
        if not plan or not TRANSACTION_RE.fullmatch(str(plan.get("transactionId", ""))):
            raise ValueError("配置计划无效。")
        directory = plan_path.parent
        state: dict[str, Any] = {
            "transactionId": plan["transactionId"],
            "status": "APPLYING",
            "startedAt": iso_now(),
            "completed": [],
            "errors": [],
        }
        self._save_state(directory, state)
        atomic_write_json(self.root / "latest.json", {"transactionId": plan["transactionId"]})
        profile = RegionProfile(**plan["profile"])
        log.info("apply start: tx=%s country=%s tz=%s home=%s root=%s", plan["transactionId"], profile.country, profile.timezone, self.home, is_root())

        try:
            skip_license = os.environ.get("CLAUDE_ENV_SKIP_LICENSE") == "1"
            if self.config.require_license and not skip_license:
                from cec_linux.licensing import LicenseManager

                license_status = LicenseManager(self.config).status(allow_network=True)
                if license_status.get("state") not in ("active", "offline_grace"):
                    raise RuntimeError("许可证当前不可用于新的配置。")
                state["licenseState"] = license_status.get("state")

            clash = ClashClient.discover(self.config).probe()
            if clash["country"] != profile.country or clash["group"] != plan["expected"]["group"]:
                raise RuntimeError("应用前出口或分组发生变化，未做任何修改。")
            if not clash["chainVerified"]:
                raise RuntimeError("未能在 Clash 连接快照中确认检测链路经过 Claude 分组，未做任何修改。")
            log.info("pre-apply recheck ok: country=%s node=%s chainVerified=%s", clash["country"], clash["currentNode"], clash["chainVerified"])

            changed = {item["operation"]: bool(item["changed"]) for item in plan["items"]}
            if not any(changed.values()):
                state["status"] = "NO_CHANGES"
                state["finishedAt"] = iso_now()
                self._save_state(directory, state)
                log.info("apply: no changes needed")
                return state

            if changed.get("system"):
                log.info("apply operation: system")
                before = sysid.capture_system(self.home)
                state["completed"].append({"operation": "system", "data": before})
                self._save_state(directory, state)
                sysid.apply_system(profile, self.home)

            if changed.get("clash"):
                log.info("apply operation: clash")
                # Reload the running core right after aligning so the new
                # runtime config (strict-route/DNS/rules) takes effect now.
                align_result = align_mod.align_clash(self.config, reload_clash=True)
                state["completed"].append({"operation": "clash", "data": {
                    "backup": align_result.get("backup"),
                    "files": align_result.get("backupMap") or [],
                }})
                self._save_state(directory, state)
                if align_result.get("reloadError"):
                    log.warning("clash reload after align failed: %s", align_result["reloadError"])
                else:
                    log.info("clash runtime reloaded=%s", align_result.get("reloaded"))

            if changed.get("ipv6"):
                log.info("apply operation: ipv6")
                backup = ipv6_mod.capture_ipv6()
                state["completed"].append({"operation": "ipv6", "data": backup})
                self._save_state(directory, state)
                ipv6_mod.apply_ipv6()

            if changed.get("proxyenv"):
                log.info("apply operation: proxyenv")
                backup = proxyenv_mod.apply_proxyenv(self.home, self.config.proxy_port)
                state["completed"].append({"operation": "proxyenv", "data": backup})
                self._save_state(directory, state)

            if changed.get("fonts"):
                log.info("apply operation: fonts")
                manifest = fonts_mod.FontManager(self.home).install_all()
                state["completed"].append({"operation": "fonts", "data": manifest})
                self._save_state(directory, state)
                log.info("fonts installed: %d file(s)", len(manifest.get("fonts") or []))

            if changed.get("fontconfig"):
                log.info("apply operation: fontconfig")
                backup = fonts_mod.apply_fontconfig(self.home)
                state["completed"].append({"operation": "fontconfig", "data": backup})
                self._save_state(directory, state)

            if changed.get("chrome"):
                log.info("apply operation: chrome")
                backups = chrome_mod.apply_chrome(profile, self.config)
                state["completed"].append({"operation": "chrome", "data": backups})
                self._save_state(directory, state)
                log.info("chrome policy written: %s", [item.get("path") for item in backups])

            if changed.get("firefox"):
                log.info("apply operation: firefox")
                backups = firefox_mod.apply_firefox(profile, self.home)
                state["completed"].append({"operation": "firefox", "data": backups})
                self._save_state(directory, state)
                log.info("firefox user.js written: %s", [item.get("path") for item in backups])

            self._verify(profile, changed)
            state["status"] = "COMMITTED"
            state["finishedAt"] = iso_now()
            state["needsLogoffOrRestart"] = bool(changed.get("system") or changed.get("ipv6") or changed.get("fonts") or changed.get("fontconfig"))
            state["needsBrowserRestart"] = bool(changed.get("chrome") or changed.get("firefox"))
            self._save_state(directory, state)
            self._chown_state()
            log.info("apply committed: tx=%s", plan["transactionId"])
            return state
        except Exception as exc:
            log.exception("apply failed: %s", exc)
            state["errors"].append(str(exc))
            rollback_errors = self._rollback_completed(state.get("completed") or [])
            state["status"] = "ROLLED_BACK" if not rollback_errors else "ROLLBACK_FAILED"
            state["errors"].extend(rollback_errors)
            state["finishedAt"] = iso_now()
            self._save_state(directory, state)
            self._chown_state()
            log.warning("apply rolled back: status=%s rollbackErrors=%s", state["status"], rollback_errors)
            return state

    def _chown_state(self) -> None:
        chown_tree(self.root, user_uid())

    def _verify(self, profile: RegionProfile, changed: dict[str, bool]) -> None:
        failures: list[str] = []
        if changed.get("system") and not sysid.system_matches(profile, self.home):
            failures.append("时区或系统语言校验失败")
        if changed.get("clash") and align_mod.clash_needs_alignment(self.config):
            failures.append("Clash 配置对齐校验失败")
        if changed.get("ipv6") and not ipv6_mod.ipv6_matches():
            failures.append("IPv6 校验失败")
        if changed.get("proxyenv") and not proxyenv_mod.proxyenv_matches(self.home, self.config.proxy_port):
            failures.append("代理环境变量校验失败")
        if changed.get("fonts") and not fonts_mod.FontManager(self.home).matches():
            failures.append("字体文件校验失败")
        if changed.get("fontconfig") and not fonts_mod.fontconfig_matches(self.home):
            failures.append("fontconfig 配置校验失败")
        if changed.get("chrome") and not chrome_mod.chrome_matches(profile, self.config):
            failures.append("浏览器策略校验失败")
        if changed.get("firefox") and not firefox_mod.firefox_matches(profile, self.home):
            failures.append("Firefox user.js 校验失败")
        if failures:
            raise RuntimeError("；".join(failures))

    def _rollback_completed(self, completed: list[dict[str, Any]]) -> list[str]:
        errors: list[str] = []
        for entry in reversed(completed):
            operation = entry.get("operation")
            data = entry.get("data")
            try:
                if operation == "firefox":
                    firefox_mod.restore_firefox(data)
                elif operation == "chrome":
                    chrome_mod.restore_chrome(data)
                elif operation == "fontconfig":
                    fonts_mod.restore_fontconfig(data)
                elif operation == "fonts":
                    fonts_mod.FontManager(self.home).rollback(data)
                elif operation == "clash":
                    errors.extend(align_mod.restore_clash(data.get("files")))
                elif operation == "ipv6":
                    ipv6_mod.restore_ipv6(data)
                elif operation == "proxyenv":
                    proxyenv_mod.restore_proxyenv(data)
                elif operation == "system":
                    sysid.restore_system(data, self.home)
            except Exception as exc:
                errors.append(f"{operation}: {exc}")
        return errors

    # -------------------------------------------------------------- rollback

    def rollback(self, transaction_id: str | None = None) -> dict[str, Any]:
        if not is_root():
            raise RuntimeError("回滚需要 root 权限（请使用 sudo 运行）。")
        if transaction_id is None:
            transaction_id = self.latest_transaction()
        if not TRANSACTION_RE.fullmatch(transaction_id):
            raise ValueError("事务编号无效。")
        directory = self.transactions / transaction_id
        state = read_json(directory / "state.json", None)
        if not state:
            raise FileNotFoundError("找不到该事务的状态文件。")
        errors = self._rollback_completed(state.get("completed") or [])
        state["rollbackFinishedAt"] = iso_now()
        state["status"] = "ROLLED_BACK" if not errors else "ROLLBACK_FAILED"
        state.setdefault("errors", []).extend(errors)
        self._save_state(directory, state)
        self._chown_state()
        log.info("rollback finished: tx=%s status=%s errors=%s", transaction_id, state["status"], errors)
        return state

    def latest_transaction(self) -> str:
        value = read_json(self.root / "latest.json", {}) or {}
        transaction_id = str(value.get("transactionId") or "")
        if not TRANSACTION_RE.fullmatch(transaction_id):
            raise FileNotFoundError("没有可回滚的事务。")
        return transaction_id

    def list_transactions(self) -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = []
        if not self.transactions.exists():
            return rows
        for directory in sorted(self.transactions.iterdir(), key=lambda p: p.stat().st_mtime, reverse=True):
            if not TRANSACTION_RE.fullmatch(directory.name):
                continue
            state = read_json(directory / "state.json", {}) or {}
            plan = read_json(directory / "plan.json", {}) or {}
            rows.append({
                "transactionId": directory.name,
                "status": state.get("status") or plan.get("status") or "UNKNOWN",
                "createdAt": plan.get("createdAt") or "",
                "finishedAt": state.get("finishedAt") or "",
                "country": (plan.get("profile") or {}).get("country") or "",
            })
        return rows

    # ---------------------------------------------------------------- status

    def status(self) -> dict[str, Any]:
        return {
            "os": {"platform": platform.platform()},
            "timezone": sysid.read_timezone(),
            "locale": sysid.read_locale(),
            "ipv6Disabled": ipv6_mod.ipv6_matches(),
            "fontsInstalled": fonts_mod.FontManager(self.home).matches() if fonts_mod.discover_sources() else None,
            "fontSources": [str(source) for source, _family in fonts_mod.discover_sources()],
            "fontconfigHidden": fonts_mod.fontconfig_matches(self.home),
            "browsers": sorted(chrome_mod.browser_policy_dirs()),
            "firefoxProfiles": [str(path) for path in firefox_mod.firefox_profiles(self.home)],
            "stateRoot": str(self.root),
            "userHome": str(self.home),
            "config": {
                "group": self.config.group,
                "proxyPort": self.config.proxy_port,
                "licenseServer": self.config.license_server,
                "requireLicense": self.config.require_license,
                "extensionConfigured": self.config.extension_id_valid(),
            },
        }
