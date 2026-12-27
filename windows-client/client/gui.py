from __future__ import annotations

import ctypes
import json
import sys
import threading
import tkinter as tk
from pathlib import Path
from tkinter import font as tkfont, messagebox, scrolledtext, ttk
from typing import Any, Callable

from client import __version__, ui_assets
from client.clash import preflight
from client.config import ClientConfig
from client.elevation import run_elevated
from client.engine import Engine
from client.licensing import LicenseManager, LicenseRejectedError
from client.regions import US_TIMEZONES
from client.util import read_json

BG = "#f1f4f9"
CARD = "#ffffff"
BORDER = "#d5dde8"
FG = "#1f2937"
MUTED = "#64748b"
ACCENT = "#2563eb"
ACCENT_ACTIVE = "#1d4ed8"
HEADER_FG = "#0f172a"

BADGE_STYLES = {
    "neutral": ("#e5e7eb", "#374151"),
    "warn": ("#fef3c7", "#92400e"),
    "ok": ("#dcfce7", "#166534"),
    "bad": ("#fee2e2", "#991b1b"),
}

LICENSE_LABELS = {
    "unactivated": ("未激活", "warn"),
    "active": ("已激活", "ok"),
    "offline_grace": ("离线宽限", "warn"),
    "expired": ("已过期", "bad"),
    "rejected": ("授权被拒绝", "bad"),
    "revalidation_required": ("需联网复查", "bad"),
}


def enable_dpi_awareness() -> None:
    """Declare DPI awareness before Tk starts so Windows does not bitmap-stretch the UI."""
    if sys.platform != "win32":
        return
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except Exception:
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass


