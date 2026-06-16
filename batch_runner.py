"""生成调度。支持三种模式：single / multi / batch。"""
from __future__ import annotations

import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Optional

from nai_client import GenerateParams, RetryPolicy, generate_image, generate_images
from utils import (
    join_segments,
    sanitize_for_dirname,
    split_by_separator,
    timestamp_filename,
)


@dataclass
class Segment:
    name: str
    content: str


@dataclass
class GenTask:
    """任意模式的生成任务。"""
    api_key: str
    output_dir: str
    cache_dir: str  # 单张/多张落到这里
    segments: list[Segment]
    negative_prompt: str
    model: str
    width: int
    height: int
    steps: int
    scale: float
    sampler: str
    noise_schedule: str
    fixed_seed_enabled: bool
    fixed_seed: int
    request_interval: float
    retry_per_round: int
    cooldown_seconds: int
    # 模式相关
    mode: str  # "single" | "multi" | "batch"
    multi_count: int = 1
    multi_parallel: bool = False  # True=单请求出 N 张（按张扣点），False=循环 N 次
    multi_to_output: bool = False  # True=多张直接落输出目录，跳过缓存
    batch_segment_name: str = ""  # 仅 batch 模式使用
    batch_repeat: int = 1  # 批量模式每个变量重复几次（>1 必须随机种子）
    batch_resume: bool = True  # 续跑：跳过目录里已有 png 的变量
    # 高级 payload.parameters 覆盖（合并到底层 build_payload）
    extra_overrides: dict | None = None
    cfg_rescale: float = 0.0
    quality_toggle: bool = True
    auto_smea: bool = False
    # 代理 URL，比如 "http://127.0.0.1:7890"。空字符串 = 直连。
    # 程序内部会强制忽略系统代理 / 环境变量代理，只用这里填的。
    proxy_url: str = ""


