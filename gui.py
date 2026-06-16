"""GUI 主程序。左：参数+提示词+日志；右：预览（大图+缩略图列）。"""
from __future__ import annotations

import os
import json
import queue
import shutil
import subprocess
import sys
import tkinter as tk
from collections import deque
from pathlib import Path
from tkinter import filedialog, messagebox

import customtkinter as ctk
from PIL import Image, ImageTk

from batch_runner import BatchRunner, GenTask, Segment
from config_store import load_config, save_config
from utils import SEPARATOR


SAMPLERS_HINT = (
    "常用值: k_euler_ancestral / k_euler / k_dpmpp_2s_ancestral / "
    "k_dpmpp_2m_sde / k_dpmpp_2m / k_dpmpp_sde"
)
NOISE_HINT = "常用值: karras / exponential / polyexponential / native"

# 分辨率预设：(显示名, 宽, 高)；None 表示自定义
RESOLUTION_PRESETS: list[tuple[str, int | None, int | None]] = [
    ("— Normal —", None, None),
    ("Normal · Portrait 832×1216",   832, 1216),
    ("Normal · Landscape 1216×832",  1216, 832),
    ("Normal · Square 1024×1024",    1024, 1024),
    ("— Large —", None, None),
    ("Large · Portrait 1024×1536",   1024, 1536),
    ("Large · Landscape 1536×1024",  1536, 1024),
    ("Large · Square 1472×1472",     1472, 1472),
    ("— Wallpaper —", None, None),
    ("Wallpaper · Portrait 1088×1920",  1088, 1920),
    ("Wallpaper · Landscape 1920×1088", 1920, 1088),
    ("Wallpaper · Square 640×640",       640,  640),
    ("Custom (自定义)", None, None),
]
RESOLUTION_LABELS = [name for name, _, _ in RESOLUTION_PRESETS]
RESOLUTION_HEADER_LABELS = {n for n, w, h in RESOLUTION_PRESETS
                            if w is None and h is None and n != "Custom (自定义)"}

GEN_MODES = [
    ("single", "单张"),
    ("multi", "多张"),
    ("batch", "批量替换"),
]
MODE_LABEL = {k: v for k, v in GEN_MODES}

THUMB_LIMIT = 20
THUMB_SIZE = (96, 96)

ctk.set_appearance_mode("System")
ctk.set_default_color_theme("blue")
# 关闭动态控件缩放，减少滚动时重绘开销
try:
    ctk.deactivate_automatic_dpi_awareness()
except Exception:
    pass
ctk.set_widget_scaling(1.0)
ctk.set_window_scaling(1.0)

# 统一字体
try:
    from customtkinter import ThemeManager
    if "CTkFont" in ThemeManager.theme:
        ThemeManager.theme["CTkFont"]["family"] = "Microsoft YaHei UI"
        ThemeManager.theme["CTkFont"]["size"] = 12
        ThemeManager.theme["CTkFont"]["weight"] = "normal"
except Exception:
    pass


# ======================================================================
# 提示词分段行
# ======================================================================
class SegmentRow(ctk.CTkFrame):
    MIN_HEIGHT = 40
    MAX_HEIGHT = 800
    DEFAULT_HEIGHT = 96

    def __init__(self, master, name: str, content: str,
                 on_remove, on_move_up, on_move_down, on_rename,
                 height: int | None = None):
        super().__init__(master, fg_color="transparent", corner_radius=0)
        self._on_remove = on_remove
        self._on_move_up = on_move_up
        self._on_move_down = on_move_down
        self._on_rename = on_rename

        left = ctk.CTkFrame(self, fg_color="transparent")
        left.grid(row=0, column=0, sticky="nw", padx=(4, 4), pady=2)

        self.name_var = tk.StringVar(value=name)
        self.name_entry = ctk.CTkEntry(left, textvariable=self.name_var,
                                       width=80, corner_radius=4)
        self.name_entry.pack(side="left")
        self.name_entry.bind("<FocusOut>", self._handle_rename)
        self.name_entry.bind("<Return>", self._handle_rename)

        self._tb_height = max(self.MIN_HEIGHT,
                              min(self.MAX_HEIGHT,
                                  int(height or self.DEFAULT_HEIGHT)))
        self.textbox = ctk.CTkTextbox(self, height=self._tb_height,
                                      wrap="word", corner_radius=4)
        self.textbox.grid(row=0, column=1, sticky="nsew", padx=4, pady=2)
        if content:
            self.textbox.insert("1.0", content)

        # 拖拽手柄（textbox 下方，跨整行宽，鼠标按住可调高度）
        self.grip = tk.Frame(self, height=5, bg="#666",
                             cursor="sb_v_double_arrow")
        self.grip.grid(row=1, column=0, columnspan=3, sticky="ew",
                       padx=4, pady=(0, 2))
        self.grip.bind("<ButtonPress-1>", self._grip_start)
        self.grip.bind("<B1-Motion>", self._grip_drag)
        # 双击 grip 重置为默认高度
        self.grip.bind("<Double-Button-1>", self._grip_reset)

        right = ctk.CTkFrame(self, fg_color="transparent")
        right.grid(row=0, column=2, sticky="ne", padx=(4, 4), pady=2)
        btn_row = ctk.CTkFrame(right, fg_color="transparent")
        btn_row.pack()
        ctk.CTkButton(btn_row, text="↑", width=28, corner_radius=4,
                      command=self._move_up).pack(side="left", padx=1)
        ctk.CTkButton(btn_row, text="↓", width=28, corner_radius=4,
                      command=self._move_down).pack(side="left", padx=1)
        ctk.CTkButton(btn_row, text="✕", width=28, corner_radius=4,
                      command=self._remove,
                      fg_color="#a23", hover_color="#c44").pack(side="left", padx=1)

        self.grid_columnconfigure(1, weight=1)

    @property
    def name(self) -> str:
        return self.name_var.get().strip() or "未命名"

    @property
    def content(self) -> str:
        return self.textbox.get("1.0", "end").rstrip("\n")

    @property
    def textbox_height(self) -> int:
        return self._tb_height

    def set_content(self, text: str) -> None:
        self.textbox.delete("1.0", "end")
        if text:
            self.textbox.insert("1.0", text)

    def _grip_start(self, evt):
        self._drag_y0 = evt.y_root
        self._drag_h0 = self._tb_height

    def _grip_drag(self, evt):
        if not hasattr(self, "_drag_y0"):
            return
        new_h = self._drag_h0 + (evt.y_root - self._drag_y0)
        new_h = max(self.MIN_HEIGHT, min(self.MAX_HEIGHT, int(new_h)))
        if new_h != self._tb_height:
            self._tb_height = new_h
            try:
                self.textbox.configure(height=new_h)
            except Exception:
                pass

    def _grip_reset(self, _evt=None):
        self._tb_height = self.DEFAULT_HEIGHT
        try:
            self.textbox.configure(height=self.DEFAULT_HEIGHT)
        except Exception:
            pass

    def _remove(self):
        self._on_remove(self)

    def _move_up(self):
        self._on_move_up(self)

    def _move_down(self):
        self._on_move_down(self)

    def _handle_rename(self, _evt=None):
        new_name = self.name_var.get().strip() or "未命名"
        self.name_var.set(new_name)
        self._on_rename()


# ======================================================================
# 批量设置弹窗
# ======================================================================
class BatchSettingsDialog(ctk.CTkToplevel):
    def __init__(self, master, segments: list[Segment], current_seg_name: str,
                 current_content: str, current_repeat: int,
                 current_resume: bool, on_save):
        super().__init__(master)
        self.title("批量替换 - 设置")
        self.geometry("600x600")
        self.transient(master)
        self.grab_set()

        self._on_save = on_save
        self._segments = segments

        ctk.CTkLabel(self, text="选择批量替换的分段：", anchor="w").pack(
            fill="x", padx=12, pady=(12, 4))
        names = [s.name for s in segments] or [""]
        if current_seg_name not in names:
            current_seg_name = names[0]
        self.seg_var = tk.StringVar(value=current_seg_name)
        ctk.CTkOptionMenu(self, variable=self.seg_var, values=names).pack(
            fill="x", padx=12, pady=(0, 8))

        # 每个变量重复次数
        rep_row = ctk.CTkFrame(self, fg_color="transparent")
        rep_row.pack(fill="x", padx=12, pady=(0, 8))
        ctk.CTkLabel(
            rep_row,
            text="每个变量重复生成几次（>1 必须随机种子）：",
            anchor="w",
        ).pack(side="left")
        self.repeat_var = tk.StringVar(value=str(max(1, int(current_repeat or 1))))
        ctk.CTkEntry(rep_row, textvariable=self.repeat_var, width=70).pack(
            side="left", padx=(8, 0))

        # 续跑开关：跳过目录里已有 png 数量
        self.resume_var = tk.BooleanVar(value=bool(current_resume))
        ctk.CTkCheckBox(
            self,
            text="续跑：跳过目录中已有 PNG 的变量（按张数计）",
            variable=self.resume_var,
        ).pack(anchor="w", padx=12, pady=(0, 8))

        ctk.CTkLabel(
            self,
            text=f"在下方填入批量内容，多组用 {SEPARATOR} 分隔。",
            anchor="w",
        ).pack(fill="x", padx=12, pady=(4, 0))

        bar = ctk.CTkFrame(self, fg_color="transparent")
        bar.pack(fill="x", padx=12, pady=(2, 4))
        ctk.CTkButton(bar, text="插入分隔符", width=110,
                      command=self._insert_sep).pack(side="left")
        ctk.CTkLabel(bar, text=f"  当前分隔符：{SEPARATOR}").pack(side="left")

        self.textbox = ctk.CTkTextbox(self, wrap="word")
        self.textbox.pack(fill="both", expand=True, padx=12, pady=(0, 8))
        if current_content:
            self.textbox.insert("1.0", current_content)

        btns = ctk.CTkFrame(self, fg_color="transparent")
        btns.pack(fill="x", padx=12, pady=(0, 12))
        ctk.CTkButton(btns, text="取消", command=self.destroy,
                      fg_color="gray", hover_color="#888").pack(side="right", padx=4)
        ctk.CTkButton(btns, text="保存", command=self._save).pack(side="right", padx=4)

    def _insert_sep(self):
        self.textbox.insert("insert", SEPARATOR)

    def _save(self):
        seg_name = self.seg_var.get()
        content = self.textbox.get("1.0", "end").rstrip("\n")
        if not content.strip():
            messagebox.showwarning("提示", "批量内容不能为空", parent=self)
            return
        try:
            repeat = int(self.repeat_var.get().strip() or "1")
            if repeat < 1:
                raise ValueError
        except ValueError:
            messagebox.showwarning(
                "提示", "重复次数必须是正整数", parent=self)
            return
        self._on_save(seg_name, content, repeat, bool(self.resume_var.get()))
        self.destroy()


