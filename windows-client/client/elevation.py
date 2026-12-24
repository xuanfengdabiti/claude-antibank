from __future__ import annotations

import ctypes
import subprocess
import sys
from pathlib import Path
from typing import Optional


SEE_MASK_NOCLOSEPROCESS = 0x00000040
SW_HIDE = 0
INFINITE = 0xFFFFFFFF


class SHELLEXECUTEINFO(ctypes.Structure):
    _fields_ = [
        ("cbSize", ctypes.c_ulong),
        ("fMask", ctypes.c_ulong),
        ("hwnd", ctypes.c_void_p),
        ("lpVerb", ctypes.c_wchar_p),
        ("lpFile", ctypes.c_wchar_p),
        ("lpParameters", ctypes.c_wchar_p),
        ("lpDirectory", ctypes.c_wchar_p),
        ("nShow", ctypes.c_int),
        ("hInstApp", ctypes.c_void_p),
        ("lpIDList", ctypes.c_void_p),
        ("lpClass", ctypes.c_wchar_p),
        ("hkeyClass", ctypes.c_void_p),
        ("dwHotKey", ctypes.c_ulong),
        ("hIcon", ctypes.c_void_p),
        ("hProcess", ctypes.c_void_p),
    ]


def run_elevated(arguments: list[str]) -> int:
    if not sys.platform.startswith("win"):
        raise RuntimeError("提权执行仅支持 Windows。")
    if getattr(sys, "frozen", False):
        executable = sys.executable
        command_args = arguments
    else:
        executable = sys.executable
        main_script = str(Path(__file__).resolve().parent.parent / "main.py")
        command_args = [main_script] + arguments
    info = SHELLEXECUTEINFO()
    info.cbSize = ctypes.sizeof(SHELLEXECUTEINFO)
    info.fMask = SEE_MASK_NOCLOSEPROCESS
    info.hwnd = None
    info.lpVerb = "runas"
    info.lpFile = executable
    info.lpParameters = subprocess.list2cmdline(command_args)
    info.lpDirectory = str(Path(executable).parent)
    info.nShow = SW_HIDE
    if not ctypes.windll.shell32.ShellExecuteExW(ctypes.byref(info)):
        error = ctypes.GetLastError()
        if error == 1223:
            raise RuntimeError("用户取消了 UAC 授权，未执行修改。")
        raise OSError(error, "无法启动管理员配置进程")
    if not info.hProcess:
        raise RuntimeError("管理员进程已启动，但无法取得进程句柄。")
    try:
        ctypes.windll.kernel32.WaitForSingleObject(info.hProcess, INFINITE)
        exit_code = ctypes.c_ulong()
        if not ctypes.windll.kernel32.GetExitCodeProcess(info.hProcess, ctypes.byref(exit_code)):
            raise OSError(ctypes.GetLastError(), "无法读取管理员进程退出码")
        return int(exit_code.value)
    finally:
        ctypes.windll.kernel32.CloseHandle(info.hProcess)
