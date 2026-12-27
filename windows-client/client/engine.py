from __future__ import annotations

import json
import os
import re
import uuid
from pathlib import Path
from typing import Any

from client.chrome import apply_chrome, chrome_matches, chrome_policy_specs, restore_chrome
from client.clash import ClashClient, ClashError
from client.clash_dns import apply_dns_align, dns_status, restore_dns
from client.config import ClientConfig, local_root
from client.fonts import FontManager
from client.models import PlanItem
from client.regions import RegionProfile, get_region
from client.registry import capture_value, capture_values, restore_values, set_value
from client.system_settings import (
    apply_adapter_bindings,
    apply_system_state,
    capture_adapter_bindings,
    create_restore_point,
    get_system_state,
    ipv6_spec,
    location_specs,
    restore_adapter_bindings,
    restore_system_state,
    system_state_matches,
)
from client.util import atomic_write_json, current_user_sid, is_admin, iso_now, read_json

TRANSACTION_RE = re.compile(r"^[0-9a-f]{32}$")


def restore_point_for_apply(transaction_id: str) -> dict[str, Any]:
    """Decide whether apply_plan should create a restore point.

    setup.ps1 / --apply create it as step 1 and set CLAUDE_ENV_RESTORE_POINT_DONE=1
    so apply_plan reuses it; CLAUDE_ENV_SKIP_RESTORE_POINT=1 explicitly skips.
    """
    if os.environ.get("CLAUDE_ENV_RESTORE_POINT_DONE") == "1":
        return {"created": True, "reused": True}
    if os.environ.get("CLAUDE_ENV_SKIP_RESTORE_POINT") == "1":
        return {"created": False, "skipped": True}
    return create_restore_point(transaction_id)


def _registry_matches(specs: list[dict[str, Any]]) -> bool:
    for spec in specs:
        current = capture_value(spec["root"], spec["path"], spec["name"])
        if not current.get("exists") or current.get("data") != spec["data"] or current.get("type") != spec["type"]:
            return False
    return True


def _ipv6_matches() -> bool:
    current = capture_value("HKLM", ipv6_spec()["path"], "DisabledComponents")
    if not current.get("exists") or current.get("data") != 255:
        return False
    bindings = capture_adapter_bindings()
    return not any(
        item.get("enabled")
        and not str(item.get("name", "")).startswith(("Meta", "Loopback"))
        and not re.search(r"Wintun|Clash", str(item.get("description", "")), re.I)
        for item in bindings
    )


