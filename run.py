"""程序入口（自动检测并安装依赖，避免不同 Python 解释器关联导致的缺包问题）。"""
from __future__ import annotations

import importlib
import subprocess
import sys
import traceback
from pathlib import Path


REQUIRED = [
    ("customtkinter", "customtkinter>=5.2.2"),
    ("requests", "requests>=2.31.0"),
    ("PIL", "pillow>=10.0.0"),
]


def _ensure_deps():
    # 打包态（PyInstaller frozen）不走 pip，依赖已经在 exe 里
    if getattr(sys, "frozen", False):
        return
    missing = []
    for mod, spec in REQUIRED:
        try:
            importlib.import_module(mod)
        except ImportError:
            missing.append(spec)
    if not missing:
        return

    print(f"检测到缺少依赖：{missing}，正在使用当前 Python 自动安装...")
    print(f"Python: {sys.executable}")
    try:
        subprocess.check_call(
            [sys.executable, "-m", "pip", "install", *missing],
        )
    except subprocess.CalledProcessError as e:
        raise RuntimeError(
            f"自动安装依赖失败：{e}\n"
            f"请手动在命令行执行：\n"
            f'  "{sys.executable}" -m pip install {" ".join(missing)}'
        ) from e


def _run():
    _ensure_deps()
    from gui import main
    main()


def main():
    try:
        _run()
    except Exception:
        from app_paths import error_log_path
        log = error_log_path()
        with open(log, "w", encoding="utf-8") as f:
            traceback.print_exc(file=f)
            f.write(f"\nPython: {sys.executable}\n")
        try:
            import tkinter as tk
            from tkinter import messagebox
            root = tk.Tk()
            root.withdraw()
            messagebox.showerror(
                "启动失败",
                f"运行出错，详细信息已写入：\n{log}\n\n"
                f"{traceback.format_exc()[-500:]}"
            )
            root.destroy()
        except Exception:
            traceback.print_exc()
        sys.exit(1)


if __name__ == "__main__":
    main()
