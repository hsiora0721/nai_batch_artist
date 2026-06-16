"""工具函数：分隔符拆分、目录名清洗、文件名生成。"""
from __future__ import annotations

import re
from datetime import datetime


SEPARATOR = "|||"

# Windows 文件名/目录名非法字符
_INVALID_CHARS = r'\\/:*?"<>|'

# 匹配 NAI 权重语法 ::xxx::
_DOUBLE_COLON_RE = re.compile(r"::")
# 匹配数字开头的权重前缀，例如 1.2:: / 0.8::
_NUM_WEIGHT_RE = re.compile(r"\d+(?:\.\d+)?::")


def split_by_separator(text: str, sep: str = SEPARATOR) -> list[str]:
    """按分隔符拆分文本，返回去除空白后非空项的列表。"""
    if not text:
        return []
    return [seg.strip() for seg in text.split(sep) if seg.strip()]


def sanitize_for_dirname(text: str, max_len: int = 60) -> str:
    """把画师串/动作串清洗成合法的 Windows 目录名。

    规则：
    - 去掉权重相关符号 { } [ ] :: 数字::
    - 替换 Windows 非法字符（其中冒号替换为下划线，其他替换为空格）
    - 去除首尾空白和点（Windows 不允许）
    - 长度超过 max_len 时截断尾部并加 "..."
    """
    s = text.strip()

    # 去除权重符号
    s = s.replace("{", "").replace("}", "")
    s = s.replace("[", "").replace("]", "")
    s = _NUM_WEIGHT_RE.sub("", s)
    s = _DOUBLE_COLON_RE.sub("", s)

    # 处理 Windows 非法字符（冒号特殊处理：替换成下划线保留可读性）
    s = s.replace(":", "_")
    for ch in _INVALID_CHARS:
        if ch == ":":
            continue
        s = s.replace(ch, " ")

    # 折叠多余空白
    s = re.sub(r"\s+", " ", s).strip()

    # 去掉 Windows 不允许的首尾点
    s = s.strip(".")

    if not s:
        s = "unnamed"

    if len(s) > max_len:
        s = s[: max_len - 3].rstrip().strip(".") + "___"

    return s


def timestamp_filename(ext: str = "png") -> str:
    """以当前时间生成文件名：YYYYMMDD_HHMMSS_microseconds.ext"""
    now = datetime.now()
    return now.strftime("%Y%m%d_%H%M%S_") + f"{now.microsecond:06d}.{ext}"


def join_segments(segments: list[str]) -> str:
    """按 NAI 标准用英文逗号 + 空格拼接段落。

    每段首尾空白会被裁掉；段内本身的逗号原样保留。
    """
    parts = [seg.strip() for seg in segments if seg and seg.strip()]
    return ", ".join(parts)