class Engine:
    def __init__(self, config: ClientConfig | None = None):
        self.config = config or ClientConfig.load()
        self.root = local_root()
        self.transactions = self.root / "transactions"
        self.transactions.mkdir(parents=True, exist_ok=True)

    def create_plan(
        self,
        preflight: dict[str, Any],
        country: str = "AUTO",
        us_timezone: str = "",
        options: dict[str, bool] | None = None,
        save: bool = True,
    ) -> dict[str, Any]:
        if not preflight.get("ok") or not preflight.get("clash"):
            raise RuntimeError(preflight.get("error") or "只读预检未通过。")
        observed = preflight["clash"]
        selected_country = observed["country"] if country in ("", "AUTO") else country.upper()
        if selected_country != observed["country"]:
            raise RuntimeError(f"选择地区 {selected_country} 与实际出口 {observed['country']} 不一致。")
        profile = get_region(selected_country, us_timezone)
        opts = {"system": True, "location": True, "ipv6": False, "fonts": True, "chrome": True, "dns": True}
        opts.update(options or {})
        warnings: list[str] = []
        if opts["chrome"] and not self.config.extension_id_valid():
            # No hard failure: the Chrome policies are still applied, only the
            # extension forcelist is skipped until an Extension ID is set.
            warnings.append("Chrome 扩展 ID 未配置：仅写入 Chrome 策略，不安装扩展。")
        if opts["fonts"] and os_not_windows():
            raise RuntimeError("字体模块仅支持 Windows。")

        items: list[PlanItem] = []
        state = get_system_state()
        if opts["system"]:
            items.append(PlanItem("system", f"系统区域 → {profile.locale}；时区 → {profile.windows_timezone}", not system_state_matches(state, profile)))
        if opts["location"]:
            specs = location_specs(profile)
            items.append(PlanItem("location", f"关闭真实定位并设置 {profile.country} 默认坐标", not _registry_matches(specs)))
        if opts["ipv6"]:
            items.append(PlanItem("ipv6", "系统层禁用 IPv6（TUN 除外）", not _ipv6_matches()))
        if opts["fonts"]:
            manager = FontManager()
            items.append(PlanItem("fonts", "生成并注册当前用户英文家族名字体副本", not manager.matches()))
        if opts["chrome"]:
            items.append(PlanItem("chrome", "写入 Chrome 持久策略并安装指定扩展", not chrome_matches(profile, self.config)))
        if opts["dns"]:
            dns_info = dns_status(self.config)
            if dns_info.get("error"):
                raise RuntimeError(
                    "无法检查 Clash DNS 配置：" + str(dns_info["error"])
                    + "；如确定不需要 DNS 防泄漏对齐，可加 --no-dns。"
                )
            for text in dns_info.get("warnings") or []:
                if text not in warnings:
                    warnings.append(text)
            items.append(PlanItem(
                "dns",
                f"DNS 防泄漏：Clash fake-ip + {self.config.group} 分组 DoH + 国内 geosite:cn→system + TUN 劫持 53",
                not dns_info.get("aligned"),
            ))
        if not items:
            raise RuntimeError("没有选中任何配置项目。")

        transaction_id = uuid.uuid4().hex
        plan = {
            "version": 1,
            "transactionId": transaction_id,
            "createdAt": iso_now(),
            "targetSid": current_user_sid(),
            "profile": profile.to_dict(),
            "options": opts,
            "expected": {
                "country": observed["country"],
                "group": observed["group"],
                "currentNode": observed["currentNode"],
            },
            "items": [item.to_dict() for item in items],
            "warnings": warnings,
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

    def _state_path(self, directory: Path) -> Path:
        return directory / "state.json"

    def _save_state(self, directory: Path, state: dict[str, Any]) -> None:
        atomic_write_json(self._state_path(directory), state)

    def _profile(self, plan: dict[str, Any]) -> RegionProfile:
        return RegionProfile(**plan["profile"])

    def apply_plan(self, plan_path: Path) -> dict[str, Any]:
        if not is_admin():
            raise RuntimeError("应用配置需要管理员权限。")
        plan = read_json(plan_path, None)
        if not plan or not TRANSACTION_RE.fullmatch(str(plan.get("transactionId", ""))):
            raise ValueError("配置计划无效。")
        target_sid = str(plan.get("targetSid") or "unknown")
        current_sid = current_user_sid()
        if target_sid != "unknown" and current_sid != "unknown" and target_sid != current_sid:
            raise RuntimeError("提权后的 Windows 用户与计划创建用户不同，已停止。请使用当前账户完成 UAC 授权。")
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
        profile = self._profile(plan)

        try:
            license_status: dict[str, Any] = {"state": "not_required"}
            if self.config.require_license:
                from client.licensing import LicenseManager
                license_status = LicenseManager(self.config).status(allow_network=True)
                if license_status.get("state") not in ("active", "offline_grace"):
                    raise RuntimeError("许可证当前不可用于新的配置。")

            clash = ClashClient.discover(self.config).probe()
            if clash["country"] != profile.country or clash["group"] != plan["expected"]["group"]:
                raise RuntimeError("应用前出口或分组发生变化，未做任何修改。")
            if not clash["chainVerified"]:
                raise RuntimeError("未能在 Clash 连接快照中确认检测链路经过 Claude 分组，未做任何修改。")

            changed = {item["operation"]: item["changed"] for item in plan["items"]}
            if not any(changed.values()):
                state["status"] = "NO_CHANGES"
                self._save_state(directory, state)
                return state

            state["restorePoint"] = restore_point_for_apply(plan["transactionId"])
            self._save_state(directory, state)

            if changed.get("system"):
                before = get_system_state()
                atomic_write_json(directory / "system-before.json", before)
                state["completed"].append({"operation": "system", "data": before})
                self._save_state(directory, state)
                apply_system_state(profile)

            if changed.get("location"):
                specs = location_specs(profile)
                backups = capture_values(specs)
                state["completed"].append({"operation": "location", "data": backups})
                self._save_state(directory, state)
                for item in specs:
                    set_value(item["root"], item["path"], item["name"], item["data"], int(item["type"]))

            if changed.get("ipv6"):
                spec = ipv6_spec()
                backup = capture_value(spec["root"], spec["path"], spec["name"])
                bindings = capture_adapter_bindings()
                data = {"registry": [backup], "bindings": bindings}
                state["completed"].append({"operation": "ipv6", "data": data})
                self._save_state(directory, state)
                set_value(spec["root"], spec["path"], spec["name"], spec["data"], int(spec["type"]))
                apply_adapter_bindings()

            if changed.get("fonts"):
                manifest = FontManager().install_all()
                atomic_write_json(directory / "fonts.json", manifest)
                state["completed"].append({"operation": "fonts", "data": manifest})
                self._save_state(directory, state)

            if changed.get("chrome"):
                backups = apply_chrome(profile, self.config)
                atomic_write_json(directory / "chrome-policy.json", backups)
                state["completed"].append({"operation": "chrome", "data": backups})
                self._save_state(directory, state)

            if changed.get("dns"):
                dns_result = apply_dns_align(self.config, reload_clash=True)
                atomic_write_json(directory / "dns.json", dns_result)
                state["completed"].append({"operation": "dns", "data": dns_result})
                self._save_state(directory, state)
                if dns_result.get("reloadError"):
                    raise RuntimeError("Clash DNS 配置已写入但重载失败：" + str(dns_result["reloadError"]))

            self._verify(profile, changed)
            state["status"] = "COMMITTED"
            state["finishedAt"] = iso_now()
            state["needsLogoffOrRestart"] = bool(changed.get("system") or changed.get("ipv6"))
            state["needsChromeRestart"] = bool(changed.get("chrome") or changed.get("fonts"))
            state["licenseState"] = license_status.get("state")
            atomic_write_json(directory / "after.json", {"system": get_system_state(), "clash": clash})
            self._save_state(directory, state)
            return state
        except Exception as exc:
            state["errors"].append(str(exc))
            rollback_errors = self._rollback_completed(state.get("completed") or [])
            state["status"] = "ROLLED_BACK" if not rollback_errors else "ROLLBACK_FAILED"
            state["errors"].extend(rollback_errors)
            state["finishedAt"] = iso_now()
            self._save_state(directory, state)
            return state

    def _verify(self, profile: RegionProfile, changed: dict[str, bool]) -> None:
        failures = []
        if changed.get("system") and not system_state_matches(get_system_state(), profile):
            failures.append("系统区域或时区校验失败")
        if changed.get("location") and not _registry_matches(location_specs(profile)):
            failures.append("定位策略校验失败")
        if changed.get("ipv6") and not _ipv6_matches():
            failures.append("IPv6 校验失败")
        if changed.get("fonts") and not FontManager().matches():
            failures.append("字体文件校验失败")
        if changed.get("chrome") and not chrome_matches(profile, self.config):
            failures.append("Chrome 策略或扩展安装策略校验失败")
        if changed.get("dns"):
            dns_info = dns_status(self.config)
            if not dns_info.get("aligned"):
                detail = "；".join(str(item) for item in (dns_info.get("issues") or []))
                failures.append("DNS 防泄漏配置校验失败" + (f"（{detail}）" if detail else ""))
        if failures:
            raise RuntimeError("；".join(failures))

    def _rollback_completed(self, completed: list[dict[str, Any]]) -> list[str]:
        errors = []
        for entry in reversed(completed):
            operation = entry.get("operation")
            data = entry.get("data")
            try:
                if operation == "chrome":
                    restore_chrome(data)
                elif operation == "fonts":
                    FontManager().rollback(data)
                elif operation == "ipv6":
                    restore_adapter_bindings(data.get("bindings") or [])
                    restore_values(data.get("registry") or [])
                elif operation == "location":
                    restore_values(data)
                elif operation == "system":
                    restore_system_state(data)
                elif operation == "dns":
                    errors.extend(restore_dns(data, self.config))
            except Exception as exc:
                errors.append(f"{operation}: {exc}")
        return errors

    def rollback(self, transaction_id: str) -> dict[str, Any]:
        if not is_admin():
            raise RuntimeError("回滚需要管理员权限。")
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
        return state

    def latest_transaction(self) -> str:
        value = read_json(self.root / "latest.json", {})
        transaction_id = str(value.get("transactionId") or "")
        if not TRANSACTION_RE.fullmatch(transaction_id):
            raise FileNotFoundError("没有可回滚的事务。")
        return transaction_id


def os_not_windows() -> bool:
    import os
    return os.name != "nt"
