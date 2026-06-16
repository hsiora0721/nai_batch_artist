"""配置持久化：API key、上次填写的提示词分段、参数等。"""
from __future__ import annotations

import json
import os
import shutil
from datetime import datetime
from pathlib import Path

from app_paths import config_path, config_backup_dir

CONFIG_PATH = config_path()

# 自动备份保留份数上限，超出删最旧
_BACKUP_KEEP = 10


DEFAULT_CONFIG = {
    "api_key": "",
    "output_dir": "",
    "cache_dir": "",  # 单张/多张的缓存目录，空则用 <程序目录>/_cache
    "proxy_url": "",  # 代理 URL，空=直连。例: http://127.0.0.1:7890
    "model": "nai-diffusion-4-5-full",
    "resolution_preset": "Normal · Portrait 832×1216",
    "width": 832,
    "height": 1216,
    "steps": 28,
    "scale": 5.0,
    "sampler": "k_euler_ancestral",
    "noise_schedule": "karras",
    "fixed_seed_enabled": False,
    "fixed_seed": 0,
    "cfg_rescale": 0.0,
    "uc_preset": 0,
    "quality_toggle": True,
    "auto_smea": False,
    "variety_plus": False,
    "decrisper": False,
    "overrides_json": "",
    "request_interval": 1.5,
    "retry_per_round": 3,
    "cooldown_seconds": 300,
    "negative_prompt": (
        "nsfw, lowres, artistic error, film grain, scan artifacts, "
        "worst quality, bad quality, jpeg artifacts, very displeasing, "
        "chromatic aberration, dithering, halftone, screentone, "
        "multiple views, logo, too many watermarks, negative space, blank page"
    ),
    # 提示词分段：列表，每项 {"name": str, "content": str}
    "prompt_segments": [
        {"name": "画师", "content": ""},
        {"name": "角色", "content": ""},
        {"name": "动作", "content": ""},
        {"name": "场景", "content": ""},
        {"name": "质量", "content": "very aesthetic, masterpiece, no text"},
        {"name": "其他", "content": ""},
    ],
    # 当前选中作为批量段的段名
    "batch_segment_name": "画师",
    # 批量替换的变量内容（独立于左边 tag 组的内容，由批量设置弹窗维护）
    "batch_content": "",
    # 批量模式下每个变量重复生成几次（>1 必须随机种子）
    "batch_repeat": 1,
    # 批量模式：续跑开关（按变量目录里已有 png 数量跳过）
    "batch_resume": True,
    # 当前生成模式：single / multi / batch
    "gen_mode": "single",
    # 多张模式的张数
    "multi_count": 4,
    # 多张模式：是否一次请求出 N 张（True 按张扣点，False 逐张循环）
    "multi_parallel": False,
    # 多张模式：是否直接落输出目录（跳过缓存，避免长跑被 20 张上限挤掉）
    "multi_to_output": False,
}


def load_config() -> dict:
    if CONFIG_PATH.exists():
        try:
            with open(CONFIG_PATH, "r", encoding="utf-8") as f:
                data = json.load(f)
            merged = dict(DEFAULT_CONFIG)
            merged.update(data)
            return merged
        except Exception:
            pass
    return dict(DEFAULT_CONFIG)


def save_config(cfg: dict) -> None:
    try:
        with open(CONFIG_PATH, "w", encoding="utf-8") as f:
            json.dump(cfg, f, ensure_ascii=False, indent=2)
    except Exception:
        return
    _backup_config()


def _backup_config() -> None:
    """把刚写好的 config.json 单向备份到上一级 config_backups 目录。
    带时间戳，最多保留 _BACKUP_KEEP 份，超出删最旧。备份失败不影响主流程。"""
    try:
        if not CONFIG_PATH.exists():
            return
        backup_dir = config_backup_dir()
        backup_dir.mkdir(parents=True, exist_ok=True)
        # 微秒级时间戳，文件名唯一且字符串排序=时间顺序，无需序号回收
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
        dst = backup_dir / f"config_{stamp}.json"
        shutil.copy2(CONFIG_PATH, dst)
        # 清理超额旧备份
        backups = sorted(backup_dir.glob("config_*.json"))
        for old in backups[:-_BACKUP_KEEP]:
            try:
                old.unlink()
            except Exception:
                pass
    except Exception:
        pass
