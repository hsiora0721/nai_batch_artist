"""NovelAI v4.5 image generation API client."""
from __future__ import annotations

import io
import time
import zipfile
import random
from dataclasses import dataclass
from typing import Callable, Optional

import requests


API_URL = "https://image.novelai.net/ai/generate-image"


@dataclass
class GenerateParams:
    prompt: str
    negative_prompt: str = ""
    model: str = "nai-diffusion-4-5-full"
    width: int = 832
    height: int = 1216
    steps: int = 28
    scale: float = 5.0
    sampler: str = "k_euler_ancestral"
    noise_schedule: str = "karras"
    seed: int = 0
    cfg_rescale: float = 0.0
    quality_toggle: bool = True
    auto_smea: bool = False
    overrides: Optional[dict] = None  # 任意 parameters 覆盖（合并到 payload.parameters）


def _build_payload(p: GenerateParams, n_samples: int = 1,
                   overrides: Optional[dict] = None) -> dict:
    seed = p.seed if p.seed and p.seed > 0 else random.randint(1, 2**32 - 1)
    parameters = {
            "params_version": 3,
            "width": p.width,
            "height": p.height,
            "scale": p.scale,
            "sampler": p.sampler,
            "steps": p.steps,
            "seed": seed,
            "n_samples": max(1, n_samples),
            "ucPreset": 0,
            "qualityToggle": p.quality_toggle,
            "autoSmea": p.auto_smea,
            "dynamic_thresholding": False,
            "controlnet_strength": 1,
            "legacy": False,
            "add_original_image": True,
            "cfg_rescale": p.cfg_rescale,
            "noise_schedule": p.noise_schedule,
            "legacy_v3_extend": False,
            "skip_cfg_above_sigma": None,
            "use_coords": False,
            "legacy_uc": False,
            "normalize_reference_strength_multiple": True,
            "inpaintImg2ImgStrength": 1,
            "characterPrompts": [],
            "v4_prompt": {
                "caption": {
                    "base_caption": p.prompt,
                    "char_captions": [],
                },
                "use_coords": False,
                "use_order": True,
            },
            "v4_negative_prompt": {
                "caption": {
                    "base_caption": p.negative_prompt,
                    "char_captions": [],
                },
                "legacy_uc": False,
            },
            "negative_prompt": p.negative_prompt,
            "deliberate_euler_ancestral_bug": False,
            "prefer_brownian": True,
    }
    if overrides:
        parameters.update(overrides)
    return {
        "input": p.prompt,
        "model": p.model,
        "action": "generate",
        "parameters": parameters,
    }


@dataclass
class RetryPolicy:
    max_attempts_per_round: int = 3
    cooldown_seconds: int = 300
    request_timeout: int = 180


def generate_image(
    api_key: str,
    params: GenerateParams,
    retry: Optional[RetryPolicy] = None,
    log: Optional[Callable[[str], None]] = None,
    is_cancelled: Optional[Callable[[], bool]] = None,
    proxy_url: Optional[str] = None,
) -> bytes:
    """生成单张图片，返回 PNG bytes。失败按策略循环重试，永不放弃（除非取消）。"""
    pngs = generate_images(
        api_key=api_key, params=params, n_samples=1,
        retry=retry, log=log, is_cancelled=is_cancelled,
        proxy_url=proxy_url,
    )
    return pngs[0]


def generate_images(
    api_key: str,
    params: GenerateParams,
    n_samples: int = 1,
    retry: Optional[RetryPolicy] = None,
    log: Optional[Callable[[str], None]] = None,
    is_cancelled: Optional[Callable[[], bool]] = None,
    proxy_url: Optional[str] = None,
) -> list[bytes]:
    """单次请求生成 n_samples 张，返回 PNG bytes 列表。"""
    if retry is None:
        retry = RetryPolicy()
    if log is None:
        log = lambda _msg: None
    if is_cancelled is None:
        is_cancelled = lambda: False

    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
        "Accept": "application/x-zip-compressed, */*",
    }
    payload = _build_payload(params, n_samples=n_samples,
                             overrides=params.overrides)

    # 关掉 requests 对环境变量/系统代理的自动读取，
    # 避免被 Cherry Studio 等软件设置的 HTTP_PROXY/系统代理污染。
    # 走不走代理由用户填的 proxy_url 决定。
    session = requests.Session()
    session.trust_env = False
    if proxy_url:
        proxies = {"http": proxy_url, "https": proxy_url}
    else:
        proxies = {"http": None, "https": None}

    round_index = 0
    while True:
        if is_cancelled():
            raise RuntimeError("用户取消")
        round_index += 1
        for attempt in range(1, retry.max_attempts_per_round + 1):
            if is_cancelled():
                raise RuntimeError("用户取消")
            try:
                resp = session.post(
                    API_URL,
                    json=payload,
                    headers=headers,
                    timeout=retry.request_timeout,
                    proxies=proxies,
                )
                if resp.status_code == 200:
                    return _extract_pngs_from_zip(resp.content)
                msg = f"HTTP {resp.status_code}: {resp.text[:200]}"
                log(f"  第{round_index}轮第{attempt}次失败 - {msg}")
            except Exception as e:
                log(f"  第{round_index}轮第{attempt}次失败 - {type(e).__name__}: {e}")

        log(f"  连续 {retry.max_attempts_per_round} 次失败，等待 {retry.cooldown_seconds} 秒后再试")
        for _ in range(retry.cooldown_seconds):
            if is_cancelled():
                raise RuntimeError("用户取消")
            time.sleep(1)


def _extract_pngs_from_zip(data: bytes) -> list[bytes]:
    out: list[bytes] = []
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        for name in zf.namelist():
            if name.lower().endswith(".png"):
                out.append(zf.read(name))
    if not out:
        raise RuntimeError("响应 ZIP 中未找到 PNG")
    return out


def _extract_png_from_zip(data: bytes) -> bytes:
    return _extract_pngs_from_zip(data)[0]