class BatchRunner:
    """后台线程跑生成任务，支持暂停/停止/日志/进度/单张完成回调。"""

    def __init__(
        self,
        log_cb: Callable[[str], None],
        progress_cb: Callable[[int, int], None],
        done_cb: Callable[[bool, str], None],
        image_cb: Callable[[str], None],
    ):
        """image_cb(file_path): 每生成成功一张图回调一次，参数是 PNG 绝对路径。"""
        self._log = log_cb
        self._progress = progress_cb
        self._done = done_cb
        self._image = image_cb

        self._thread: Optional[threading.Thread] = None
        self._stop_event = threading.Event()
        self._pause_event = threading.Event()
        self._pause_event.set()

    def is_running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def start(self, task: GenTask) -> None:
        if self.is_running():
            self._log("已有任务在跑，请先停止")
            return
        self._stop_event.clear()
        self._pause_event.set()
        self._thread = threading.Thread(target=self._run, args=(task,), daemon=True)
        self._thread.start()

    def pause(self) -> None:
        self._pause_event.clear()
        self._log("已暂停")

    def resume(self) -> None:
        self._pause_event.set()
        self._log("已恢复")

    def stop(self) -> None:
        self._stop_event.set()
        self._pause_event.set()
        self._log("收到停止指令")

    def _check_pause_stop(self) -> bool:
        while not self._pause_event.is_set():
            if self._stop_event.is_set():
                return True
            time.sleep(0.2)
        return self._stop_event.is_set()

    def _is_cancelled(self) -> bool:
        return self._stop_event.is_set()

    def _run(self, task: GenTask) -> None:
        try:
            self._validate(task)
        except Exception as e:
            self._done(False, f"校验失败：{e}")
            return

        # 选择落地根目录
        if task.mode == "single":
            target_root_str = task.cache_dir
        elif task.mode == "multi":
            target_root_str = task.output_dir if task.multi_to_output else task.cache_dir
        else:  # batch
            target_root_str = task.output_dir
        if not target_root_str:
            self._done(False, "目录未配置")
            return
        target_root = Path(target_root_str)
        try:
            target_root.mkdir(parents=True, exist_ok=True)
        except Exception as e:
            self._done(False, f"无法创建目录：{e}")
            return

        retry = RetryPolicy(
            max_attempts_per_round=task.retry_per_round,
            cooldown_seconds=task.cooldown_seconds,
        )

        try:
            if task.mode == "single":
                self._run_single(task, target_root, retry)
            elif task.mode == "multi":
                self._run_multi(task, target_root, retry)
            elif task.mode == "batch":
                self._run_batch(task, target_root, retry)
            else:
                self._done(False, f"未知模式：{task.mode}")
                return
        except StopIteration as e:
            self._done(False, str(e))

    # ---------- 模式实现 ----------

    def _run_single(self, task: GenTask, out_root: Path, retry: RetryPolicy):
        prompt = join_segments([s.content for s in task.segments])
        if not prompt.strip():
            self._done(False, "提示词为空")
            return
        self._progress(0, 1)
        self._log(f"[单张] prompt: {self._truncate(prompt)}")
        target_dir = out_root
        ok = self._gen_one(task, prompt, target_dir, retry)
        self._progress(1, 1)
        self._done(True, f"单张完成：成功 {1 if ok else 0}/1")

    def _run_multi(self, task: GenTask, out_root: Path, retry: RetryPolicy):
        prompt = join_segments([s.content for s in task.segments])
        if not prompt.strip():
            self._done(False, "提示词为空")
            return
        n = max(1, task.multi_count)
        target_dir = out_root

        if task.multi_parallel:
            # 一次请求出 N 张：NAI 官方限制最多 4 张
            if n > 4:
                self._done(False, f"并发模式单次最多 4 张，当前请求 {n}")
                return
            self._log(f"[多张-并发] 一次请求出 {n} 张（按张扣点）")
            self._log(f"  prompt: {self._truncate(prompt)}")
            self._progress(0, n)
            success = self._gen_n_in_one(task, prompt, n, target_dir, retry)
            self._progress(n, n)
            self._done(True, f"多张-并发完成：成功 {success}/{n}")
            return

        # 逐张：循环 N 次 n_samples=1（免费额度通常不扣点）
        self._log(f"[多张-逐张] 共 {n} 张")
        self._log(f"  prompt: {self._truncate(prompt)}")
        self._progress(0, n)
        success = 0
        for i in range(1, n + 1):
            if self._check_pause_stop():
                self._done(False, f"已停止（完成 {success}/{n}）")
                return
            self._log(f"[{i}/{n}]")
            if self._gen_one(task, prompt, target_dir, retry):
                success += 1
            self._progress(i, n)
            if i < n and not self._sleep_with_check(task.request_interval):
                self._done(False, f"已停止（完成 {success}/{n}）")
                return
        self._done(True, f"多张-逐张完成：成功 {success}/{n}")

    def _run_batch(self, task: GenTask, out_root: Path, retry: RetryPolicy):
        batch_seg = next(
            (s for s in task.segments if s.name == task.batch_segment_name), None
        )
        if batch_seg is None:
            self._done(False, f"找不到批量段：{task.batch_segment_name}")
            return
        items = split_by_separator(batch_seg.content)
        if not items:
            self._done(False, "批量段内容为空，请填写并用分隔符分隔")
            return

        repeat = max(1, int(task.batch_repeat or 1))
        if repeat > 1 and task.fixed_seed_enabled:
            self._done(False, "重复次数 >1 时必须使用随机种子（关闭固定种子），"
                              "否则同 prompt+同 seed 会被 NAI 判为重复请求")
            return

        n_items = len(items)
        total = n_items * repeat
        self._log(f"[批量] 批量段=[{batch_seg.name}]，"
                  f"共 {n_items} 个变量 × 每个 {repeat} 次 = {total} 张"
                  + ("（续跑模式）" if task.batch_resume else ""))
        self._progress(0, total)

        # 在输出目录下按"段名"再分一级，方便区分到底是哪个变量的产物
        seg_dir_name = sanitize_for_dirname(batch_seg.name) or "batch"
        seg_root = out_root / seg_dir_name
        try:
            seg_root.mkdir(parents=True, exist_ok=True)
        except Exception as e:
            self._done(False, f"无法创建段目录：{e}")
            return
        self._log(f"  输出根目录：{seg_root}")

        success = 0
        done_count = 0
        skipped_total = 0
        for idx, item in enumerate(items, start=1):
            full_segments = [
                item if s.name == batch_seg.name else s.content
                for s in task.segments
            ]
            prompt = join_segments(full_segments)
            dir_name = sanitize_for_dirname(item)
            target_dir = seg_root / dir_name
            target_dir.mkdir(parents=True, exist_ok=True)
            tag_text_path = target_dir / "tag.txt"
            try:
                tag_text_path.write_text(item, encoding="utf-8")
            except Exception as e:
                self._log(f"  tag.txt 写入失败：{e}")

            # 续跑：本变量目录里已有 N 张就跳过 N 次
            existing = 0
            if task.batch_resume:
                try:
                    existing = sum(
                        1 for p in target_dir.iterdir()
                        if p.is_file() and p.suffix.lower() == ".png"
                    )
                except Exception:
                    existing = 0
            skip_n = min(existing, repeat)
            need = repeat - skip_n

            self._log(f"[变量 {idx}/{n_items}] {batch_seg.name} = {item}")
            self._log(f"  目录: {dir_name}")
            self._log(f"  prompt: {self._truncate(prompt)}")
            if task.batch_resume and skip_n > 0:
                self._log(f"  续跑：已存在 {skip_n} 张，"
                          f"本次需补 {need} 张")

            # 把跳过的当作已完成累加进进度，但不计入 success（因为不是本次成功）
            if skip_n > 0:
                done_count += skip_n
                skipped_total += skip_n
                self._progress(done_count, total)

            for k in range(skip_n + 1, repeat + 1):
                if self._check_pause_stop():
                    self._done(False,
                               f"已停止（本次成功 {success}，"
                               f"跳过 {skipped_total}，"
                               f"完成 {done_count}/{total}）")
                    return
                if repeat > 1:
                    self._log(f"  [{k}/{repeat}]")

                if self._gen_one(task, prompt, target_dir, retry):
                    success += 1
                done_count += 1
                self._progress(done_count, total)

                if done_count < total and not self._sleep_with_check(
                        task.request_interval):
                    self._done(False,
                               f"已停止（本次成功 {success}，"
                               f"跳过 {skipped_total}，"
                               f"完成 {done_count}/{total}）")
                    return

        msg = f"批量完成：本次成功 {success}/{total - skipped_total}"
        if skipped_total:
            msg += f"（跳过已有 {skipped_total}）"
        self._done(True, msg)

    # ---------- 辅助 ----------

    def _build_params(self, task: GenTask, prompt: str) -> GenerateParams:
        seed = task.fixed_seed if task.fixed_seed_enabled else 0
        return GenerateParams(
            prompt=prompt,
            negative_prompt=task.negative_prompt,
            model=task.model,
            width=task.width,
            height=task.height,
            steps=task.steps,
            scale=task.scale,
            sampler=task.sampler,
            noise_schedule=task.noise_schedule,
            seed=seed,
            cfg_rescale=task.cfg_rescale,
            quality_toggle=task.quality_toggle,
            auto_smea=task.auto_smea,
            overrides=task.extra_overrides,
        )

    def _gen_n_in_one(self, task: GenTask, prompt: str, n: int,
                      target_dir: Path, retry: RetryPolicy) -> int:
        """单次请求出 N 张，返回成功保存的张数。"""
        params = self._build_params(task, prompt)
        try:
            pngs = generate_images(
                api_key=task.api_key,
                params=params,
                n_samples=n,
                retry=retry,
                log=self._log,
                is_cancelled=self._is_cancelled,
                proxy_url=task.proxy_url or None,
            )
        except RuntimeError as e:
            if "取消" in str(e):
                raise StopIteration("已停止")
            self._log(f"  异常：{e}")
            return 0

        ok = 0
        for png_bytes in pngs:
            file_path = target_dir / timestamp_filename("png")
            try:
                with open(file_path, "wb") as f:
                    f.write(png_bytes)
                self._log(f"  已保存：{file_path}")
                try:
                    self._image(str(file_path))
                except Exception:
                    pass
                ok += 1
            except Exception as e:
                self._log(f"  保存失败：{e}")
        return ok

    def _gen_one(self, task: GenTask, prompt: str, target_dir: Path,
                 retry: RetryPolicy) -> bool:
        params = self._build_params(task, prompt)
        try:
            png_bytes = generate_image(
                api_key=task.api_key,
                params=params,
                retry=retry,
                log=self._log,
                is_cancelled=self._is_cancelled,
                proxy_url=task.proxy_url or None,
            )
        except RuntimeError as e:
            if "取消" in str(e):
                raise StopIteration("已停止")
            self._log(f"  异常：{e}")
            return False

        file_path = target_dir / timestamp_filename("png")
        try:
            with open(file_path, "wb") as f:
                f.write(png_bytes)
            self._log(f"  已保存：{file_path}")
            try:
                self._image(str(file_path))
            except Exception:
                pass
            return True
        except Exception as e:
            self._log(f"  保存失败：{e}")
            return False

    def _sleep_with_check(self, seconds: float) -> bool:
        """睡眠期间允许暂停/停止。返回 False 表示被停止。"""
        remain = seconds
        while remain > 0:
            if self._check_pause_stop():
                return False
            sl = min(0.2, remain)
            time.sleep(sl)
            remain -= sl
        return True

    @staticmethod
    def _truncate(s: str, n: int = 120) -> str:
        return s if len(s) <= n else s[:n] + "..."

    def _validate(self, task: GenTask) -> None:
        if not task.api_key.strip():
            raise ValueError("API Key 不能为空")
        if not task.output_dir.strip():
            raise ValueError("输出目录不能为空")
        if not task.segments:
            raise ValueError("提示词分段不能为空")
