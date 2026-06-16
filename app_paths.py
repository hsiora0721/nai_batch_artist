"""统一管理可写资源的位置：开发态 = 源码目录；打包后 = exe 同目录。

PyInstaller 打包后：
- onefile：sys.executable 是 exe 路径；__file__ 在临时解压目录里。
- onedir：sys.executable 是 dist/<name>/<name>.exe；同上。
两种情况下 sys.executable 的父目录都是"用户能看到的应用目录"。
"""
from __future__ import annotations

import sys
from pathlib import Path


def app_dir() -> Path:
    """返回应用可写根目录。打包态用 exe 同目录，开发态用脚本目录。"""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent


def config_path() -> Path:
    return app_dir() / "config.json"


def cache_dir_default() -> Path:
    return app_dir() / "_cache"


def error_log_path() -> Path:
    return app_dir() / "error.log"


def config_backup_dir() -> Path:
    """配置自动备份目录：放在 app_dir 的上一级，跟着软件文件夹一起复制走。"""
    return app_dir().parent / "config_backups"