# ======================================================================
# PNG 元数据读取 + 信息查看弹窗
# ======================================================================
def read_png_info(path: str) -> dict:
    """读 NAI PNG 中的元数据。

    NAI 把 prompt/参数 JSON 塞在 PNG 的 tEXt/iTXt chunk 里，
    常见 key: Title / Description / Software / Source / Comment。
    Comment 里是完整 JSON。
    """
    info: dict = {}
    try:
        with Image.open(path) as im:
            for k, v in (im.info or {}).items():
                if isinstance(v, (bytes, bytearray)):
                    try:
                        v = v.decode("utf-8", "replace")
                    except Exception:
                        v = str(v)
                info[str(k)] = v
            info["_size"] = f"{im.width}x{im.height}"
            info["_format"] = im.format or ""
    except Exception as e:
        info["_error"] = f"读取失败：{e}"
    return info


def format_png_info(path: str, info: dict) -> str:
    """把 info dict 拼成可读文本，Comment(JSON) 单独美化。"""
    lines: list[str] = []
    lines.append(f"文件：{path}")
    if "_size" in info:
        lines.append(f"尺寸：{info['_size']}")
    if "_format" in info:
        lines.append(f"格式：{info['_format']}")
    lines.append("")

    # 优先把 NAI 的 Comment(JSON) 美化展开
    comment = info.get("Comment")
    if comment:
        try:
            obj = json.loads(comment)
            lines.append("=== Comment (JSON 美化) ===")
            lines.append(json.dumps(obj, ensure_ascii=False, indent=2))
            lines.append("")
        except Exception:
            lines.append("=== Comment ===")
            lines.append(str(comment))
            lines.append("")

    # 其他元数据原样列出
    skip = {"_size", "_format", "Comment"}
    extras = [(k, v) for k, v in info.items() if k not in skip]
    if extras:
        lines.append("=== 其他元数据 ===")
        for k, v in extras:
            lines.append(f"{k}: {v}")
    return "\n".join(lines)


class ImageInfoWindow(ctk.CTkToplevel):
    def __init__(self, master, path: str):
        super().__init__(master)
        self.title(f"图片信息 - {Path(path).name}")
        self.geometry("780x620")
        self.transient(master)

        info = read_png_info(path)
        text = format_png_info(path, info)

        bar = ctk.CTkFrame(self, fg_color="transparent")
        bar.pack(fill="x", padx=10, pady=(10, 4))
        ctk.CTkButton(
            bar, text="复制全部", width=90,
            command=lambda: self._copy(text),
        ).pack(side="left")
        ctk.CTkButton(
            bar, text="复制 Prompt", width=110,
            command=lambda: self._copy_prompt(info),
        ).pack(side="left", padx=(6, 0))
        ctk.CTkButton(
            bar, text="复制参数 JSON", width=130,
            command=lambda: self._copy(info.get("Comment", "")),
        ).pack(side="left", padx=(6, 0))
        ctk.CTkButton(
            bar, text="关闭", width=70,
            fg_color="gray", hover_color="#888",
            command=self.destroy,
        ).pack(side="right")

        self.textbox = ctk.CTkTextbox(self, wrap="word")
        self.textbox.pack(fill="both", expand=True, padx=10, pady=(0, 10))
        self.textbox.insert("1.0", text)
        self.textbox.configure(state="normal")  # 允许选中复制

    def _copy(self, s: str):
        try:
            self.clipboard_clear()
            self.clipboard_append(s)
        except Exception:
            pass

    def _copy_prompt(self, info: dict):
        # NAI 的 Comment JSON 里通常 prompt 在顶层 "prompt" 或者 v4_prompt.caption.base_caption
        comment = info.get("Comment", "")
        prompt = ""
        try:
            obj = json.loads(comment) if comment else {}
            prompt = obj.get("prompt") or ""
            if not prompt:
                prompt = (obj.get("v4_prompt", {})
                              .get("caption", {})
                              .get("base_caption", "")) or ""
        except Exception:
            pass
        if not prompt:
            # 退而求其次：用 Description 字段
            prompt = info.get("Description", "") or ""
        self._copy(prompt)


# ======================================================================
# 批量模式独立进度窗口
# ======================================================================
class BatchProgressWindow(ctk.CTkToplevel):
    def __init__(self, master, on_stop, on_close=None):
        super().__init__(master)
        self.title("批量生成进度")
        self.geometry("720x780")
        self.transient(master)

        self._on_stop_cb = on_stop
        self._on_close_cb = on_close
        self._main_image: ctk.CTkImage | None = None
        self._current_path: str | None = None
        self._resize_after: str | None = None
        self._last_size: tuple[int, int] = (0, 0)

        self.preview = tk.Label(
            self, text="（等待生成）", bd=0, highlightthickness=0,
            bg="#383838", fg="#ddd",
        )
        self.preview.pack(fill="both", expand=True, padx=10, pady=10)
        self.preview.bind("<Configure>", self._on_resize)
        self.preview.bind("<Button-3>", self._on_right_click)

        bar_row = ctk.CTkFrame(self, fg_color="transparent")
        bar_row.pack(fill="x", padx=10, pady=(0, 6))
        bar_row.grid_columnconfigure(1, weight=1)
        self.label = ctk.CTkLabel(bar_row, text="进度: 0 / 0", width=120)
        self.label.grid(row=0, column=0, sticky="w", padx=(2, 8))
        self.bar = ctk.CTkProgressBar(bar_row)
        self.bar.grid(row=0, column=1, sticky="ew")
        self.bar.set(0)

        btns = ctk.CTkFrame(self, fg_color="transparent")
        btns.pack(fill="x", padx=10, pady=(0, 10))
        self.stop_btn = ctk.CTkButton(
            btns, text="停止", fg_color="#a23", hover_color="#c44",
            command=self._stop,
        )
        self.stop_btn.pack(side="right")

        self.protocol("WM_DELETE_WINDOW", self._on_close)

    def update_progress(self, cur: int, total: int):
        try:
            self.label.configure(text=f"进度: {cur} / {total}")
            self.bar.set(cur / total if total > 0 else 0)
        except Exception:
            pass

    def update_image(self, path: str):
        self._current_path = path
        self._render()

    def mark_done(self, msg: str):
        try:
            self.label.configure(text=msg)
            self.stop_btn.configure(text="关闭", command=self._on_close,
                                    fg_color=("#3a7", "#3a7"),
                                    hover_color=("#2a6", "#2a6"))
        except Exception:
            pass

    def _stop(self):
        if self._on_stop_cb:
            self._on_stop_cb()

    def _on_close(self):
        if self._on_close_cb:
            try:
                self._on_close_cb()
            except Exception:
                pass
        self.destroy()

    def _on_resize(self, _evt=None):
        if self._current_path is None:
            return
        if self._resize_after is not None:
            try:
                self.after_cancel(self._resize_after)
            except Exception:
                pass
        self._resize_after = self.after(120, self._render)

    def _on_right_click(self, event):
        if not self._current_path:
            return
        path = self._current_path
        menu = tk.Menu(self, tearoff=0)
        menu.add_command(
            label="查看图片信息",
            command=lambda p=path: ImageInfoWindow(self, p),
        )
        menu.add_command(
            label="外部程序打开",
            command=lambda p=path: self._open_externally(p),
        )
        try:
            menu.tk_popup(event.x_root, event.y_root)
        finally:
            menu.grab_release()

    def _open_externally(self, path: str):
        try:
            if sys.platform.startswith("win"):
                os.startfile(path)
            elif sys.platform == "darwin":
                subprocess.Popen(["open", path])
            else:
                subprocess.Popen(["xdg-open", path])
        except Exception:
            pass

    def _render(self):
        self._resize_after = None
        if not self._current_path:
            return
        try:
            img = Image.open(self._current_path).convert("RGB")
        except Exception:
            return
        w = max(self.preview.winfo_width(), 100)
        h = max(self.preview.winfo_height(), 100)
        self._last_size = (w, h)
        iw, ih = img.size
        ratio = min(w / iw, h / ih, 1.0)
        nw, nh = max(1, int(iw * ratio)), max(1, int(ih * ratio))
        if (nw, nh) != img.size:
            img = img.resize((nw, nh), Image.LANCZOS)
        ph = ImageTk.PhotoImage(img)
        self._main_image = ph
        try:
            self.preview.configure(image=ph, text="")
        except Exception:
            pass