class ClientWindow(tk.Tk):
    def __init__(self) -> None:
        enable_dpi_awareness()
        super().__init__()
        self.config_data = ClientConfig.load()
        self.engine = Engine(self.config_data)
        self.last_preflight: dict[str, Any] | None = None
        self.title(f"Claude Environment Client {__version__}")
        self.configure(bg=BG)
        self._setup_fonts()
        self._setup_style()
        self._place_window()
        self.protocol("WM_DELETE_WINDOW", self.destroy)
        self._build()
        self.after(200, self.refresh_license)

    # ------------------------------------------------------------------ style

    def _setup_fonts(self) -> None:
        families = set(tkfont.families(self))
        fallback = tkfont.nametofont("TkDefaultFont").actual("family")
        ui = next((name for name in ("Microsoft YaHei UI", "Microsoft YaHei", "Segoe UI") if name in families), fallback)
        self.ui_scale = max(1.0, self.winfo_fpixels("1i") / 96.0)
        self.font_ui = (ui, 10)
        self.font_bold = (ui, 10, "bold")
        self.font_title = (ui, 15, "bold")
        self.font_small = (ui, 9)
        self.font_badge = (ui, 9, "bold")
        icon_size = min((18, 27, 36), key=lambda size: abs(size - 18 * self.ui_scale))
        self.img_check = tk.PhotoImage(data=getattr(ui_assets, f"CHECKED_{icon_size}"))
        self.img_uncheck = tk.PhotoImage(data=getattr(ui_assets, f"UNCHECKED_{icon_size}"))

    def _setup_style(self) -> None:
        style = ttk.Style(self)
        try:
            style.theme_use("clam")
        except tk.TclError:
            pass
        style.configure(".", background=BG, foreground=FG, font=self.font_ui)
        style.configure("TFrame", background=BG)
        style.configure("Card.TFrame", background=CARD)
        style.configure("Card.TLabelframe", background=CARD, bordercolor=BORDER, borderwidth=1, relief="solid", padding=(14, 8, 14, 12))
        style.configure("Card.TLabelframe.Label", background=CARD, foreground=HEADER_FG, font=self.font_bold)
        style.configure("TLabel", background=CARD, foreground=FG, font=self.font_ui)
        style.configure("Muted.TLabel", background=CARD, foreground=MUTED, font=self.font_small)
        style.configure("Header.TLabel", background=CARD, foreground=HEADER_FG, font=self.font_title)
        style.configure("TEntry", fieldbackground="#ffffff", bordercolor=BORDER, lightcolor=BORDER, darkcolor=BORDER, padding=(7, 5), font=self.font_ui)
        style.map("TEntry", bordercolor=[("focus", ACCENT)], lightcolor=[("focus", ACCENT)], darkcolor=[("focus", ACCENT)])
        style.configure("TCombobox", padding=(6, 4), arrowsize=14)
        style.map("TCombobox", fieldbackground=[("readonly", "#ffffff")], bordercolor=[("focus", ACCENT)])
        style.configure("TButton", padding=(12, 6), font=self.font_ui, background="#ffffff", foreground=FG, bordercolor="#b3c0d3", lightcolor="#ffffff", darkcolor="#dbe3ee")
        style.map("TButton", background=[("active", "#eef2f7"), ("pressed", "#e2e8f0")], bordercolor=[("focus", ACCENT)])
        style.configure("Accent.TButton", padding=(14, 7), font=self.font_bold, background=ACCENT, foreground="#ffffff", bordercolor=ACCENT, lightcolor=ACCENT, darkcolor=ACCENT, relief="flat")
        style.map("Accent.TButton", background=[("active", ACCENT_ACTIVE), ("pressed", "#1e40af")], foreground=[("disabled", "#cbd5e1")], bordercolor=[("focus", ACCENT_ACTIVE)])
        self.option_add("*TCombobox*Listbox.font", self.font_ui)

    def _place_window(self) -> None:
        scale = max(1.0, self.winfo_fpixels("1i") / 96.0)
        width, height = int(1000 * scale), int(800 * scale)
        screen_w, screen_h = self.winfo_screenwidth(), self.winfo_screenheight()
        x = max(0, (screen_w - width) // 2)
        y = max(0, (screen_h - height) // 3)
        self.geometry(f"{width}x{height}+{x}+{y}")
        self.minsize(int(900 * scale), int(690 * scale))

    # ------------------------------------------------------------------ layout

    def _build(self) -> None:
        outer = ttk.Frame(self, padding=(16, 14, 16, 10))
        outer.pack(fill=tk.BOTH, expand=True)
        outer.columnconfigure(0, weight=1)
        outer.rowconfigure(3, weight=1)

        # header ------------------------------------------------------------
        header = ttk.Frame(outer, style="Card.TFrame", padding=(18, 12))
        header.grid(row=0, column=0, sticky="ew", pady=(0, 12))
        header.columnconfigure(0, weight=1)
        ttk.Label(header, text="Claude Environment Client", style="Header.TLabel").grid(row=0, column=0, sticky="w")
        ttk.Label(header, text=f"v{__version__}  ·  Windows 防封环境一键配置与回滚", style="Muted.TLabel").grid(row=1, column=0, sticky="w", pady=(2, 0))
        self.badge = tk.Label(header, text="尚未检查", font=self.font_badge, padx=12, pady=4, bg="#e5e7eb", fg="#374151")
        self.badge.grid(row=0, column=1, rowspan=2, sticky="e")

        # body: two cards -----------------------------------------------------
        body = ttk.Frame(outer)
        body.grid(row=1, column=0, sticky="ew")
        body.columnconfigure(0, weight=1, uniform="card")
        body.columnconfigure(1, weight=1, uniform="card")

        license_box = ttk.LabelFrame(body, text=" 软件授权 ", style="Card.TLabelframe")
        license_box.grid(row=0, column=0, sticky="nsew", padx=(0, 6))
        license_box.columnconfigure(1, weight=1)
        ttk.Label(license_box, text="授权码").grid(row=0, column=0, sticky="w", padx=(0, 10), pady=4)
        self.code_var = tk.StringVar()
        self.code_entry = ttk.Entry(license_box, textvariable=self.code_var, show="•")
        self.code_entry.grid(row=0, column=1, sticky="ew", pady=4)
        self.code_toggle = ttk.Button(license_box, text="显示", width=6, command=self._toggle_code)
        self.code_toggle.grid(row=0, column=2, sticky="w", padx=(6, 0), pady=4)
        license_buttons = ttk.Frame(license_box, style="Card.TFrame")
        license_buttons.grid(row=1, column=0, columnspan=3, sticky="w", pady=(8, 0))
        ttk.Button(license_buttons, text="登录", style="Accent.TButton", command=self.activate).pack(side=tk.LEFT)
        self.license_var = tk.StringVar(value="输入授权码后点击登录")
        ttk.Label(license_box, textvariable=self.license_var, style="Muted.TLabel").grid(row=2, column=0, columnspan=3, sticky="w", pady=(8, 0))

        region_box = ttk.LabelFrame(body, text=" 环境与浏览器 ", style="Card.TLabelframe")
        region_box.grid(row=0, column=1, sticky="nsew", padx=(6, 0))
        region_box.columnconfigure(1, weight=1)
        region_box.columnconfigure(3, weight=1)
        ttk.Label(region_box, text="目标地区").grid(row=0, column=0, sticky="w", padx=(0, 10), pady=4)
        self.country_var = tk.StringVar(value="AUTO")
        ttk.Combobox(region_box, textvariable=self.country_var, values=["AUTO", "GB", "US"], state="readonly", width=8).grid(row=0, column=1, sticky="w", pady=4)
        ttk.Label(region_box, text="美国时区").grid(row=0, column=2, sticky="w", padx=(14, 10), pady=4)
        self.timezone_var = tk.StringVar()
        ttk.Combobox(region_box, textvariable=self.timezone_var, values=list(US_TIMEZONES), state="readonly", width=26).grid(row=0, column=3, sticky="ew", pady=4)
        ttk.Label(region_box, text="Extension ID").grid(row=1, column=0, sticky="w", padx=(0, 10), pady=4)
        self.extension_var = tk.StringVar(value=self.config_data.chrome_extension_id)
        ttk.Entry(region_box, textvariable=self.extension_var).grid(row=1, column=1, columnspan=3, sticky="ew", pady=4)
        ttk.Label(region_box, text="Chrome 扩展 ID（32 位 a–p）；未填写有效 ID 时不会启用 Chrome 项", style="Muted.TLabel").grid(row=2, column=0, columnspan=4, sticky="w", pady=(2, 0))

        self.system_var = tk.BooleanVar(value=True)
        self.location_var = tk.BooleanVar(value=True)
        self.fonts_var = tk.BooleanVar(value=True)
        self.chrome_var = tk.BooleanVar(value=self.config_data.extension_id_valid())
        self.ipv6_var = tk.BooleanVar(value=False)
        options_row1 = ttk.Frame(region_box, style="Card.TFrame")
        options_row1.grid(row=3, column=0, columnspan=4, sticky="w", pady=(10, 0))
        self._checkbox(options_row1, "时区与英文区域", self.system_var).pack(side=tk.LEFT, padx=(0, 16))
        self._checkbox(options_row1, "定位策略", self.location_var).pack(side=tk.LEFT, padx=(0, 16))
        self._checkbox(options_row1, "字体副本", self.fonts_var).pack(side=tk.LEFT)
        options_row2 = ttk.Frame(region_box, style="Card.TFrame")
        options_row2.grid(row=4, column=0, columnspan=4, sticky="w", pady=(6, 0))
        self._checkbox(options_row2, "Chrome 策略与扩展", self.chrome_var).pack(side=tk.LEFT, padx=(0, 16))
        self._checkbox(options_row2, "禁用 IPv6（可选）", self.ipv6_var).pack(side=tk.LEFT)

        # actions -------------------------------------------------------------
        actions = ttk.Frame(outer)
        actions.grid(row=2, column=0, sticky="ew", pady=(12, 10))
        ttk.Button(actions, text="1  只读预检", command=self.run_preflight).pack(side=tk.LEFT)
        ttk.Button(actions, text="2  生成变更预览", command=self.dry_run).pack(side=tk.LEFT, padx=(8, 0))
        ttk.Button(actions, text="3  创建还原点并应用", style="Accent.TButton", command=self.apply).pack(side=tk.LEFT, padx=(8, 0))
        ttk.Button(actions, text="撤销最近配置", command=self.rollback).pack(side=tk.LEFT, padx=(8, 0))
        ttk.Button(actions, text="清空输出", command=self.clear_output).pack(side=tk.RIGHT)

        # output --------------------------------------------------------------
        output_box = ttk.LabelFrame(outer, text=" 运行输出 ", style="Card.TLabelframe")
        output_box.grid(row=3, column=0, sticky="nsew")
        output_box.columnconfigure(0, weight=1)
        output_box.rowconfigure(0, weight=1)
        self.output = scrolledtext.ScrolledText(
            output_box, wrap=tk.WORD, font=self.font_ui, bg="#ffffff", fg=FG,
            relief="flat", borderwidth=0, padx=10, pady=6, undo=False, insertbackground=FG,
            selectbackground="#bfdbfe", selectforeground=FG,
        )
        self.output.grid(row=0, column=0, sticky="nsew")
        self.output.tag_configure("title", foreground=ACCENT, font=self.font_bold, spacing1=10, spacing3=4)
        self.output.tag_configure("body", foreground=FG)

        # status bar ----------------------------------------------------------
        self.status_var = tk.StringVar(value="就绪。预检和预览不会修改系统。")
        status = tk.Label(outer, textvariable=self.status_var, anchor="w", bg="#e6ecf5", fg="#475569", font=self.font_small, padx=12, pady=5)
        status.grid(row=4, column=0, sticky="ew", pady=(10, 0))

    # ------------------------------------------------------------------ logging

    def _checkbox(self, parent: tk.Misc, text: str, variable: tk.BooleanVar) -> tk.Checkbutton:
        return tk.Checkbutton(
            parent, text="  " + text, variable=variable, indicatoron=0,
            image=self.img_uncheck, selectimage=self.img_check, compound="left",
            bd=0, highlightthickness=0, relief="flat", offrelief="flat", overrelief="flat",
            bg=CARD, activebackground=CARD, fg=FG, activeforeground=FG,
            font=self.font_ui, padx=0, pady=0, anchor="w", cursor="hand2",
        )

    def log(self, title: str, value: Any) -> None:
        if isinstance(value, (dict, list)):
            text = json.dumps(value, ensure_ascii=False, indent=2)
        else:
            text = str(value)
        self.output.insert(tk.END, f"\n● {title}\n", "title")
        self.output.insert(tk.END, text + "\n", "body")
        self.output.see(tk.END)

    def clear_output(self) -> None:
        self.output.delete("1.0", tk.END)

    # ------------------------------------------------------------------ async

    def run_async(self, work: Callable[[], Any], done: Callable[[Any], None], busy: str = "正在处理...") -> None:
        self.status_var.set(busy)
        self.configure(cursor="watch")

        def worker() -> None:
            try:
                result = work()
            except Exception as exc:
                self.after(0, lambda error=exc: self._async_error(error))
            else:
                self.after(0, lambda value=result: self._async_done(value, done))

        threading.Thread(target=worker, daemon=True).start()

    def _async_error(self, error: Exception) -> None:
        self.configure(cursor="")
        self.status_var.set("操作失败")
        self.log("错误", str(error))
        messagebox.showerror("操作失败", str(error), parent=self)

    def _async_done(self, value: Any, done: Callable[[Any], None]) -> None:
        self.configure(cursor="")
        self.status_var.set("就绪")
        done(value)

    # ------------------------------------------------------------------ license

    def save_settings(self) -> None:
        extension = self.extension_var.get().strip()
        self.config_data.chrome_extension_id = extension
        self.config_data.save_user_overrides({"chromeExtensionId": extension})

    def activate(self) -> None:
        code = self.code_var.get().strip()
        if not code:
            messagebox.showwarning("请输入授权码", "请先填写授权码。", parent=self)
            return
        try:
            self.save_settings()
        except Exception as exc:
            messagebox.showerror("配置错误", str(exc), parent=self)
            return
        manager = LicenseManager(self.config_data)

        def work() -> dict[str, Any]:
            try:
                return manager.activate(code)
            except LicenseRejectedError as exc:
                return {"state": "rejected", "error": str(exc)}
            except Exception as exc:
                return {"state": "unactivated", "error": str(exc)}

        self.run_async(work, lambda result: self._license_result(result, from_login=True), "正在验证授权码...")

    def refresh_license(self) -> None:
        manager = LicenseManager(self.config_data)
        self.run_async(lambda: manager.status(allow_network=True), self._license_result, "正在检查授权...")

    def _toggle_code(self) -> None:
        if self.code_entry.cget("show"):
            self.code_entry.configure(show="")
            self.code_toggle.configure(text="隐藏")
        else:
            self.code_entry.configure(show="•")
            self.code_toggle.configure(text="显示")

    def _clear_code(self) -> None:
        code = self.code_var.get().strip()
        self.code_var.set("")
        if code:
            try:
                clip = self.clipboard_get()
            except tk.TclError:
                clip = ""
            if clip and code in clip:
                self.clipboard_clear()
                self.clipboard_append("")
                self.update_idletasks()
        self.code_entry.configure(show="•")
        self.code_toggle.configure(text="显示")

    def _license_result(self, result: dict[str, Any], from_login: bool = False) -> None:
        state = str(result.get("state") or "unknown")
        label, tone = LICENSE_LABELS.get(state, (state, "neutral"))
        background, foreground = BADGE_STYLES[tone]
        self.badge.configure(text=label, bg=background, fg=foreground)
        if from_login:
            self._clear_code()
        detail = f"授权状态：{label}"
        if state == "offline_grace" and result.get("graceUntil"):
            detail += f"（离线宽限至 {result['graceUntil']}）"
        elif result.get("error"):
            detail += f"（{result['error']}）"
        self.license_var.set(detail)
        self.log("许可证", result)
        if from_login and state != "active" and result.get("error"):
            messagebox.showerror("授权失败", str(result["error"]), parent=self)

    # ------------------------------------------------------------------ actions

    def run_preflight(self) -> None:
        try:
            self.save_settings()
        except Exception as exc:
            messagebox.showerror("配置错误", str(exc), parent=self)
            return
        self.run_async(lambda: preflight(self.config_data), self._preflight_done, "正在执行只读预检...")

    def _preflight_done(self, result: dict[str, Any]) -> None:
        self.last_preflight = result
        self.log("只读预检", result)

    def _selected_options(self) -> dict[str, bool]:
        return {
            "system": self.system_var.get(),
            "location": self.location_var.get(),
            "fonts": self.fonts_var.get(),
            "chrome": self.chrome_var.get(),
            "ipv6": self.ipv6_var.get(),
        }

    def _plan(self) -> dict[str, Any]:
        if not self.last_preflight:
            raise RuntimeError("请先执行只读预检。")
        return self.engine.create_plan(
            self.last_preflight,
            self.country_var.get(),
            self.timezone_var.get(),
            self._selected_options(),
            save=True,
        )

    def dry_run(self) -> None:
        try:
            self.save_settings()
            self.last_preflight = None
        except Exception as exc:
            messagebox.showerror("配置错误", str(exc), parent=self)
            return

        def work() -> dict[str, Any]:
            current = preflight(self.config_data)
            plan = self.engine.create_plan(current, self.country_var.get(), self.timezone_var.get(), self._selected_options(), save=False)
            return {"preflight": current, "plan": plan}

        self.run_async(work, lambda result: self.log("变更预览", result), "正在生成变更预览...")

    def apply(self) -> None:
        try:
            self.save_settings()
        except Exception as exc:
            messagebox.showerror("配置错误", str(exc), parent=self)
            return
        self.run_async(lambda: preflight(self.config_data), self._apply_preflight_done, "正在重新验证应用前环境...")

    def _apply_preflight_done(self, result: dict[str, Any]) -> None:
        self.last_preflight = result
        try:
            plan = self._plan()
        except Exception as exc:
            self._async_error(exc)
            return
        self.log("应用计划", plan)
        if plan.get("status") == "NO_CHANGES":
            messagebox.showinfo("无需修改", "所有选中项目已经符合目标，未创建还原点。", parent=self)
            return
        changes = "\n".join("• " + item["title"] for item in plan["items"] if item["changed"])
        confirmed = messagebox.askyesno(
            "确认修改系统",
            "软件将先创建系统还原点和应用快照，然后执行：\n\n" + changes + "\n\n失败时会按事务快照自动回滚。是否继续？",
            parent=self,
        )
        if not confirmed:
            return
        if not getattr(self.config_data, "require_license", False):
            # License is optional (default off): apply directly without activation.
            self._apply_authorized({"state": "not_required"}, plan)
            return
        manager = LicenseManager(self.config_data)
        self.run_async(lambda: manager.status(allow_network=True), lambda status: self._apply_authorized(status, plan), "正在确认授权...")

    def _apply_authorized(self, status: dict[str, Any], plan: dict[str, Any]) -> None:
        if status.get("state") not in ("active", "offline_grace", "not_required"):
            messagebox.showerror("授权不可用", "当前许可证不能执行新的配置。", parent=self)
            return

        def work() -> dict[str, Any]:
            exit_code = run_elevated(["--worker-plan", plan["planPath"]])
            state = read_json(Path(plan["planPath"]).parent / "state.json", {"exitCode": exit_code})
            state["workerExitCode"] = exit_code
            return state

        self.run_async(work, self._apply_done, "等待 UAC 并应用配置...")

    def _apply_done(self, state: dict[str, Any]) -> None:
        self.log("应用结果", state)
        if state.get("status") == "COMMITTED":
            messagebox.showinfo("配置完成", "配置已提交。部分系统设置可能需要注销或重启；Chrome 需要重新启动。", parent=self)
        else:
            messagebox.showwarning("配置未完成", "配置未提交，请查看输出中的回滚状态和错误。", parent=self)

    def rollback(self) -> None:
        try:
            transaction_id = self.engine.latest_transaction()
        except Exception as exc:
            messagebox.showerror("无法回滚", str(exc), parent=self)
            return
        if not messagebox.askyesno("确认撤销", "将按最近事务的快照恢复系统、字体和 Chrome 策略。此操作不需要许可证。是否继续？", parent=self):
            return

        def work() -> dict[str, Any]:
            exit_code = run_elevated(["--worker-rollback", transaction_id])
            state = read_json(self.engine.transactions / transaction_id / "state.json", {"exitCode": exit_code})
            state["workerExitCode"] = exit_code
            return state

        self.run_async(work, lambda state: self.log("回滚结果", state), "等待 UAC 并恢复配置...")