# ======================================================================
# 主程序
# ======================================================================
class App(ctk.CTk):
    def __init__(self):
        super().__init__()
        self.title("NovelAI 画风批量对比工具")
        self.geometry("1500x900")
        self.minsize(1200, 760)

        self.cfg = load_config()
        self.segment_rows: list[SegmentRow] = []
        self._log_queue: queue.Queue[str] = queue.Queue()
        self._progress_queue: queue.Queue[tuple[int, int]] = queue.Queue()
        self._done_queue: queue.Queue[tuple[bool, str]] = queue.Queue()
        self._image_queue: queue.Queue[str] = queue.Queue()

        # 预览/缩略图状态（每项：dict path/selected/downloaded/btn/check_btn/badge）
        self._thumbs: list[dict] = []
        self._main_image: ctk.CTkImage | None = None
        self._main_image_path: str | None = None
        self._main_resize_after: str | None = None
        self._last_preview_size: tuple[int, int] = (0, 0)

        # 批量模式独立进度窗口
        self._batch_window: BatchProgressWindow | None = None

        # 批量设置
        self._batch_seg_name = self.cfg.get("batch_segment_name", "画师")
        self._batch_content = self.cfg.get("batch_content", "")
        self._batch_repeat = int(self.cfg.get("batch_repeat", 1) or 1)
        self._batch_resume = bool(self.cfg.get("batch_resume", True))

        # 生成模式
        self._gen_mode = self.cfg.get("gen_mode", "single")
        self._multi_count = int(self.cfg.get("multi_count", 4))
        self._multi_parallel = bool(self.cfg.get("multi_parallel", False))
        self._multi_to_output = bool(self.cfg.get("multi_to_output", False))

        # 自动保存 + 撤销栈（最多 5 步）
        self._undo_stack: deque[dict] = deque(maxlen=5)
        self._save_after: str | None = None
        # 启动期间抑制追踪，避免初始构建一连串触发
        self._suppress_change_tracking = True

        self._build_ui()
        self._ensure_cache_dir()
        self._apply_resolution_state()
        self._poll_queues()
        self._refresh_gen_button()
        self._refresh_action_buttons()
        self._suppress_change_tracking = False
        self._wire_change_tracking()
        # 初始基线快照，供首次撤销使用
        self._undo_stack.append(self._snapshot_state())

        self.runner = BatchRunner(
            log_cb=self._log_queue.put,
            progress_cb=lambda c, t: self._progress_queue.put((c, t)),
            done_cb=lambda ok, msg: self._done_queue.put((ok, msg)),
            image_cb=self._image_queue.put,
        )

        self.protocol("WM_DELETE_WINDOW", self._on_close)

    # ==================================================================
    # UI 构建
    # ==================================================================

    def _build_ui(self):
        main = ctk.CTkFrame(self, fg_color="transparent")
        main.pack(fill="both", expand=True, padx=10, pady=10)

        main.grid_columnconfigure(0, weight=3)
        main.grid_columnconfigure(1, weight=4)
        main.grid_rowconfigure(0, weight=1)

        self._build_left(main)
        self._build_right(main)

    # ---------------- 左侧 ----------------

    def _build_left(self, parent):
        left = ctk.CTkFrame(parent)
        left.grid(row=0, column=0, sticky="nsew", padx=(0, 6))
        left.grid_columnconfigure(0, weight=1)
        left.grid_rowconfigure(0, weight=1)

        scroll = ctk.CTkScrollableFrame(left, label_text="")
        scroll.grid(row=0, column=0, sticky="nsew", padx=4, pady=4)
        scroll.grid_columnconfigure(0, weight=1)
        self._left_scroll = scroll

        self._build_param_block(scroll)
        self._build_prompt_block(scroll)

    def _build_param_block(self, parent):
        # API Key
        ctk.CTkLabel(parent, text="NovelAI API Key", anchor="w").grid(
            row=0, column=0, sticky="ew", padx=6, pady=(8, 0))
        self.api_key_var = tk.StringVar(value=self.cfg.get("api_key", ""))
        ctk.CTkEntry(parent, textvariable=self.api_key_var, show="*").grid(
            row=1, column=0, sticky="ew", padx=6, pady=(0, 6))

        # 代理（留空=直连，填写示例：http://127.0.0.1:7890）
        # 注意：程序内部会强制忽略系统代理 / 环境变量代理，避免被
        # Cherry Studio 等软件污染。要走代理只能靠这一栏。
        proxy_row = ctk.CTkFrame(parent, fg_color="transparent")
        proxy_row.grid(row=2, column=0, sticky="ew", padx=6, pady=4)
        proxy_row.grid_columnconfigure(0, weight=1)
        ctk.CTkLabel(
            proxy_row,
            text="代理（留空=直连；示例 http://127.0.0.1:7890）",
            anchor="w",
        ).grid(row=0, column=0, sticky="w")
        self.proxy_var = tk.StringVar(value=self.cfg.get("proxy_url", ""))
        ctk.CTkEntry(proxy_row, textvariable=self.proxy_var).grid(
            row=1, column=0, sticky="ew")

        # 输出目录
        out_row = ctk.CTkFrame(parent, fg_color="transparent")
        out_row.grid(row=3, column=0, sticky="ew", padx=6, pady=4)
        out_row.grid_columnconfigure(0, weight=1)
        ctk.CTkLabel(out_row, text="输出目录（下载目的地）", anchor="w").grid(
            row=0, column=0, sticky="w", columnspan=2)
        self.output_var = tk.StringVar(value=self.cfg.get("output_dir", ""))
        ctk.CTkEntry(out_row, textvariable=self.output_var).grid(
            row=1, column=0, sticky="ew")
        ctk.CTkButton(out_row, text="选择...", width=70,
                      command=self._choose_output_dir).grid(
                          row=1, column=1, padx=(6, 0))

        # 缓存目录（单/多张落地处）
        cache_row = ctk.CTkFrame(parent, fg_color="transparent")
        cache_row.grid(row=10, column=0, sticky="ew", padx=6, pady=4)
        cache_row.grid_columnconfigure(0, weight=1)
        ctk.CTkLabel(cache_row, text="缓存目录（单/多张临时落地，留空 = 程序目录/_cache）",
                     anchor="w").grid(row=0, column=0, sticky="w", columnspan=2)
        self.cache_var = tk.StringVar(value=self.cfg.get("cache_dir", ""))
        ctk.CTkEntry(cache_row, textvariable=self.cache_var).grid(
            row=1, column=0, sticky="ew")
        ctk.CTkButton(cache_row, text="选择...", width=70,
                      command=self._choose_cache_dir).grid(
                          row=1, column=1, padx=(6, 0))

        # 模型
        self._row_label_entry(parent, 4, "模型 ID",
                              tk.StringVar(value=self.cfg.get(
                                  "model", "nai-diffusion-4-5-full")),
                              attr="model_var")

        # 尺寸预设
        res_frame = ctk.CTkFrame(parent, fg_color="transparent")
        res_frame.grid(row=5, column=0, sticky="ew", padx=6, pady=4)
        res_frame.grid_columnconfigure(1, weight=1)
        ctk.CTkLabel(res_frame, text="分辨率").grid(row=0, column=0, padx=(0, 4))
        self.resolution_var = tk.StringVar(
            value=self.cfg.get("resolution_preset",
                               "Normal · Portrait 832×1216"))
        self.resolution_menu = ctk.CTkOptionMenu(
            res_frame, variable=self.resolution_var,
            values=RESOLUTION_LABELS,
            command=self._on_resolution_change,
        )
        self.resolution_menu.grid(row=0, column=1, sticky="ew")

        # 尺寸（自定义时启用）
        size_frame = ctk.CTkFrame(parent, fg_color="transparent")
        size_frame.grid(row=6, column=0, sticky="ew", padx=6, pady=4)
        size_frame.grid_columnconfigure((1, 3), weight=1)
        ctk.CTkLabel(size_frame, text="宽").grid(row=0, column=0, padx=(0, 4))
        self.width_var = tk.StringVar(value=str(self.cfg.get("width", 832)))
        self.width_entry = ctk.CTkEntry(
            size_frame, textvariable=self.width_var, width=80)
        self.width_entry.grid(row=0, column=1, sticky="w")
        ctk.CTkLabel(size_frame, text="高").grid(row=0, column=2, padx=(8, 4))
        self.height_var = tk.StringVar(value=str(self.cfg.get("height", 1216)))
        self.height_entry = ctk.CTkEntry(
            size_frame, textvariable=self.height_var, width=80)
        self.height_entry.grid(row=0, column=3, sticky="w")

        # 步数 / scale
        sc = ctk.CTkFrame(parent, fg_color="transparent")
        sc.grid(row=7, column=0, sticky="ew", padx=6, pady=4)
        sc.grid_columnconfigure((1, 3), weight=1)
        ctk.CTkLabel(sc, text="步数").grid(row=0, column=0, padx=(0, 4))
        self.steps_var = tk.StringVar(value=str(self.cfg.get("steps", 28)))
        ctk.CTkEntry(sc, textvariable=self.steps_var, width=80).grid(
            row=0, column=1, sticky="w")
        ctk.CTkLabel(sc, text="CFG").grid(row=0, column=2, padx=(8, 4))
        self.scale_var = tk.StringVar(value=str(self.cfg.get("scale", 5.0)))
        ctk.CTkEntry(sc, textvariable=self.scale_var, width=80).grid(
            row=0, column=3, sticky="w")

        # 采样器 / 噪声（自由输入，不限值列表）
        sf = ctk.CTkFrame(parent, fg_color="transparent")
        sf.grid(row=8, column=0, sticky="ew", padx=6, pady=4)
        sf.grid_columnconfigure((1, 3), weight=1)
        ctk.CTkLabel(sf, text="采样器").grid(row=0, column=0, padx=(0, 4))
        self.sampler_var = tk.StringVar(value=self.cfg.get(
            "sampler", "k_euler_ancestral"))
        ctk.CTkEntry(sf, textvariable=self.sampler_var).grid(
            row=0, column=1, sticky="ew")
        ctk.CTkLabel(sf, text="噪声").grid(row=0, column=2, padx=(8, 4))
        self.noise_var = tk.StringVar(value=self.cfg.get("noise_schedule", "karras"))
        ctk.CTkEntry(sf, textvariable=self.noise_var).grid(
            row=0, column=3, sticky="ew")

        # 种子
        seed_frame = ctk.CTkFrame(parent, fg_color="transparent")
        seed_frame.grid(row=9, column=0, sticky="ew", padx=6, pady=4)
        seed_frame.grid_columnconfigure(1, weight=1)
        self.fixed_seed_var = tk.BooleanVar(
            value=self.cfg.get("fixed_seed_enabled", False))
        ctk.CTkCheckBox(seed_frame, text="固定种子", variable=self.fixed_seed_var,
                        command=self._toggle_seed).grid(row=0, column=0, sticky="w")
        self.seed_var = tk.StringVar(value=str(self.cfg.get("fixed_seed", 0)))
        self.seed_entry = ctk.CTkEntry(seed_frame, textvariable=self.seed_var)
        self.seed_entry.grid(row=0, column=1, sticky="ew", padx=(8, 0))
        self._toggle_seed()

        # 高级数值（CFG Rescale / 自定义 ucPreset）
        adv1 = ctk.CTkFrame(parent, fg_color="transparent")
        adv1.grid(row=12, column=0, sticky="ew", padx=6, pady=4)
        adv1.grid_columnconfigure((1, 3), weight=1)
        ctk.CTkLabel(adv1, text="CFG Rescale").grid(row=0, column=0, padx=(0, 4))
        self.cfg_rescale_var = tk.StringVar(
            value=str(self.cfg.get("cfg_rescale", 0.0)))
        ctk.CTkEntry(adv1, textvariable=self.cfg_rescale_var, width=80).grid(
            row=0, column=1, sticky="w")
        ctk.CTkLabel(adv1, text="ucPreset").grid(row=0, column=2, padx=(8, 4))
        self.uc_preset_var = tk.StringVar(value=str(self.cfg.get("uc_preset", 0)))
        ctk.CTkEntry(adv1, textvariable=self.uc_preset_var, width=80).grid(
            row=0, column=3, sticky="w")

        # 高级开关（质量标签 / SMEA / Variety+ / Decrisper）
        adv2 = ctk.CTkFrame(parent, fg_color="transparent")
        adv2.grid(row=13, column=0, sticky="ew", padx=6, pady=4)
        self.quality_toggle_var = tk.BooleanVar(
            value=bool(self.cfg.get("quality_toggle", True)))
        ctk.CTkCheckBox(adv2, text="质量标签", variable=self.quality_toggle_var).grid(
            row=0, column=0, padx=(0, 8), sticky="w")
        self.auto_smea_var = tk.BooleanVar(
            value=bool(self.cfg.get("auto_smea", False)))
        ctk.CTkCheckBox(adv2, text="SMEA", variable=self.auto_smea_var).grid(
            row=0, column=1, padx=(0, 8), sticky="w")
        self.variety_var = tk.BooleanVar(
            value=bool(self.cfg.get("variety_plus", False)))
        ctk.CTkCheckBox(adv2, text="Variety+", variable=self.variety_var).grid(
            row=0, column=2, padx=(0, 8), sticky="w")
        self.decrisper_var = tk.BooleanVar(
            value=bool(self.cfg.get("decrisper", False)))
        ctk.CTkCheckBox(adv2, text="Decrisper", variable=self.decrisper_var).grid(
            row=0, column=3, padx=(0, 8), sticky="w")

        # 高级 JSON 覆盖（合并进 payload.parameters，可填任何字段）
        ctk.CTkLabel(parent, text="高级 JSON 覆盖（合并到 payload.parameters，留空忽略）",
                     anchor="w").grid(
            row=14, column=0, sticky="ew", padx=6, pady=(8, 2))
        self.overrides_text = ctk.CTkTextbox(parent, height=80, wrap="word")
        self.overrides_text.grid(row=15, column=0, sticky="ew", padx=6, pady=(0, 4))
        self.overrides_text.insert("1.0", self.cfg.get("overrides_json", ""))

        # 间隔/重试/冷却
        rt = ctk.CTkFrame(parent, fg_color="transparent")
        rt.grid(row=16, column=0, sticky="ew", padx=6, pady=4)
        rt.grid_columnconfigure((1, 3, 5), weight=1)
        ctk.CTkLabel(rt, text="间隔(s)").grid(row=0, column=0, padx=(0, 4))
        self.interval_var = tk.StringVar(value=str(
            self.cfg.get("request_interval", 1.5)))
        ctk.CTkEntry(rt, textvariable=self.interval_var, width=70).grid(
            row=0, column=1, sticky="w")
        ctk.CTkLabel(rt, text="单轮重试").grid(row=0, column=2, padx=(8, 4))
        self.retry_var = tk.StringVar(value=str(self.cfg.get("retry_per_round", 3)))
        ctk.CTkEntry(rt, textvariable=self.retry_var, width=70).grid(
            row=0, column=3, sticky="w")
        ctk.CTkLabel(rt, text="冷却(s)").grid(row=0, column=4, padx=(8, 4))
        self.cooldown_var = tk.StringVar(value=str(
            self.cfg.get("cooldown_seconds", 300)))
        ctk.CTkEntry(rt, textvariable=self.cooldown_var, width=70).grid(
            row=0, column=5, sticky="w")

    def _build_prompt_block(self, parent):
        # 分段标题 + 新增按钮
        ctk.CTkLabel(parent, text="正向提示词分段", anchor="w").grid(
            row=20, column=0, sticky="ew", padx=6, pady=(12, 2))

        add_bar = ctk.CTkFrame(parent, fg_color="transparent")
        add_bar.grid(row=21, column=0, sticky="ew", padx=6, pady=(0, 4))
        ctk.CTkButton(add_bar, text="+ 新增分段", width=110,
                      command=self._add_segment).pack(side="left")

        # 分段容器
        self.seg_container = ctk.CTkFrame(parent, fg_color="transparent")
        self.seg_container.grid(row=22, column=0, sticky="ew", padx=6, pady=2)
        self.seg_container.grid_columnconfigure(0, weight=1)

        for seg in self.cfg.get("prompt_segments", []):
            self._append_segment(seg.get("name", "未命名"),
                                 seg.get("content", ""),
                                 height=seg.get("height"))

        # 负向
        ctk.CTkLabel(parent, text="负向提示词", anchor="w").grid(
            row=23, column=0, sticky="ew", padx=6, pady=(12, 2))
        self.neg_textbox = ctk.CTkTextbox(parent, height=80, wrap="word")
        self.neg_textbox.grid(row=24, column=0, sticky="ew", padx=6, pady=(0, 8))
        self.neg_textbox.insert("1.0", self.cfg.get("negative_prompt", ""))

    # ---------------- 右侧 ----------------

    def _build_right(self, parent):
        right = ctk.CTkFrame(parent)
        right.grid(row=0, column=1, sticky="nsew")
        right.grid_columnconfigure(0, weight=1)
        right.grid_rowconfigure(0, weight=1)
        right.grid_rowconfigure(1, weight=0)
        right.grid_rowconfigure(2, weight=0)
        right.grid_rowconfigure(3, weight=0)

        # 预览区：左大图 + 右纵向缩略图列
        preview = ctk.CTkFrame(right)
        preview.grid(row=0, column=0, sticky="nsew", padx=6, pady=(6, 4))
        preview.grid_columnconfigure(0, weight=1)
        preview.grid_columnconfigure(1, weight=0)
        preview.grid_rowconfigure(0, weight=1)

        self.preview_label = tk.Label(
            preview, text="（暂无预览）", bd=0, highlightthickness=0,
            bg="#383838", fg="#ddd",
        )
        self.preview_label.grid(row=0, column=0, sticky="nsew", padx=(4, 4), pady=4)
        self.preview_label.bind("<Configure>", self._on_preview_resize)
        self.preview_label.bind("<Button-3>", self._on_preview_right_click)

        # 缩略图竖列（限定宽度，避免占太多空间）
        self.thumbs_frame = ctk.CTkScrollableFrame(
            preview, width=120, label_text="最近")
        self.thumbs_frame.grid(row=0, column=1, sticky="ns", padx=(0, 4), pady=4)

        # 进度
        prog_row = ctk.CTkFrame(right, fg_color="transparent")
        prog_row.grid(row=1, column=0, sticky="ew", padx=6, pady=(2, 2))
        prog_row.grid_columnconfigure(1, weight=1)
        self.progress_label = ctk.CTkLabel(prog_row, text="进度: 0 / 0", width=120)
        self.progress_label.grid(row=0, column=0, sticky="w", padx=(2, 8))
        self.progress_bar = ctk.CTkProgressBar(prog_row)
        self.progress_bar.grid(row=0, column=1, sticky="ew")
        self.progress_bar.set(0)

        # 日志
        ctk.CTkLabel(right, text="日志", anchor="w").grid(
            row=2, column=0, sticky="ew", padx=8, pady=(4, 0))
        self.log_text = ctk.CTkTextbox(right, wrap="word", height=160)
        self.log_text.grid(row=3, column=0, sticky="nsew", padx=8, pady=(0, 4))
        right.grid_rowconfigure(3, weight=0, minsize=160)

        # 底部操作栏（右下）
        bottom = ctk.CTkFrame(right, fg_color="transparent")
        bottom.grid(row=4, column=0, sticky="ew", padx=8, pady=(2, 8))
        bottom.grid_columnconfigure(0, weight=1)

        self.clear_cache_btn = ctk.CTkButton(
            bottom, text="清空缓存", width=90,
            fg_color="gray", hover_color="#888",
            command=self._on_clear_cache,
        )
        self.clear_cache_btn.grid(row=0, column=0, sticky="w", padx=(0, 6))

        self.download_btn = ctk.CTkButton(
            bottom, text="下载到输出", width=110,
            command=self._on_download,
        )
        self.download_btn.grid(row=0, column=1, padx=(0, 12))

        self.batch_btn = ctk.CTkButton(
            bottom, text="批量设置 ⚙", width=110,
            command=self._open_batch_settings,
        )
        self.batch_btn.grid(row=0, column=2, padx=(0, 6))

        self.pause_btn = ctk.CTkButton(
            bottom, text="暂停", width=80,
            command=self._on_pause, state="disabled",
        )
        self.pause_btn.grid(row=0, column=3, padx=(0, 6))

        self.stop_btn = ctk.CTkButton(
            bottom, text="停止", width=80,
            fg_color="#a23", hover_color="#c44",
            command=self._on_stop, state="disabled",
        )
        self.stop_btn.grid(row=0, column=4, padx=(0, 12))

        # 生成按钮组合：大主按钮 + 小下拉
        self.gen_main_btn = ctk.CTkButton(
            bottom, text="生成 (单张)", width=160, height=40,
            font=("Microsoft YaHei UI", 14, "bold"),
            command=self._on_generate,
        )
        self.gen_main_btn.grid(row=0, column=5)

        self.gen_menu_btn = ctk.CTkButton(
            bottom, text="▾", width=34, height=40,
            command=self._show_mode_menu,
        )
        self.gen_menu_btn.grid(row=0, column=6, padx=(2, 0))

    # ==================================================================
    # 辅助
    # ==================================================================

    def _row_label_entry(self, parent, row, label, var, attr=None):
        f = ctk.CTkFrame(parent, fg_color="transparent")
        f.grid(row=row, column=0, sticky="ew", padx=6, pady=4)
        f.grid_columnconfigure(1, weight=1)
        ctk.CTkLabel(f, text=label).grid(row=0, column=0, padx=(0, 4))
        ctk.CTkEntry(f, textvariable=var).grid(row=0, column=1, sticky="ew")
        if attr:
            setattr(self, attr, var)

    def _toggle_seed(self):
        if self.fixed_seed_var.get():
            self.seed_entry.configure(state="normal")
        else:
            self.seed_entry.configure(state="disabled")

    def _choose_output_dir(self):
        d = filedialog.askdirectory(title="选择输出目录")
        if d:
            self.output_var.set(d)

    def _on_resolution_change(self, label: str):
        # 选到分组标题：恢复回上次有效的标签
        if label in RESOLUTION_HEADER_LABELS:
            for n, w, h in RESOLUTION_PRESETS:
                if w == int(self.width_var.get() or 0) and h == int(self.height_var.get() or 0):
                    self.resolution_var.set(n)
                    return
            self.resolution_var.set("Custom (自定义)")
            return
        # 选到具体预设：填入宽高、锁定输入框
        for n, w, h in RESOLUTION_PRESETS:
            if n == label and w is not None:
                self.width_var.set(str(w))
                self.height_var.set(str(h))
                break
        self._apply_resolution_state()

    def _apply_resolution_state(self):
        # Custom 时解锁宽高，其他预设禁用
        is_custom = (self.resolution_var.get() == "Custom (自定义)")
        state = "normal" if is_custom else "disabled"
        try:
            self.width_entry.configure(state=state)
            self.height_entry.configure(state=state)
        except Exception:
            pass

    def _choose_cache_dir(self):
        d = filedialog.askdirectory(title="选择缓存目录")
        if d:
            self.cache_var.set(d)
            self._ensure_cache_dir()

    def _resolve_cache_dir(self) -> Path:
        s = self.cache_var.get().strip()
        if s:
            return Path(s)
        from app_paths import cache_dir_default
        return cache_dir_default()

    def _ensure_cache_dir(self):
        try:
            self._resolve_cache_dir().mkdir(parents=True, exist_ok=True)
        except Exception as e:
            self._log_queue.put(f"创建缓存目录失败：{e}")

    # ==================================================================
    # 分段管理
    # ==================================================================

    def _append_segment(self, name: str, content: str,
                        height: int | None = None):
        row = SegmentRow(
            self.seg_container, name=name, content=content,
            on_remove=self._remove_segment,
            on_move_up=self._move_up,
            on_move_down=self._move_down,
            on_rename=self._on_segment_renamed,
            height=height,
        )
        self.segment_rows.append(row)
        self._refresh_layout()
        # 如果撤销追踪已上线，把新行接进来
        if not self._suppress_change_tracking:
            self._wire_segment_row(row)
            self._on_state_change()

    def _add_segment(self):
        idx = len(self.segment_rows) + 1
        self._append_segment(f"段{idx}", "")

    def _remove_segment(self, row: SegmentRow):
        if len(self.segment_rows) <= 1:
            messagebox.showinfo("提示", "至少保留一个分段")
            return
        if row in self.segment_rows:
            self.segment_rows.remove(row)
            row.destroy()
            self._refresh_layout()
            self._on_state_change()

    def _move_up(self, row: SegmentRow):
        i = self.segment_rows.index(row)
        if i > 0:
            self.segment_rows[i - 1], self.segment_rows[i] = (
                self.segment_rows[i], self.segment_rows[i - 1])
            self._refresh_layout()
            self._on_state_change()

    def _move_down(self, row: SegmentRow):
        i = self.segment_rows.index(row)
        if i < len(self.segment_rows) - 1:
            self.segment_rows[i + 1], self.segment_rows[i] = (
                self.segment_rows[i], self.segment_rows[i + 1])
            self._refresh_layout()
            self._on_state_change()

    def _on_segment_renamed(self):
        self._refresh_layout()
        self._on_state_change()

    def _refresh_layout(self):
        for r in self.segment_rows:
            r.grid_forget()
        for i, r in enumerate(self.segment_rows):
            r.grid(row=i, column=0, sticky="ew", pady=3)

    def _segments_snapshot(self) -> list[Segment]:
        return [Segment(name=r.name, content=r.content) for r in self.segment_rows]

    # ==================================================================
    # 生成模式 + 操作
    # ==================================================================

    def _show_mode_menu(self):
        menu = tk.Menu(self, tearoff=0)
        for key, label in GEN_MODES:
            menu.add_command(
                label=("● " if key == self._gen_mode else "  ") + label,
                command=lambda k=key: self._set_gen_mode(k),
            )
        if self._gen_mode == "multi":
            menu.add_separator()
            menu.add_command(label=f"多张数量：{self._multi_count} (修改)",
                             command=self._set_multi_count)
            mode_label = ("一次请求出 N 张（按张扣点，最多 4）"
                          if self._multi_parallel
                          else "逐张循环 N 次（不扣点，可循环上百次）")
            menu.add_command(
                label=f"方式：{mode_label}  → 切换",
                command=self._toggle_multi_parallel,
            )
            dest_label = ("直接落输出目录（不丢图）"
                          if self._multi_to_output
                          else "落缓存目录（最多保留 20 张）")
            menu.add_command(
                label=f"落地：{dest_label}  → 切换",
                command=self._toggle_multi_to_output,
            )
        x = self.gen_menu_btn.winfo_rootx()
        y = self.gen_menu_btn.winfo_rooty() + self.gen_menu_btn.winfo_height()
        try:
            menu.tk_popup(x, y)
        finally:
            menu.grab_release()

    def _set_gen_mode(self, mode: str):
        self._gen_mode = mode
        self._refresh_gen_button()
        self._on_state_change()

    def _set_multi_count(self):
        hint = "（并发模式上限 4）" if self._multi_parallel else "（逐张可填很大，例如 100）"
        dlg = ctk.CTkInputDialog(
            text=f"输入要生成的张数{hint}\n当前 {self._multi_count}：",
            title="多张数量",
        )
        v = dlg.get_input()
        if v is None:
            return
        try:
            n = int(v.strip())
            if n < 1:
                raise ValueError
        except ValueError:
            messagebox.showerror("错误", "请输入正整数")
            return
        if self._multi_parallel and n > 4:
            messagebox.showerror("错误", "并发模式单次最多 4 张")
            return
        self._multi_count = n
        self._refresh_gen_button()
        self._on_state_change()

    def _toggle_multi_parallel(self):
        new_val = not self._multi_parallel
        if new_val and self._multi_count > 4:
            self._multi_count = 4
            self._log_queue.put("并发模式上限 4 张，已自动调整张数为 4")
        self._multi_parallel = new_val
        self._refresh_gen_button()
        tag = "并发" if self._multi_parallel else "逐张"
        self._log_queue.put(f"多张方式切换为：{tag}")
        self._on_state_change()

    def _toggle_multi_to_output(self):
        self._multi_to_output = not self._multi_to_output
        self._refresh_gen_button()
        tag = "输出目录" if self._multi_to_output else "缓存目录"
        self._log_queue.put(f"多张落地切换为：{tag}")
        self._on_state_change()

    def _refresh_gen_button(self):
        if self._gen_mode == "multi":
            tag = "并发" if self._multi_parallel else "逐张"
            dest = "→输出" if self._multi_to_output else "→缓存"
            self.gen_main_btn.configure(
                text=f"生成 (多张 ×{self._multi_count} · {tag} {dest})")
        elif self._gen_mode == "batch":
            self.gen_main_btn.configure(text="生成 (批量替换)")
        else:
            self.gen_main_btn.configure(text="生成 (单张)")

    def _open_batch_settings(self):
        segments = self._segments_snapshot()
        # 批量内容独立于左边 tag 组，永远只用 self._batch_content
        BatchSettingsDialog(
            self, segments=segments,
            current_seg_name=self._batch_seg_name,
            current_content=self._batch_content,
            current_repeat=self._batch_repeat,
            current_resume=self._batch_resume,
            on_save=self._save_batch_settings,
        )

    def _save_batch_settings(self, seg_name: str, content: str,
                              repeat: int, resume: bool):
        self._batch_seg_name = seg_name
        self._batch_content = content
        self._batch_repeat = max(1, int(repeat or 1))
        self._batch_resume = bool(resume)
        self._log_queue.put(
            f"已保存批量设置：段=[{seg_name}]，"
            f"项数={content.count(SEPARATOR) + 1}，每项 ×{self._batch_repeat}"
            + ("，续跑：开" if self._batch_resume else "，续跑：关"))
        self._on_state_change()

    def _on_generate(self):
        try:
            task = self._collect_task()
        except ValueError as e:
            messagebox.showerror("参数错误", str(e))
            return

        if task.mode == "batch":
            # 批量模式必须有设置
            if not self._batch_content.strip():
                if messagebox.askyesno(
                    "需要批量设置",
                    "尚未设置批量替换的变量段和内容，现在去设置？",
                ):
                    self._open_batch_settings()
                return
            # 重复次数 >1 时禁用固定种子
            if self._batch_repeat > 1 and bool(self.fixed_seed_var.get()):
                messagebox.showerror(
                    "参数错误",
                    "每个变量重复次数 >1 时，必须关闭“固定种子”，"
                    "否则同 prompt+同 seed 会被 NAI 判为重复请求。",
                )
                return
            # 把批量段内容应用到任务
            applied = []
            for s in task.segments:
                if s.name == self._batch_seg_name:
                    applied.append(Segment(name=s.name, content=self._batch_content))
                else:
                    applied.append(s)
            task.segments = applied
            task.batch_segment_name = self._batch_seg_name
            task.batch_repeat = self._batch_repeat

        self.log_text.delete("1.0", "end")
        self._set_running_state(True)
        self._save_to_config()

        if task.mode == "batch":
            # 批量模式打开独立进度窗口；不污染主预览池
            self._close_batch_window()
            self._batch_window = BatchProgressWindow(
                self, on_stop=self._on_stop,
                on_close=self._on_batch_window_closed)
        elif task.mode == "multi" and task.multi_to_output:
            # 多张直输输出：也用独立进度窗，避免缩略图池上限丢图
            self._close_batch_window()
            self._batch_window = BatchProgressWindow(
                self, on_stop=self._on_stop,
                on_close=self._on_batch_window_closed)

        self.runner.start(task)

    def _batch_window_alive(self) -> bool:
        """批量进度窗是否仍存活（未被销毁）。"""
        win = self._batch_window
        if win is None:
            return False
        try:
            return bool(win.winfo_exists())
        except Exception:
            return False

    def _close_batch_window(self):
        """销毁并清空批量进度窗引用（创建新窗前调用）。"""
        win = self._batch_window
        self._batch_window = None
        if win is not None:
            try:
                win.destroy()
            except Exception:
                pass

    def _on_batch_window_closed(self):
        """进度窗被用户手动关闭时的回调：仅清引用，不再 destroy。"""
        self._batch_window = None

    def _on_pause(self):
        if self.pause_btn.cget("text") == "暂停":
            self.runner.pause()
            self.pause_btn.configure(text="恢复")
        else:
            self.runner.resume()
            self.pause_btn.configure(text="暂停")

    def _on_stop(self):
        if messagebox.askyesno("确认", "确定要停止吗？"):
            self.runner.stop()

    def _set_running_state(self, running: bool):
        if running:
            self.gen_main_btn.configure(state="disabled")
            self.gen_menu_btn.configure(state="disabled")
            self.batch_btn.configure(state="disabled")
            self.pause_btn.configure(state="normal", text="暂停")
            self.stop_btn.configure(state="normal")
        else:
            self.gen_main_btn.configure(state="normal")
            self.gen_menu_btn.configure(state="normal")
            self.batch_btn.configure(state="normal")
            self.pause_btn.configure(state="disabled", text="暂停")
            self.stop_btn.configure(state="disabled")

    def _collect_task(self) -> GenTask:
        try:
            width = int(self.width_var.get() or 832)
            height = int(self.height_var.get() or 1216)
            steps = int(self.steps_var.get() or 28)
            scale = float(self.scale_var.get() or 5.0)
            interval = float(self.interval_var.get() or 0)
            retry = int(self.retry_var.get() or 3)
            cooldown = int(self.cooldown_var.get() or 300)
            seed = int(self.seed_var.get() or 0)
            cfg_rescale = float(self.cfg_rescale_var.get() or 0.0)
            uc_preset = int(self.uc_preset_var.get() or 0)
        except ValueError as e:
            raise ValueError(f"数字参数解析失败：{e}")

        api_key = self.api_key_var.get().strip()
        out_dir = self.output_var.get().strip()
        if not api_key:
            raise ValueError("API Key 不能为空")
        if not out_dir:
            raise ValueError("输出目录不能为空")

        # 组装 overrides：复选框 + 用户 JSON
        overrides: dict = {"ucPreset": uc_preset}
        if self.variety_var.get():
            # Variety+ 在 NAI 面板对应 skip_cfg_above_sigma=19
            overrides["skip_cfg_above_sigma"] = 19
        if self.decrisper_var.get():
            overrides["dynamic_thresholding"] = True

        json_text = self.overrides_text.get("1.0", "end").strip()
        if json_text:
            try:
                user_overrides = json.loads(json_text)
                if not isinstance(user_overrides, dict):
                    raise ValueError("JSON 顶层必须是对象 {}")
                overrides.update(user_overrides)
            except Exception as e:
                raise ValueError(f"高级 JSON 解析失败：{e}")

        return GenTask(
            api_key=api_key,
            output_dir=out_dir,
            cache_dir=str(self._resolve_cache_dir()),
            segments=self._segments_snapshot(),
            negative_prompt=self.neg_textbox.get("1.0", "end").rstrip("\n"),
            model=self.model_var.get().strip() or "nai-diffusion-4-5-full",
            width=width, height=height, steps=steps, scale=scale,
            sampler=self.sampler_var.get().strip() or "k_euler_ancestral",
            noise_schedule=self.noise_var.get().strip() or "karras",
            fixed_seed_enabled=bool(self.fixed_seed_var.get()),
            fixed_seed=seed,
            request_interval=interval,
            retry_per_round=retry,
            cooldown_seconds=cooldown,
            mode=self._gen_mode,
            multi_count=self._multi_count,
            multi_parallel=self._multi_parallel,
            multi_to_output=self._multi_to_output,
            batch_segment_name=self._batch_seg_name,
            batch_repeat=self._batch_repeat,
            batch_resume=self._batch_resume,
            cfg_rescale=cfg_rescale,
            quality_toggle=bool(self.quality_toggle_var.get()),
            auto_smea=bool(self.auto_smea_var.get()),
            extra_overrides=overrides,
            proxy_url=self.proxy_var.get().strip(),
        )

    # ==================================================================
    # 预览
    # ==================================================================

    def _on_preview_resize(self, _evt=None):
        # 防抖：连续 resize 期间只在停下来后 120ms 渲染一次
        if self._main_image_path is None:
            return
        if self._main_resize_after is not None:
            try:
                self.after_cancel(self._main_resize_after)
            except Exception:
                pass
        self._main_resize_after = self.after(120, self._resize_now)

    def _resize_now(self):
        self._main_resize_after = None
        if self._main_image_path is None:
            return
        w = self.preview_label.winfo_width()
        h = self.preview_label.winfo_height()
        # ±2px 阈值去抖：抑制窗口拖动产生的微小尺寸波动
        ow, oh = self._last_preview_size
        if abs(w - ow) <= 2 and abs(h - oh) <= 2:
            return
        self._last_preview_size = (w, h)
        self._render_main_image(self._main_image_path)

    def _render_main_image(self, path: str):
        try:
            img = Image.open(path).convert("RGB")
        except Exception:
            self.preview_label.configure(text="（图片加载失败）", image="")
            return

        self._main_image_path = path
        w = max(self.preview_label.winfo_width(), 100)
        h = max(self.preview_label.winfo_height(), 100)
        iw, ih = img.size
        ratio = min(w / iw, h / ih, 1.0)
        nw, nh = max(1, int(iw * ratio)), max(1, int(ih * ratio))
        if (nw, nh) != img.size:
            img = img.resize((nw, nh), Image.LANCZOS)
        ph = ImageTk.PhotoImage(img)
        self._main_image = ph
        self.preview_label.configure(image=ph, text="")

    def _add_thumbnail(self, path: str):
        # 容量满 → 删最老的（包括磁盘文件）
        if len(self._thumbs) >= THUMB_LIMIT:
            old = self._thumbs.pop()  # 最老的在末尾
            self._destroy_thumb(old)
            self._delete_cache_file(old["path"])

        try:
            img = Image.open(path).convert("RGB")
            img.thumbnail(THUMB_SIZE)
            ph = ImageTk.PhotoImage(img)
        except Exception:
            return

        # 用原生 tk Frame + Label 容器：避开 CTk Canvas 重绘开销
        holder = tk.Frame(
            self.thumbs_frame, bg="#383838", bd=0, highlightthickness=0,
            width=110, height=110,
        )
        holder.pack_propagate(False)
        before = self._thumbs[0]["holder"] if self._thumbs else None
        holder.pack(pady=2, before=before)

        item: dict = {
            "path": path, "image": ph, "holder": holder,
            "selected": False, "downloaded": False,
        }

        btn = tk.Label(
            holder, image=ph, bd=0, highlightthickness=0,
            bg="#383838", cursor="hand2",
        )
        btn.place(x=3, y=3, width=104, height=104)
        btn.bind("<Button-1>", lambda e, it=item: self._on_thumb_click(e, it))
        btn.bind("<Double-Button-1>", lambda _e, p=path: self._open_externally(p))
        btn.bind("<Button-3>", lambda e, it=item: self._on_thumb_right_click(e, it))
        item["btn"] = btn

        # 已下载角标（左上）
        badge = tk.Label(
            holder, text="✓", bg="#2a7", fg="white",
            font=("Microsoft YaHei UI", 9, "bold"),
            bd=0, highlightthickness=0, padx=3, pady=0,
        )
        item["badge"] = badge

        # 勾选框（右下，hover 显示）
        check = tk.Label(
            holder, text="☐", bg="#555", fg="white",
            font=("Microsoft YaHei UI", 11, "bold"),
            bd=0, highlightthickness=0, padx=2, pady=0,
            cursor="hand2",
        )
        item["check"] = check
        check.bind("<Button-1>", lambda _e, it=item: self._toggle_thumb(it))

        for w in (holder, btn):
            w.bind("<Enter>", lambda _e, it=item: self._show_check(it, True),
                   add="+")
            w.bind("<Leave>", lambda _e, it=item: self._show_check(it, False),
                   add="+")

        self._thumbs.insert(0, item)
        self._update_thumb_visual(item)
        self._render_main_image(path)
        self._refresh_action_buttons()

    def _on_thumb_click(self, event, item: dict):
        # Ctrl+Click 切换勾选；否则切换主图
        if event.state & 0x0004:
            self._toggle_thumb(item)
        else:
            self._render_main_image(item["path"])

    def _on_thumb_right_click(self, event, item: dict):
        self._show_image_menu(event, item["path"])

    def _on_preview_right_click(self, event):
        if self._main_image_path:
            self._show_image_menu(event, self._main_image_path)

    def _show_image_menu(self, event, path: str):
        menu = tk.Menu(self, tearoff=0)
        menu.add_command(
            label="查看图片信息",
            command=lambda p=path: ImageInfoWindow(self, p),
        )
        menu.add_command(
            label="外部程序打开",
            command=lambda p=path: self._open_externally(p),
        )
        menu.add_command(
            label="复制文件路径",
            command=lambda p=path: self._copy_to_clipboard(p),
        )
        try:
            menu.tk_popup(event.x_root, event.y_root)
        finally:
            menu.grab_release()

    def _copy_to_clipboard(self, s: str):
        try:
            self.clipboard_clear()
            self.clipboard_append(s)
        except Exception:
            pass

    def _toggle_thumb(self, item: dict):
        item["selected"] = not item["selected"]
        self._update_thumb_visual(item)
        self._refresh_action_buttons()

    def _show_check(self, item: dict, show: bool):
        # 已选中时常显，未选中时仅 hover 显示
        if item.get("_destroyed"):
            return
        if show or item["selected"]:
            try:
                item["check"].place(relx=1.0, rely=1.0, x=-4, y=-4,
                                    anchor="se", width=20, height=20)
            except Exception:
                pass
        else:
            try:
                item["check"].place_forget()
            except Exception:
                pass

    def _update_thumb_visual(self, item: dict):
        item["check"].configure(text="☑" if item["selected"] else "☐")
        if item["downloaded"]:
            try:
                item["badge"].place(x=4, y=4, width=18, height=18)
            except Exception:
                pass
        else:
            try:
                item["badge"].place_forget()
            except Exception:
                pass
        self._show_check(item, False)

    def _destroy_thumb(self, item: dict):
        item["_destroyed"] = True
        try:
            item["holder"].destroy()
        except Exception:
            pass

    def _delete_cache_file(self, path: str):
        try:
            cache_dir = self._resolve_cache_dir().resolve()
            p = Path(path).resolve()
            if cache_dir in p.parents:
                p.unlink(missing_ok=True)
        except Exception:
            pass

    def _open_externally(self, path: str):
        try:
            if sys.platform.startswith("win"):
                os.startfile(path)
            elif sys.platform == "darwin":
                subprocess.Popen(["open", path])
            else:
                subprocess.Popen(["xdg-open", path])
        except Exception as e:
            messagebox.showerror("打开失败", str(e))

    # ==================================================================
    # 缓存：下载 / 清空 / 状态
    # ==================================================================

    def _refresh_action_buttons(self):
        has_any = bool(self._thumbs)
        try:
            self.download_btn.configure(
                state="normal" if has_any else "disabled")
            self.clear_cache_btn.configure(
                state="normal" if has_any else "disabled")
        except AttributeError:
            pass

    def _selected_items(self) -> list[dict]:
        return [it for it in self._thumbs if it["selected"]]

    def _has_undownloaded(self) -> bool:
        return any(not it["downloaded"] for it in self._thumbs)

    def _on_download(self):
        if not self._thumbs:
            return
        out_dir = self.output_var.get().strip()
        if not out_dir:
            messagebox.showerror("错误", "请先配置输出目录")
            return
        try:
            Path(out_dir).mkdir(parents=True, exist_ok=True)
        except Exception as e:
            messagebox.showerror("错误", f"输出目录不可用：{e}")
            return

        targets = self._selected_items()
        if not targets:
            # 用当前主图对应的项；找不到就报错
            cur_path = self._main_image_path
            cur_item = next(
                (it for it in self._thumbs if it["path"] == cur_path), None)
            if cur_item is None:
                messagebox.showinfo("提示", "请先勾选缩略图，或在缩略图中选中一张")
                return
            targets = [cur_item]

        ok, fail = 0, 0
        for it in targets:
            try:
                src = Path(it["path"])
                dst = Path(out_dir) / src.name
                # 同名极小概率冲突，加后缀
                if dst.exists():
                    dst = dst.with_stem(dst.stem + "_dup")
                shutil.copy2(src, dst)
                it["downloaded"] = True
                self._update_thumb_visual(it)
                ok += 1
            except Exception as e:
                self._log_queue.put(f"下载失败 {it['path']}：{e}")
                fail += 1

        msg = f"已下载 {ok} 张到：{out_dir}"
        if fail:
            msg += f"（失败 {fail}）"
        self._log_queue.put(msg)

    def _on_clear_cache(self):
        if not self._thumbs:
            return
        warn = ""
        if self._has_undownloaded():
            warn = "\n\n注意：存在未下载的图片，清空后将丢失。"
        if not messagebox.askyesno("确认清空", f"将删除全部缓存图片。{warn}"):
            return
        for it in list(self._thumbs):
            self._delete_cache_file(it["path"])
            self._destroy_thumb(it)
        self._thumbs.clear()
        self._main_image = None
        self._main_image_path = None
        try:
            self.preview_label.configure(image="", text="（暂无预览）")
        except Exception:
            pass
        self._refresh_action_buttons()

    # ==================================================================
    # 队列轮询
    # ==================================================================

    def _poll_queues(self):
        # 日志：批量插入，最后只 see 一次
        lines: list[str] = []
        try:
            while True:
                lines.append(self._log_queue.get_nowait())
        except queue.Empty:
            pass
        if lines:
            self.log_text.insert("end", "\n".join(lines) + "\n")
            self.log_text.see("end")

        try:
            cur, total = None, None
            while True:
                cur, total = self._progress_queue.get_nowait()
        except queue.Empty:
            pass
        if cur is not None:
            self.progress_label.configure(text=f"进度: {cur} / {total}")
            self.progress_bar.set(cur / total if total > 0 else 0)
            if self._batch_window_alive():
                self._batch_window.update_progress(cur, total)

        try:
            while True:
                path = self._image_queue.get_nowait()
                if self._batch_window_alive():
                    self._batch_window.update_image(path)
                else:
                    self._add_thumbnail(path)
        except queue.Empty:
            pass

        try:
            while True:
                ok, msg = self._done_queue.get_nowait()
                self._set_running_state(False)
                self.log_text.insert("end", f"\n=== {msg} ===\n")
                self.log_text.see("end")
                if self._batch_window_alive():
                    self._batch_window.mark_done(msg)
        except queue.Empty:
            pass

        self.after(200, self._poll_queues)

    # ==================================================================
    # 配置保存
    # ==================================================================

    def _wire_change_tracking(self):
        """把所有用户可编辑控件接入自动保存 + 撤销追踪。"""
        var_attrs = [
            "api_key_var", "output_var", "cache_var", "model_var",
            "resolution_var", "width_var", "height_var", "steps_var",
            "scale_var", "sampler_var", "noise_var",
            "proxy_var",
            "fixed_seed_var", "seed_var",
            "interval_var", "retry_var", "cooldown_var",
            "cfg_rescale_var", "uc_preset_var",
            "quality_toggle_var", "auto_smea_var",
            "variety_var", "decrisper_var",
        ]
        for attr in var_attrs:
            v = getattr(self, attr, None)
            if v is not None:
                v.trace_add("write", lambda *_: self._on_state_change())

        for tb in (self.overrides_text, self.neg_textbox):
            tb.bind("<<Modified>>", self._on_textbox_modified, add="+")
            try:
                tb.edit_modified(False)
            except Exception:
                pass

        # 分段子控件
        for r in self.segment_rows:
            self._wire_segment_row(r)

        # 全局 Ctrl+Z
        self.bind_all("<Control-z>", self._on_undo)
        self.bind_all("<Control-Z>", self._on_undo)

    def _wire_segment_row(self, row: SegmentRow):
        try:
            row.name_var.trace_add(
                "write", lambda *_: self._on_state_change())
            row.textbox.bind(
                "<<Modified>>", self._on_textbox_modified, add="+")
            row.textbox.edit_modified(False)
        except Exception:
            pass

    def _on_textbox_modified(self, evt):
        try:
            evt.widget.edit_modified(False)
        except Exception:
            pass
        self._on_state_change()

    def _on_state_change(self):
        if self._suppress_change_tracking:
            return
        # 推入撤销栈（栈顶是“最近一次稳定状态”）
        try:
            snap = self._snapshot_state()
        except Exception:
            return
        if not self._undo_stack or self._undo_stack[-1] != snap:
            self._undo_stack.append(snap)
        # 防抖自动保存
        if self._save_after is not None:
            try:
                self.after_cancel(self._save_after)
            except Exception:
                pass
        self._save_after = self.after(600, self._auto_save)

    def _auto_save(self):
        self._save_after = None
        self._save_to_config()

    def _snapshot_state(self) -> dict:
        return {
            "api_key": self.api_key_var.get(),
            "output_dir": self.output_var.get(),
            "cache_dir": self.cache_var.get(),
            "proxy_url": self.proxy_var.get(),
            "model": self.model_var.get(),
            "resolution_preset": self.resolution_var.get(),
            "width": self.width_var.get(),
            "height": self.height_var.get(),
            "steps": self.steps_var.get(),
            "scale": self.scale_var.get(),
            "sampler": self.sampler_var.get(),
            "noise_schedule": self.noise_var.get(),
            "fixed_seed_enabled": bool(self.fixed_seed_var.get()),
            "fixed_seed": self.seed_var.get(),
            "request_interval": self.interval_var.get(),
            "retry_per_round": self.retry_var.get(),
            "cooldown_seconds": self.cooldown_var.get(),
            "cfg_rescale": self.cfg_rescale_var.get(),
            "uc_preset": self.uc_preset_var.get(),
            "quality_toggle": bool(self.quality_toggle_var.get()),
            "auto_smea": bool(self.auto_smea_var.get()),
            "variety_plus": bool(self.variety_var.get()),
            "decrisper": bool(self.decrisper_var.get()),
            "overrides_json": self.overrides_text.get("1.0", "end").rstrip("\n"),
            "negative_prompt": self.neg_textbox.get("1.0", "end").rstrip("\n"),
            "prompt_segments": [
                {"name": r.name, "content": r.content,
                 "height": r.textbox_height}
                for r in self.segment_rows
            ],
            "batch_segment_name": self._batch_seg_name,
            "batch_content": self._batch_content,
            "batch_repeat": self._batch_repeat,
            "batch_resume": self._batch_resume,
            "gen_mode": self._gen_mode,
            "multi_count": self._multi_count,
            "multi_parallel": self._multi_parallel,
            "multi_to_output": self._multi_to_output,
        }

    def _restore_state(self, snap: dict):
        self._suppress_change_tracking = True
        try:
            self.api_key_var.set(snap.get("api_key", ""))
            self.output_var.set(snap.get("output_dir", ""))
            self.cache_var.set(snap.get("cache_dir", ""))
            self.proxy_var.set(snap.get("proxy_url", ""))
            self.model_var.set(snap.get("model", "nai-diffusion-4-5-full"))
            self.resolution_var.set(
                snap.get("resolution_preset", "Custom (自定义)"))
            self.width_var.set(str(snap.get("width", "832")))
            self.height_var.set(str(snap.get("height", "1216")))
            self.steps_var.set(str(snap.get("steps", "28")))
            self.scale_var.set(str(snap.get("scale", "5.0")))
            self.sampler_var.set(snap.get("sampler", "k_euler_ancestral"))
            self.noise_var.set(snap.get("noise_schedule", "karras"))
            self.fixed_seed_var.set(bool(snap.get("fixed_seed_enabled", False)))
            self.seed_var.set(str(snap.get("fixed_seed", "0")))
            self.interval_var.set(str(snap.get("request_interval", "1.5")))
            self.retry_var.set(str(snap.get("retry_per_round", "3")))
            self.cooldown_var.set(str(snap.get("cooldown_seconds", "300")))
            self.cfg_rescale_var.set(str(snap.get("cfg_rescale", "0.0")))
            self.uc_preset_var.set(str(snap.get("uc_preset", "0")))
            self.quality_toggle_var.set(bool(snap.get("quality_toggle", True)))
            self.auto_smea_var.set(bool(snap.get("auto_smea", False)))
            self.variety_var.set(bool(snap.get("variety_plus", False)))
            self.decrisper_var.set(bool(snap.get("decrisper", False)))

            self._set_textbox(self.overrides_text,
                              snap.get("overrides_json", ""))
            self._set_textbox(self.neg_textbox,
                              snap.get("negative_prompt", ""))

            # 分段：直接重建
            for r in list(self.segment_rows):
                r.destroy()
            self.segment_rows.clear()
            for seg in snap.get("prompt_segments", []):
                self._append_segment(
                    seg.get("name", "未命名"), seg.get("content", ""),
                    height=seg.get("height"))
            for r in self.segment_rows:
                self._wire_segment_row(r)

            self._batch_seg_name = snap.get("batch_segment_name", "画师")
            self._batch_content = snap.get("batch_content", "")
            self._batch_repeat = int(snap.get("batch_repeat", 1) or 1)
            self._batch_resume = bool(snap.get("batch_resume", True))
            self._gen_mode = snap.get("gen_mode", "single")
            self._multi_count = int(snap.get("multi_count", 4))
            self._multi_parallel = bool(snap.get("multi_parallel", False))
            self._multi_to_output = bool(snap.get("multi_to_output", False))
            self._toggle_seed()
            self._apply_resolution_state()
            self._refresh_gen_button()
        finally:
            self._suppress_change_tracking = False

    @staticmethod
    def _set_textbox(tb, text: str):
        try:
            tb.delete("1.0", "end")
            if text:
                tb.insert("1.0", text)
            tb.edit_modified(False)
        except Exception:
            pass

    def _on_undo(self, _evt=None):
        # 至少要有“当前状态 + 上一状态”两份才能撤销
        if len(self._undo_stack) < 2:
            return "break"
        # 弹出当前状态，恢复到上一份
        self._undo_stack.pop()
        prev = self._undo_stack[-1]
        self._restore_state(prev)
        # 恢复后立即落盘，跟“动了就保存”保持一致
        self._save_to_config()
        return "break"

    def _save_to_config(self):
        try:
            seg_list = [
                {"name": r.name, "content": r.content,
                 "height": r.textbox_height}
                for r in self.segment_rows
            ]
            cfg = dict(self.cfg)
            cfg.update({
                "api_key": self.api_key_var.get().strip(),
                "output_dir": self.output_var.get().strip(),
                "cache_dir": self.cache_var.get().strip(),
                "proxy_url": self.proxy_var.get().strip(),
                "model": self.model_var.get().strip() or "nai-diffusion-4-5-full",
                "resolution_preset": self.resolution_var.get(),
                "width": int(self.width_var.get() or 832),
                "height": int(self.height_var.get() or 1216),
                "steps": int(self.steps_var.get() or 28),
                "scale": float(self.scale_var.get() or 5.0),
                "sampler": self.sampler_var.get(),
                "noise_schedule": self.noise_var.get(),
                "fixed_seed_enabled": bool(self.fixed_seed_var.get()),
                "fixed_seed": int(self.seed_var.get() or 0),
                "request_interval": float(self.interval_var.get() or 0),
                "retry_per_round": int(self.retry_var.get() or 3),
                "cooldown_seconds": int(self.cooldown_var.get() or 300),
                "negative_prompt": self.neg_textbox.get("1.0", "end").rstrip("\n"),
                "prompt_segments": seg_list,
                "batch_segment_name": self._batch_seg_name,
                "batch_content": self._batch_content,
                "batch_repeat": self._batch_repeat,
                "batch_resume": self._batch_resume,
                "gen_mode": self._gen_mode,
                "multi_count": self._multi_count,
                "multi_parallel": self._multi_parallel,
                "multi_to_output": self._multi_to_output,
                "cfg_rescale": float(self.cfg_rescale_var.get() or 0.0),
                "uc_preset": int(self.uc_preset_var.get() or 0),
                "quality_toggle": bool(self.quality_toggle_var.get()),
                "auto_smea": bool(self.auto_smea_var.get()),
                "variety_plus": bool(self.variety_var.get()),
                "decrisper": bool(self.decrisper_var.get()),
                "overrides_json": self.overrides_text.get("1.0", "end").rstrip("\n"),
            })
            self.cfg = cfg
            save_config(cfg)
        except Exception:
            pass

    def _on_close(self):
        if self._has_undownloaded():
            ans = messagebox.askyesnocancel(
                "确认退出",
                "缓存中存在未下载的图片，退出会全部清除。\n"
                "是 = 仍然退出（清空缓存）\n"
                "否 = 取消退出",
            )
            if not ans:
                return
        self._save_to_config()
        if self.runner.is_running():
            self.runner.stop()
        # 清理缓存目录中本会话生成的图（按当前 thumbs 列表）
        for it in list(self._thumbs):
            self._delete_cache_file(it["path"])
        try:
            if self._batch_window is not None:
                self._batch_window.destroy()
        except Exception:
            pass
        self.destroy()


def main():
    app = App()
    app.mainloop()


if __name__ == "__main__":
    main()
