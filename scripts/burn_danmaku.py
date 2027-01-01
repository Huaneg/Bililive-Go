#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""burn_danmaku.py —— 一体化弹幕烧录（MP4 + .danmaku.jsonl → 带弹幕的 MP4）

全程不产生 ASS：
    1) Pillow 把弹幕渲染成 2fps 的透明图层视频（qtrle，带 alpha）
    2) ffmpeg 把图层 overlay 到原视频上，用 NVENC 硬件编码

用法：
    python scripts/burn_danmaku.py 视频.mp4
    python scripts/burn_danmaku.py 视频.mp4 -o 输出.mp4 --cq 20 --max-sec 60
    python scripts/burn_danmaku.py            # 不带参数 → 打开图形界面
"""
import os
import re
import sys
import json
import time
import shutil
import argparse
import subprocess

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

CONFIG_FILE = os.path.join(HERE, ".burn_danmaku_config.json")

FFMPEG_CANDS = [
    os.path.join(HERE, "..", "tools", "win", "ffmpeg.exe"),
    r"C:\Users\huaneg\Downloads\bililive-windows-amd64\ffmpeg.exe",
    r"C:\Users\huaneg\Downloads\dandanplay-x64_17.2.0\dandanplay-x64\ffmpeg\ffmpeg.exe",
    r"C:\ffmpeg\bin\ffmpeg.exe",
    os.path.join(os.environ.get("LOCALAPPDATA", ""), "Microsoft", "WinGet", "Links", "ffmpeg.exe"),
    "ffmpeg",
]

PRESETS = {
    "标准推荐": {"size": 48, "lines": 12, "opacity": 50, "radius": 14, "cq": 22},
    "紧凑小字": {"size": 36, "lines": 16, "opacity": 45, "radius": 10, "cq": 22},
    "大字清晰": {"size": 56, "lines": 8, "opacity": 60, "radius": 16, "cq": 20},
    "通透微底": {"size": 46, "lines": 12, "opacity": 25, "radius": 12, "cq": 22},
}

SAMPLE_DANMAKU = [
    {"user": "夜空中最亮的星", "text": "主播这波操作太细节了！牛啊牛啊 👍"},
    {"user": "原神启动", "text": "前面的别走，快来看神仙打架 🤣"},
    {"user": "可乐加冰", "text": "这弹幕排版和抖音一模一样 ❤️"},
    {"user": "猫猫拳警告", "text": "哈哈哈哈哈哈哈哈嗝"},
    {"user": "巡林小分队", "text": "前排合影留念~ 记得一键三连 👋"},
]


def find_exe(cands):
    for p in cands:
        if os.path.isfile(p):
            return p
        w = shutil.which(p)
        if w:
            return w
    return None


def probe_video(ffmpeg, path):
    """→ (宽, 高, 时长秒)。优先用 ffprobe，没有就从 ffmpeg 的 stderr 里扒。"""
    ffprobe = find_exe([
        r"C:\Users\huaneg\Downloads\dandanplay-x64_17.2.0\dandanplay-x64\ffmpeg\ffprobe.exe",
        os.path.join(os.path.dirname(ffmpeg), "ffprobe.exe"),
        "ffprobe", "ffprobe.exe",
    ])
    if ffprobe:
        cmd = [ffprobe, "-v", "error", "-select_streams", "v:0",
               "-show_entries", "stream=width,height:format=duration",
               "-of", "json", path]
        try:
            out = subprocess.run(cmd, capture_output=True, text=True,
                                 encoding="utf-8", errors="replace").stdout
            info = json.loads(out)
            st = info["streams"][0]
            return int(st["width"]), int(st["height"]), \
                float(info.get("format", {}).get("duration") or 0)
        except Exception:
            pass

    out = subprocess.run([ffmpeg, "-hide_banner", "-i", path],
                         capture_output=True, text=True,
                         encoding="utf-8", errors="replace").stderr
    m = re.search(r"Video:.*?[ ,](\d{2,5})x(\d{2,5})[ ,\[]", out)
    d = re.search(r"Duration: (\d+):(\d+):(\d+(?:\.\d+)?)", out)
    if not m:
        return 0, 0, 0.0
    dur = (int(d.group(1)) * 3600 + int(d.group(2)) * 60 + float(d.group(3))) if d else 0.0
    return int(m.group(1)), int(m.group(2)), dur


def nano_tag(s):
    return re.sub(r"[\\/:*?\"<>|]", "_", s)


def find_jsonl(mp4_path):
    """在视频旁边找配套的 .danmaku.jsonl。"""
    folder = os.path.dirname(os.path.abspath(mp4_path))
    base = os.path.splitext(os.path.basename(mp4_path))[0]
    norm = lambda s: re.sub(r"^\[[^\]]*\]", "", s).replace(".danmaku", "").strip().lower()
    target = norm(base)

    if not os.path.isdir(folder):
        return None

    cands = [f for f in os.listdir(folder) if f.lower().endswith(".danmaku.jsonl")]
    if not cands:
        return None
    exact = [f for f in cands if norm(f[:-len(".danmaku.jsonl")]) == target]
    if exact:
        return os.path.join(folder, exact[0])
    m = re.search(r"\d{6}-\d{6}", base)
    if m:
        hit = [f for f in cands if m.group(0) in f]
        if len(hit) == 1:
            return os.path.join(folder, hit[0])
    if len(cands) == 1:
        return os.path.join(folder, cands[0])
    return None


def available_encoders(ffmpeg):
    try:
        out = subprocess.run([ffmpeg, "-hide_banner", "-encoders"],
                             capture_output=True, text=True, encoding="utf-8",
                             errors="replace").stdout
        return out
    except Exception:
        return ""


def pick_encoder(ffmpeg, pref="hevc"):
    enc = available_encoders(ffmpeg)
    order = ([("hevc_nvenc", "nv"), ("h264_nvenc", "nv")]
             if pref == "hevc" else
             [("h264_nvenc", "nv"), ("hevc_nvenc", "nv")])
    order += [("hevc_qsv", "qsv"), ("h264_qsv", "qsv"),
              ("hevc_amf", "amf"), ("h264_amf", "amf"),
              ("libx265", "sw"), ("libx264", "sw")]
    for name, kind in order:
        if re.search(rf"\b{name}\b", enc):
            return name, kind
    return "libx264", "sw"


def encoder_args(name, kind, cq, preset="p5"):
    if kind == "nv":
        return ["-c:v", name, "-preset", preset, "-rc", "vbr", "-cq", str(cq),
                "-b:v", "0", "-pix_fmt", "yuv420p"]
    if kind == "qsv":
        return ["-c:v", name, "-global_quality", str(cq), "-pix_fmt", "nv12"]
    if kind == "amf":
        return ["-c:v", name, "-quality", "balanced", "-qp_i", str(cq),
                "-qp_p", str(cq), "-pix_fmt", "yuv420p"]
    return ["-c:v", name, "-preset", "veryfast", "-crf", str(cq), "-pix_fmt", "yuv420p"]


def call_progress(on_progress, pct, phase="运行中", speed="-", eta="-"):
    if not on_progress:
        return
    try:
        on_progress(pct, phase, speed, eta)
    except TypeError:
        try:
            on_progress(pct)
        except Exception:
            pass


def burn(mp4, jsonl, out_path, opts, log=print, on_progress=None, should_stop=None):
    """主流程。返回 (成功, 消息)"""
    ffmpeg = opts.ffmpeg or find_exe(FFMPEG_CANDS)
    if not ffmpeg:
        return False, "找不到 ffmpeg，请用 --ffmpeg 指定路径"

    if not os.path.isfile(mp4):
        return False, f"视频不存在: {mp4}"
    if not os.path.isfile(jsonl):
        return False, f"弹幕文件不存在: {jsonl}"

    W, H, dur = probe_video(ffmpeg, mp4)
    if not W or not H:
        return False, "读不出视频分辨率"
    total_dur = min(dur, opts.max_sec) if opts.max_sec else dur
    log(f"视频 {W}×{H}  {dur/60:.1f} 分钟" +
        (f"，本次只处理前 {opts.max_sec/60:.1f} 分钟" if opts.max_sec else ""))

    enc_name, enc_kind = pick_encoder(ffmpeg, opts.codec)
    log(f"编码器 {enc_name}（{enc_kind}）")

    tmp_dir = opts.tmp or os.path.join(os.path.dirname(os.path.abspath(out_path)), "_dmk_tmp")
    os.makedirs(tmp_dir, exist_ok=True)
    layer_video = os.path.join(tmp_dir, "layer.mov")

    # ---- 1. 渲染图层 ----
    from danmaku_layer import LayerRenderer, load
    items = load(jsonl, opts.max_sec, opts.keep_tags)
    log(f"弹幕 {len(items)} 条")

    class O:  # 图层参数
        pass
    o = O()
    o.width, o.height = W, H
    o.font_size = opts.font_size
    o.font_file = None
    o.emoji_font = None
    o.line_gap = opts.line_gap
    o.lines = opts.lines
    o.tick_ms = opts.tick_ms
    o.box_pad = opts.box_pad
    o.box_pad_y = opts.box_pad_y
    o.margin_h = opts.margin_h
    o.margin_v = opts.margin_v
    o.bg_opacity = opts.bg_opacity
    o.box_radius = getattr(opts, "box_radius", 10)
    if getattr(opts, "user_color", None):
        import danmaku_layer as _dl
        c = opts.user_color
        _dl.UA_COLOR = tuple(int(c[i:i + 2], 16) for i in (0, 2, 4))

    r = LayerRenderer(o)
    t0 = time.time()
    last_log = [0.0]

    def layer_cb(done, total):
        pct = done / total if total else 1.0
        now = time.time()
        el = max(1e-6, now - t0)
        eta = el / pct - el if pct > 0.01 else 0
        speed_str = f"{done / el:.0f} fps" if el > 0 else "-"
        eta_str = f"{eta:.0f}s" if done < total else "0s"
        call_progress(on_progress, pct * 38.0, "渲染弹幕图层", speed_str, eta_str)
        if now - last_log[0] > 8 or done >= total:
            last_log[0] = now
            log(f"  渲染图层 {done}/{total} 帧（{pct*100:.0f}%）"
                + (f"  已用 {el:.0f}s  预计还要 {eta_str}" if done < total else
                   f"  用时 {el:.0f}s"))

    log("渲染图层…")
    n = r.render(items, None, opts.tick_ms / 1000.0, layer_video, ffmpeg,
                 on_progress=layer_cb, should_stop=should_stop)
    if should_stop and should_stop():
        return False, "已取消"
    log(f"图层 {n} 帧  {os.path.getsize(layer_video)/1024/1024:.0f} MB")

    # ---- 2. overlay + 编码 ----
    cmd = [ffmpeg, "-hide_banner", "-loglevel", "error", "-y",
           "-i", mp4, "-i", layer_video,
           "-filter_complex", "[0:v][1:v]overlay=eof_action=pass:format=auto",
           "-progress", "pipe:1", "-nostats"]
    cmd += encoder_args(enc_name, enc_kind, opts.cq, opts.preset)
    cmd += ["-c:a", "copy", "-movflags", "+faststart"]
    if opts.max_sec:
        cmd += ["-t", str(opts.max_sec)]
    cmd += [out_path]

    log("开始编码…（这一步是显卡在跑，进度条会走得比较快）")
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            text=True, encoding="utf-8", errors="replace", bufsize=1)
    t0 = time.time()
    last_log = [0.0]
    try:
        for line in proc.stdout:
            if should_stop and should_stop():
                proc.kill()
                return False, "已取消"
            if line.startswith("out_time_ms="):
                try:
                    sec = int(line.split("=")[1]) / 1_000_000
                except ValueError:
                    continue
                now = time.time()
                el = max(1e-6, now - t0)
                speed_str = f"{sec / el:.1f}x" if el > 0 else "-"
                eta = (total_dur - sec) / max(1e-6, sec / el) if (sec > 0 and total_dur > sec) else 0
                eta_str = f"{eta:.0f}s" if eta < 60 else f"{eta/60:.1f}m"
                if total_dur:
                    call_progress(on_progress, 38.0 + min(61.0, sec / total_dur * 62.0),
                                  "NVENC 硬件压制", speed_str, eta_str)
                if now - last_log[0] > 10:
                    last_log[0] = now
                    log(f"  编码 {sec/60:.1f}/{total_dur/60:.1f} 分钟  "
                        f"{speed_str}  预计还要 {eta_str}")
    finally:
        proc.wait()

    if proc.returncode != 0:
        err = (proc.stderr.read() or "")[-500:] if proc.stderr else ""
        return False, f"编码失败:\n{err}"

    call_progress(on_progress, 100.0, "已完成", "-", "0s")
    if not opts.keep_tmp:
        shutil.rmtree(tmp_dir, ignore_errors=True)
    log(f"完成 → {out_path}")
    return True, "成功"


def load_gui_config():
    """读取上次保存的 GUI 配置"""
    default_cfg = {
        "size": 48,
        "lines": 12,
        "opacity": 50,
        "radius": 14,
        "cq": 22,
        "codec": "hevc",
        "test_mode": False,
        "test_sec": "仅烧前 30 秒"
    }
    if os.path.isfile(CONFIG_FILE):
        try:
            with open(CONFIG_FILE, "r", encoding="utf-8") as f:
                saved = json.load(f)
                default_cfg.update(saved)
        except Exception:
            pass
    return default_cfg


def save_gui_config(cfg):
    """保存当前 GUI 配置"""
    try:
        with open(CONFIG_FILE, "w", encoding="utf-8") as f:
            json.dump(cfg, f, ensure_ascii=False, indent=2)
    except Exception:
        pass


def build_parser():
    ap = argparse.ArgumentParser(description="MP4 + danmaku.jsonl → 带弹幕的 MP4")
    ap.add_argument("video", nargs="?", help="输入 MP4（不带参数则开图形界面）")
    ap.add_argument("-o", "--output", help="输出路径")
    ap.add_argument("--jsonl", help="弹幕文件（默认自动找）")
    ap.add_argument("--ffmpeg", help="ffmpeg 路径")
    ap.add_argument("--tmp", help="临时目录")
    ap.add_argument("--keep-tmp", action="store_true")
    ap.add_argument("--codec", default="hevc", choices=["hevc", "h264"])
    ap.add_argument("--cq", type=int, default=22, help="质量（越小越好，默认 22）")
    ap.add_argument("--preset", default="p5", help="NVENC 预设 p1~p7")
    ap.add_argument("--font-size", type=int, default=48)
    ap.add_argument("--line-gap", type=int, default=16)
    ap.add_argument("--lines", type=int, default=12)
    ap.add_argument("--tick-ms", type=int, default=500)
    ap.add_argument("--box-pad", type=int, default=8)
    ap.add_argument("--box-pad-y", type=int, default=2)
    ap.add_argument("--margin-h", type=int, default=48)
    ap.add_argument("--margin-v", type=int, default=64)
    ap.add_argument("--bg-opacity", type=int, default=50)
    ap.add_argument("--box-radius", type=int, default=10)
    ap.add_argument("--user-color", default=None, help="用户名颜色 RRGGBB（默认 9CD7E0）")
    ap.add_argument("--max-sec", type=float, default=0)
    ap.add_argument("--keep-tags", action="store_true")
    return ap


def main():
    ap = build_parser()
    args = ap.parse_args()
    if not args.video:
        try:
            return main_gui()
        except Exception:
            import traceback
            err = traceback.format_exc()
            try:
                import tkinter.messagebox as mb, tkinter as tk
                r = tk.Tk(); r.withdraw()
                mb.showerror("弹幕烧录 启动失败", err[-2000:])
                r.destroy()
            except Exception:
                pass
            print(err)
            return 1

    jsonl = args.jsonl or find_jsonl(args.video)
    if not jsonl:
        sys.exit("找不到配套的 .danmaku.jsonl，请用 --jsonl 指定")
    print(f"弹幕文件: {os.path.basename(jsonl)}")

    out = args.output or os.path.splitext(args.video)[0] + "_弹幕版.mp4"
    ok, msg = burn(args.video, jsonl, out, args, log=print)
    print(msg)
    return 0 if ok else 1


# ---------------------------------------------------------------- 自适应画中画实时排版引擎
class LivePreviewRenderer:
    """画中画实时排版合成引擎（完全自适应横竖屏长宽比，复用 LayerRenderer 保证100%还原）"""
    def __init__(self, max_w=504, max_h=340):
        self.max_w = max_w
        self.max_h = max_h
        # 默认抖音常见竖屏 1080×1920
        self.W = 1080
        self.H = 1920
        self.bg_frame = None
        self.sample_items = SAMPLE_DANMAKU

    def set_video_specs(self, W, H):
        if W and H:
            self.W = int(W)
            self.H = int(H)

    def set_bg_frame(self, pil_img):
        self.bg_frame = pil_img

    def set_samples_from_jsonl(self, jsonl_path):
        if not jsonl_path or not os.path.isfile(jsonl_path):
            self.sample_items = SAMPLE_DANMAKU
            return
        from danmaku_layer import convert_tags
        items = []
        try:
            with open(jsonl_path, "r", encoding="utf-8", errors="replace") as f:
                for line in f:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        row = json.loads(line)
                        if row.get("kind") == "danmaku":
                            u = (row.get("user") or "匿名").strip()
                            raw_t = (row.get("text") or "").strip()
                            t = convert_tags(raw_t)
                            if t:
                                items.append({"user": u, "text": t})
                            if len(items) >= 16:
                                break
                    except Exception:
                        pass
        except Exception:
            pass
        self.sample_items = items if items else SAMPLE_DANMAKU

    def render(self, font_size, lines, bg_opacity, box_radius):
        from PIL import Image, ImageDraw
        from danmaku_layer import LayerRenderer
        from types import SimpleNamespace

        W, H = self.W, self.H

        # 底图准备（原画分辨率）
        if self.bg_frame:
            if self.bg_frame.size != (W, H):
                bg = self.bg_frame.resize((W, H), Image.BILINEAR).convert("RGBA")
            else:
                bg = self.bg_frame.copy().convert("RGBA")
        else:
            bg = Image.new("RGBA", (W, H), (18, 24, 38, 255))
            d0 = ImageDraw.Draw(bg)
            step = 60 if H > W else 40
            for y in range(0, H, step):
                d0.line([(0, y), (W, y)], fill=(28, 36, 54, 255), width=2)
            lbl = "1088×1920 竖屏待载入" if H > W else "1920×1080 横屏待载入"
            d0.text((W // 2 - 160, H // 2 - 20), lbl, fill=(60, 75, 105, 255))

        # 使用 danmaku_layer 真实的 LayerRenderer 在真实 (W, H) 上排版
        o = SimpleNamespace()
        o.width = W
        o.height = H
        o.font_size = font_size
        o.line_gap = 16
        o.lines = lines
        o.tick_ms = 500
        o.box_pad = 8
        o.box_pad_y = 2
        o.margin_h = 48
        o.margin_v = 64
        o.bg_opacity = bg_opacity
        o.box_radius = box_radius
        o.font_file = None
        o.emoji_font = None

        r = LayerRenderer(o)

        # 真实合成透明弹幕层 (W, H)
        layer_canvas = Image.new("RGBA", (W, H), (0, 0, 0, 0))
        visible = self.sample_items[-lines:]
        for i, it in enumerate(list(reversed(visible))):
            y = H - o.margin_v - i * r.line_h
            tile_img = r.tile(it)
            layer_canvas.alpha_composite(tile_img, (o.margin_h - r.pad, y - r.box_top))

        # 压入底图
        full_frame = Image.alpha_composite(bg, layer_canvas)

        # 按照真实长宽比等比缩小，自适应视口
        aspect = W / float(H)
        if aspect > (self.max_w / float(self.max_h)):
            tw = self.max_w
            th = max(1, int(round(self.max_w / aspect)))
        else:
            th = self.max_h
            tw = max(1, int(round(self.max_h * aspect)))

        final_img = full_frame.resize((tw, th), Image.LANCZOS)
        return final_img.convert("RGB"), tw, th


def main_gui():
    import queue
    import threading
    try:
        import customtkinter as ctk
        from PIL import Image
    except ImportError:
        import tkinter.messagebox as mb, tkinter as tk
        r = tk.Tk(); r.withdraw()
        mb.showerror("缺少依赖", "界面需要 customtkinter 和 Pillow：\n\npip install customtkinter pillow")
        return 1
    from tkinter import filedialog

    # ---------------- 现代轻量配色 ----------------
    BG = "#F1F5F9"           # 页面浅灰蓝
    CARD = "#FFFFFF"         # 卡片白
    BORDER = "#E2E8F0"       # 边框浅灰
    TEXT = "#0F172A"         # 主文字深灰
    MUTED = "#64748B"        # 次要文字
    ACCENT = "#2563EB"       # 主题蓝
    ACCENT_H = "#1D4ED8"     # 悬停蓝
    OKC = "#059669"          # 成功绿
    AMBER = "#D97706"        # 警告/试烧橙
    ERRC = "#DC2626"         # 失败红
    FAM = "Microsoft YaHei UI"

    ctk.set_appearance_mode("light")
    ctk.set_default_color_theme("blue")

    def F(size, bold=False):
        return ctk.CTkFont(family=FAM, size=size, weight="bold" if bold else "normal")

    cfg = load_gui_config()

    root = ctk.CTk(fg_color=BG)
    root.title("一体化弹幕烧录工作台")
    root.geometry("1100x720")
    root.minsize(1040, 680)

    # 左右双栏 Grid 分配（左 5 : 右 7）
    root.grid_columnconfigure(0, weight=5, minsize=480)
    root.grid_columnconfigure(1, weight=7, minsize=520)
    root.grid_rowconfigure(1, weight=1)

    q = queue.Queue()
    stop_flag = threading.Event()
    preview_engine = LivePreviewRenderer(max_w=504, max_h=340)
    state = {
        "current_video": None,
        "current_jsonl": None,
        "out_path": None,
        "debounce_id": None,
        "preview_img": None
    }

    # ---------------- 顶部标题与硬件加速探测 ----------------
    head = ctk.CTkFrame(root, fg_color="transparent")
    head.grid(row=0, column=0, columnspan=2, sticky="ew", padx=24, pady=(16, 10))
    head.grid_columnconfigure(1, weight=1)

    title_box = ctk.CTkFrame(head, fg_color="transparent")
    title_box.grid(row=0, column=0, sticky="w")

    icon_lbl = ctk.CTkLabel(title_box, text="DM", width=36, height=36, corner_radius=10,
                            fg_color=ACCENT, text_color="#FFFFFF", font=F(14, True))
    icon_lbl.pack(side="left", padx=(0, 10))

    t_text = ctk.CTkFrame(title_box, fg_color="transparent")
    t_text.pack(side="left")
    t_row = ctk.CTkFrame(t_text, fg_color="transparent")
    t_row.pack(anchor="w")
    ctk.CTkLabel(t_row, text="一体化弹幕烧录工作台", font=F(18, True), text_color=TEXT).pack(side="left")
    v_tag = ctk.CTkLabel(t_row, text="v2.0", font=F(11), text_color=ACCENT,
                         fg_color="#EFF6FF", corner_radius=6, height=20, padx=6)
    v_tag.pack(side="left", padx=(8, 0))
    ctk.CTkLabel(t_text, text="零 ASS 预渲染图层 + NVENC 硬件压制", font=F(12), text_color=MUTED).pack(anchor="w")

    ff_cand = find_exe(FFMPEG_CANDS)
    enc_all = available_encoders(ff_cand) if ff_cand else ""
    if "hevc_nvenc" in enc_all or "h264_nvenc" in enc_all:
        hw_text = "⚡ NVIDIA NVENC (hevc_nvenc) 硬件加速就绪"
        hw_fg = "#ECFDF5"
        hw_border = "#A7F3D0"
        hw_color = OKC
    elif "qsv" in enc_all or "amf" in enc_all:
        hw_text = "⚡ Intel QSV / AMD 硬件加速就绪"
        hw_fg = "#ECFDF5"
        hw_border = "#A7F3D0"
        hw_color = OKC
    else:
        hw_text = "⚠️ 软解编码模式 (CPU libx264/libx265)"
        hw_fg = "#FEF3C7"
        hw_border = "#FDE68A"
        hw_color = AMBER

    hw_box = ctk.CTkFrame(head, fg_color=hw_fg, border_width=1, border_color=hw_border, corner_radius=20, height=32)
    hw_box.grid(row=0, column=1, sticky="e")
    ctk.CTkLabel(hw_box, text=hw_text, font=F(12, True), text_color=hw_color, padx=14, pady=4).pack()

    # ---------------- 左栏：控制与参数输入 ----------------
    left_scroll = ctk.CTkScrollableFrame(root, fg_color="transparent")
    left_scroll.grid(row=1, column=0, sticky="nsew", padx=(24, 12), pady=(0, 16))
    left_scroll.grid_columnconfigure(0, weight=1)

    # 1. 视频与伴侣弹幕选择卡片
    c1 = ctk.CTkFrame(left_scroll, fg_color=CARD, border_width=1, border_color=BORDER, corner_radius=12)
    c1.pack(fill="x", pady=(0, 12))
    c1.grid_columnconfigure(1, weight=1)

    c1_head = ctk.CTkFrame(c1, fg_color="transparent")
    c1_head.grid(row=0, column=0, columnspan=2, sticky="ew", padx=16, pady=(12, 6))
    ctk.CTkLabel(c1_head, text="① 视频与伴侣弹幕", font=F(13, True), text_color=TEXT).pack(side="left")
    media_spec_lbl = ctk.CTkLabel(c1_head, text="", font=F(11), text_color=MUTED)
    media_spec_lbl.pack(side="right")

    path_var = ctk.StringVar()
    manual_jsonl_var = ctk.StringVar()

    def pick_video():
        p = filedialog.askopenfilename(
            title="选择录播视频",
            filetypes=[("视频文件", "*.mp4 *.mkv *.flv *.ts"), ("所有文件", "*.*")])
        if p:
            path_var.set(p.strip('\"'))

    def pick_manual_jsonl():
        p = filedialog.askopenfilename(
            title="选择弹幕文件",
            filetypes=[("弹幕文件", "*.danmaku.jsonl *.jsonl"), ("所有文件", "*.*")])
        if p:
            manual_jsonl_var.set(p.strip('\"'))
            refresh_matched_info()

    btn_pick_v = ctk.CTkButton(c1, text="选择视频…", width=90, height=32, corner_radius=8,
                               font=F(12), fg_color=ACCENT, hover_color=ACCENT_H,
                               command=pick_video)
    btn_pick_v.grid(row=1, column=0, sticky="w", padx=(16, 8), pady=(0, 8))

    entry_video = ctk.CTkEntry(c1, textvariable=path_var, height=32, corner_radius=8,
                               font=F(12), border_color=BORDER, placeholder_text="支持点击浏览或粘贴路径")
    entry_video.grid(row=1, column=1, sticky="ew", padx=(0, 16), pady=(0, 8))

    # 弹幕文件状态行
    dmk_box = ctk.CTkFrame(c1, fg_color="#F8FAFC", corner_radius=8, height=34)
    dmk_box.grid(row=2, column=0, columnspan=2, sticky="ew", padx=16, pady=(0, 12))
    dmk_box.grid_columnconfigure(0, weight=1)

    dmk_status_lbl = ctk.CTkLabel(dmk_box, text="请先选择录播视频，将自动匹配同目录 .danmaku.jsonl",
                                  font=F(11), text_color=MUTED, anchor="w")
    dmk_status_lbl.grid(row=0, column=0, sticky="w", padx=10, pady=6)

    btn_manual_dmk = ctk.CTkButton(dmk_box, text="重选弹幕…", width=76, height=22, corner_radius=6,
                                   font=F(10), fg_color="#EEF2FF", text_color=ACCENT, hover_color="#DBEAFE",
                                   command=pick_manual_jsonl)

    # 2. 视觉排版与预设卡片
    c2 = ctk.CTkFrame(left_scroll, fg_color=CARD, border_width=1, border_color=BORDER, corner_radius=12)
    c2.pack(fill="x", pady=(0, 12))
    c2.grid_columnconfigure(0, weight=1)

    c2_head = ctk.CTkFrame(c2, fg_color="transparent")
    c2_head.pack(fill="x", padx=16, pady=(12, 6))
    ctk.CTkLabel(c2_head, text="② 弹幕视觉排版", font=F(13, True), text_color=TEXT).pack(side="left")
    ctk.CTkLabel(c2_head, text="实时联动右侧画中画", font=F(11), text_color=MUTED).pack(side="right")

    preset_frame = ctk.CTkFrame(c2, fg_color="transparent")
    preset_frame.pack(fill="x", padx=16, pady=(0, 8))
    for i in range(4):
        preset_frame.grid_columnconfigure(i, weight=1)

    sliders = {}

    def schedule_preview():
        if state["debounce_id"]:
            root.after_cancel(state["debounce_id"])
        state["debounce_id"] = root.after(100, trigger_render_preview)

    def trigger_render_preview():
        state["debounce_id"] = None
        s_val = int(sliders["size"][0].get())
        l_val = int(sliders["lines"][0].get())
        o_val = int(sliders["opacity"][0].get())
        r_val = int(sliders["radius"][0].get())

        pil_img, tw, th = preview_engine.render(s_val, l_val, o_val, r_val)
        ctk_img = ctk.CTkImage(light_image=pil_img, size=(tw, th))
        state["preview_img"] = ctk_img
        preview_lbl.configure(image=ctk_img)

    def apply_preset(name):
        p = PRESETS.get(name)
        if not p:
            return
        for k in ["size", "lines", "opacity", "radius"]:
            sl, var, unit = sliders[k]
            sl.set(p[k])
            var.set(f"{p[k]} {unit}".strip())
        schedule_preview()
        log(f"已应用预设风格: 【{name}】")

    for idx, (p_name, _) in enumerate(PRESETS.items()):
        btn_p = ctk.CTkButton(preset_frame, text=p_name, height=26, corner_radius=6, font=F(11),
                              fg_color="#F1F5F9", text_color=TEXT, hover_color="#E2E8F0",
                              command=lambda n=p_name: apply_preset(n))
        btn_p.grid(row=0, column=idx, padx=3, sticky="ew")

    slider_wrap = ctk.CTkFrame(c2, fg_color="transparent")
    slider_wrap.pack(fill="x", padx=16, pady=(0, 12))
    slider_wrap.grid_columnconfigure(0, weight=1)

    def create_slider(key, label, lo, hi, init_val, unit=""):
        wrap = ctk.CTkFrame(slider_wrap, fg_color="transparent")
        wrap.pack(fill="x", pady=4)
        wrap.grid_columnconfigure(0, weight=1)

        val_var = ctk.StringVar(value=f"{init_val} {unit}".strip())
        ctk.CTkLabel(wrap, text=label, font=F(12), text_color=MUTED).grid(row=0, column=0, sticky="w")
        ctk.CTkLabel(wrap, textvariable=val_var, font=F(12, True), text_color=TEXT).grid(row=0, column=1, sticky="e")

        def on_slide(v):
            val_int = int(round(v))
            val_var.set(f"{val_int} {unit}".strip())
            schedule_preview()

        sl = ctk.CTkSlider(wrap, from_=lo, to=hi, number_of_steps=hi - lo, height=14,
                           progress_color=ACCENT, button_color=ACCENT,
                           fg_color="#E2E8F0", command=on_slide)
        sl.set(init_val)
        sl.grid(row=1, column=0, columnspan=2, sticky="ew", pady=(4, 0))
        sliders[key] = (sl, val_var, unit)

    create_slider("size", "弹幕字号", 28, 72, cfg.get("size", 48), "px")
    create_slider("lines", "底部堆叠行数", 4, 20, cfg.get("lines", 12), "行")
    create_slider("opacity", "背景不透明度", 0, 100, cfg.get("opacity", 50), "%")
    create_slider("radius", "气泡圆角半径", 0, 32, cfg.get("radius", 14), "px")

    # 3. 编码与试烧卡片
    c3 = ctk.CTkFrame(left_scroll, fg_color=CARD, border_width=1, border_color=BORDER, corner_radius=12)
    c3.pack(fill="x", pady=(0, 12))
    c3.grid_columnconfigure(1, weight=1)

    ctk.CTkLabel(c3, text="③ 编码与试烧验证", font=F(13, True), text_color=TEXT).grid(
        row=0, column=0, columnspan=2, sticky="w", padx=16, pady=(12, 6))

    enc_row = ctk.CTkFrame(c3, fg_color="transparent")
    enc_row.grid(row=1, column=0, columnspan=2, sticky="ew", padx=16, pady=(0, 8))
    enc_row.grid_columnconfigure(0, weight=1)
    enc_row.grid_columnconfigure(1, weight=1)

    ctk.CTkLabel(enc_row, text="视频编码器", font=F(11), text_color=MUTED).grid(row=0, column=0, sticky="w")
    codec_var = ctk.StringVar(value="HEVC (NVENC加速 · 推荐)" if cfg.get("codec") == "hevc" else "H.264 (NVENC加速)")
    codec_menu = ctk.CTkOptionMenu(enc_row, values=["HEVC (NVENC加速 · 推荐)", "H.264 (NVENC加速)"],
                                   variable=codec_var, height=28, corner_radius=6, font=F(11),
                                   fg_color="#EFF6FF", text_color=ACCENT, button_color="#DBEAFE")
    codec_menu.grid(row=1, column=0, sticky="ew", padx=(0, 6), pady=(2, 0))

    ctk.CTkLabel(enc_row, text="画质 CQ（16高~30低）", font=F(11), text_color=MUTED).grid(row=0, column=1, sticky="w", padx=(6, 0))
    cq_val_var = ctk.StringVar(value=str(cfg.get("cq", 22)))
    cq_slider = ctk.CTkSlider(enc_row, from_=16, to=30, number_of_steps=14, height=14,
                              progress_color=ACCENT, button_color=ACCENT,
                              command=lambda v: cq_val_var.set(str(int(round(v)))))
    cq_slider.set(cfg.get("cq", 22))
    cq_slider.grid(row=1, column=1, sticky="ew", padx=(6, 0), pady=(2, 0))

    test_bar = ctk.CTkFrame(c3, fg_color="#FEF3C7", corner_radius=8, height=36)
    test_bar.grid(row=2, column=0, columnspan=2, sticky="ew", padx=16, pady=(4, 8))
    test_bar.grid_columnconfigure(0, weight=1)

    test_mode_var = ctk.BooleanVar(value=cfg.get("test_mode", False))
    chk_test = ctk.CTkCheckBox(test_bar, text="极速试烧模式（调样式神器）", variable=test_mode_var,
                               font=F(11, True), text_color=AMBER,
                               checkbox_width=18, checkbox_height=18, corner_radius=4,
                               fg_color=AMBER, hover_color="#B45309")
    chk_test.grid(row=0, column=0, sticky="w", padx=10, pady=8)

    test_sec_var = ctk.StringVar(value=cfg.get("test_sec", "仅烧前 30 秒"))
    test_sec_menu = ctk.CTkOptionMenu(test_bar, values=["仅烧前 30 秒", "仅烧前 1 分钟", "仅烧前 3 分钟"],
                                      variable=test_sec_var, width=110, height=24, corner_radius=6, font=F(11),
                                      fg_color="#FFFFFF", text_color=AMBER, button_color="#FDE68A")
    test_sec_menu.grid(row=0, column=1, sticky="e", padx=10, pady=8)

    out_row = ctk.CTkFrame(c3, fg_color="transparent")
    out_row.grid(row=3, column=0, columnspan=2, sticky="ew", padx=16, pady=(2, 12))
    out_row.grid_columnconfigure(1, weight=1)

    out_var = ctk.StringVar()

    def pick_out():
        p = filedialog.asksaveasfilename(defaultextension=".mp4",
                                         filetypes=[("MP4 视频", "*.mp4")])
        if p:
            out_var.set(p.strip('\"'))

    ctk.CTkButton(out_row, text="另存为…", width=70, height=28, corner_radius=6, font=F(11),
                  fg_color="#F1F5F9", text_color=TEXT, hover_color="#E2E8F0",
                  command=pick_out).grid(row=0, column=0, sticky="w", padx=(0, 6))

    ctk.CTkEntry(out_row, textvariable=out_var, height=28, corner_radius=6, font=F(11),
                 border_color=BORDER, placeholder_text="默认：原视频同目录 + _弹幕版.mp4").grid(
        row=0, column=1, sticky="ew")

    act_row = ctk.CTkFrame(left_scroll, fg_color="transparent")
    act_row.pack(fill="x", pady=(4, 0))
    act_row.grid_columnconfigure(0, weight=1)

    btn_start = ctk.CTkButton(act_row, text="▶ 开始一体化烧录", height=42, corner_radius=10,
                              font=F(14, True), fg_color=ACCENT, hover_color=ACCENT_H)
    btn_start.grid(row=0, column=0, sticky="ew", padx=(0, 8))

    btn_cancel = ctk.CTkButton(act_row, text="取消", width=70, height=42, corner_radius=10,
                               font=F(13), fg_color="#FFFFFF", text_color=MUTED,
                               hover_color="#F8FAFC", border_width=1, border_color=BORDER,
                               state="disabled")
    btn_cancel.grid(row=0, column=1, sticky="e")

    # ---------------- 右栏：画中画实时预览 + 状态监控 + 日志 ----------------
    right_frame = ctk.CTkFrame(root, fg_color="transparent")
    right_frame.grid(row=1, column=1, sticky="nsew", padx=(12, 24), pady=(0, 16))
    right_frame.grid_columnconfigure(0, weight=1)
    right_frame.grid_rowconfigure(2, weight=1)

    # 卡片 A: 实时排版画中画预览（完全自适应横屏/竖屏）
    p_card = ctk.CTkFrame(right_frame, fg_color=CARD, border_width=1, border_color=BORDER, corner_radius=12)
    p_card.grid(row=0, column=0, sticky="ew", pady=(0, 12))
    p_card.grid_columnconfigure(0, weight=1)

    p_head = ctk.CTkFrame(p_card, fg_color="transparent")
    p_head.grid(row=0, column=0, sticky="ew", padx=16, pady=(12, 6))
    ctk.CTkLabel(p_head, text="排版实时画中画预览 (所见即所得)", font=F(13, True), text_color=TEXT).pack(side="left")
    p_spec_tag = ctk.CTkLabel(p_head, text="自适应渲染基准", font=F(11), text_color=MUTED)
    p_spec_tag.pack(side="right")

    # 深色视口容器（给竖屏或横屏提供统一高档的播放器底盒）
    p_viewport = ctk.CTkFrame(p_card, fg_color="#0B0F19", corner_radius=10, height=340)
    p_viewport.grid(row=1, column=0, padx=16, pady=(0, 14), sticky="nsew")
    p_viewport.grid_propagate(False)
    p_viewport.grid_columnconfigure(0, weight=1)
    p_viewport.grid_rowconfigure(0, weight=1)

    preview_lbl = ctk.CTkLabel(p_viewport, text="", corner_radius=6)
    preview_lbl.grid(row=0, column=0)

    # 卡片 B: 进度与状态监控
    m_card = ctk.CTkFrame(right_frame, fg_color=CARD, border_width=1, border_color=BORDER, corner_radius=12)
    m_card.grid(row=1, column=0, sticky="ew", pady=(0, 12))
    m_card.grid_columnconfigure(0, weight=1)

    m_info_row = ctk.CTkFrame(m_card, fg_color="transparent")
    m_info_row.pack(fill="x", padx=16, pady=(12, 4))
    stage_lbl = ctk.CTkLabel(m_info_row, text="就绪 · 等待开始", font=F(12, True), text_color=TEXT)
    stage_lbl.pack(side="left")
    pct_lbl = ctk.CTkLabel(m_info_row, text="0%", font=F(12, True), text_color=ACCENT)
    pct_lbl.pack(side="right")

    prog_bar = ctk.CTkProgressBar(m_card, height=8, corner_radius=4,
                                  progress_color=ACCENT, fg_color="#E2E8F0")
    prog_bar.set(0)
    prog_bar.pack(fill="x", padx=16, pady=(2, 6))

    stats_row = ctk.CTkFrame(m_card, fg_color="transparent")
    stats_row.pack(fill="x", padx=16, pady=(0, 8))
    for i in range(3):
        stats_row.grid_columnconfigure(i, weight=1)

    stat_phase = ctk.CTkLabel(stats_row, text="阶段：空闲", font=F(11), text_color=MUTED, anchor="w")
    stat_phase.grid(row=0, column=0, sticky="w")
    stat_speed = ctk.CTkLabel(stats_row, text="速率：-", font=F(11), text_color=MUTED, anchor="center")
    stat_speed.grid(row=0, column=1, sticky="ew")
    stat_eta = ctk.CTkLabel(stats_row, text="预计剩余：-", font=F(11), text_color=MUTED, anchor="e")
    stat_eta.grid(row=0, column=2, sticky="e")

    # 完成后快捷入口
    finish_box = ctk.CTkFrame(m_card, fg_color="#F0FDF4", corner_radius=8, height=36)
    finish_box.grid_columnconfigure(0, weight=1)

    finish_msg_lbl = ctk.CTkLabel(finish_box, text="✓ 烧录完成！", font=F(11, True), text_color=OKC)
    finish_msg_lbl.grid(row=0, column=0, sticky="w", padx=10, pady=6)

    def open_output_dir():
        tgt = state.get("out_path")
        if tgt and os.path.isfile(tgt):
            try:
                subprocess.Popen(f'explorer.exe /select,"{os.path.abspath(tgt)}"')
            except Exception:
                os.startfile(os.path.dirname(os.path.abspath(tgt)))
        elif tgt and os.path.isdir(os.path.dirname(tgt)):
            os.startfile(os.path.dirname(os.path.abspath(tgt)))

    def play_output_video():
        tgt = state.get("out_path")
        if tgt and os.path.isfile(tgt):
            try:
                os.startfile(os.path.abspath(tgt))
            except Exception:
                pass

    btn_open_dir = ctk.CTkButton(finish_box, text="📂 打开文件夹", width=86, height=24, corner_radius=6,
                                 font=F(11), fg_color="#FFFFFF", text_color=TEXT, hover_color="#DCFCE7",
                                 border_width=1, border_color="#BBF7D0", command=open_output_dir)
    btn_open_dir.grid(row=0, column=1, sticky="e", padx=(0, 6), pady=6)

    btn_play_vid = ctk.CTkButton(finish_box, text="▶ 立即播放", width=76, height=24, corner_radius=6,
                                 font=F(11), fg_color=OKC, text_color="#FFFFFF", hover_color="#047857",
                                 command=play_output_video)
    btn_play_vid.grid(row=0, column=2, sticky="e", padx=(0, 10), pady=6)

    # 卡片 C: 日志控制台
    log_card = ctk.CTkFrame(right_frame, fg_color="#0F172A", border_width=1, border_color="#1E293B", corner_radius=12)
    log_card.grid(row=2, column=0, sticky="nsew")
    log_card.grid_columnconfigure(0, weight=1)
    log_card.grid_rowconfigure(1, weight=1)

    log_head = ctk.CTkFrame(log_card, fg_color="transparent")
    log_head.grid(row=0, column=0, sticky="ew", padx=14, pady=(8, 4))
    ctk.CTkLabel(log_head, text="运行日志控制台", font=ctk.CTkFont(family="Consolas", size=11), text_color="#94A3B8").pack(side="left")
    ctk.CTkButton(log_head, text="清空", width=40, height=18, font=F(10),
                  fg_color="#1E293B", hover_color="#334155", text_color="#CBD5E1",
                  command=lambda: log_box.delete("1.0", "end")).pack(side="right")

    log_box = ctk.CTkTextbox(log_card, font=ctk.CTkFont(family="Consolas", size=11),
                             fg_color="transparent", text_color="#E2E8F0")
    log_box.grid(row=1, column=0, sticky="nsew", padx=10, pady=(0, 8))

    def log(msg):
        q.put(("log", str(msg)))

    log("一体化弹幕烧录工作台已就绪")
    if hw_color == OKC:
        log(f"硬件检测：{hw_text}")

    # ---------------- 视频信息与抽帧联动 ----------------
    def async_extract_frame(v_path, j_path):
        ff = find_exe(FFMPEG_CANDS)
        if ff and os.path.isfile(v_path):
            dst = os.path.join(os.environ.get("TEMP", "."), "_dmk_preview_frame.jpg")
            try:
                # 原画尺寸无损抽帧，保持精确长宽比
                subprocess.run([ff, "-hide_banner", "-loglevel", "error", "-y",
                                "-ss", "10", "-i", v_path, "-frames:v", "1",
                                dst], capture_output=True, timeout=30)
                if os.path.isfile(dst):
                    q.put(("frame_ready", (dst, j_path)))
            except Exception:
                pass

    def refresh_matched_info():
        v = path_var.get().strip().strip('\"')
        if not v or not os.path.isfile(v):
            media_spec_lbl.configure(text="")
            p_spec_tag.configure(text="自适应渲染基准")
            dmk_status_lbl.configure(text="请先选择录播视频，将自动匹配同目录 .danmaku.jsonl", text_color=MUTED)
            btn_manual_dmk.grid_forget()
            state["current_video"] = None
            state["current_jsonl"] = None
            preview_engine.set_bg_frame(None)
            preview_engine.set_video_specs(1080, 1920)
            schedule_preview()
            return

        state["current_video"] = v
        man = manual_jsonl_var.get().strip().strip('\"')
        if man and os.path.isfile(man):
            j = man
        else:
            j = find_jsonl(v)

        state["current_jsonl"] = j

        # 视频规格探测
        ff = find_exe(FFMPEG_CANDS)
        if ff:
            W, H, dur = probe_video(ff, v)
            if W and H:
                f_size_mb = os.path.getsize(v) / 1024 / 1024
                orient = "竖屏" if H > W else "横屏"
                spec_str = f"{W}×{H} ({orient}) · {dur/60:.1f}分钟 · {f_size_mb:.0f}MB"
                media_spec_lbl.configure(text=spec_str)
                p_spec_tag.configure(text=f"{W}×{H} ({orient}) 基准")
                preview_engine.set_video_specs(W, H)
                schedule_preview()

        if j and os.path.isfile(j):
            count = 0
            try:
                with open(j, "r", encoding="utf-8", errors="replace") as jf:
                    for l in jf:
                        if l.strip():
                            count += 1
            except Exception:
                pass
            txt = f"✓ 弹幕匹配: {os.path.basename(j)} ({count:,}条)"
            dmk_status_lbl.configure(text=txt, text_color=OKC)
            btn_manual_dmk.grid(row=0, column=1, sticky="e", padx=(0, 8), pady=4)
        else:
            dmk_status_lbl.configure(text="✗ 同目录下未找到伴侣 .danmaku.jsonl", text_color=ERRC)
            btn_manual_dmk.grid(row=0, column=1, sticky="e", padx=(0, 8), pady=4)

        threading.Thread(target=async_extract_frame, args=(v, j), daemon=True).start()

    path_var.trace_add("write", lambda *_: refresh_matched_info())

    # ---------------- 消息泵 ----------------
    def pump():
        try:
            while True:
                kind, val = q.get_nowait()
                if kind == "log":
                    t_str = time.strftime("%H:%M:%S")
                    log_box.insert("end", f"[{t_str}] {val}\n")
                    log_box.see("end")
                elif kind == "prog":
                    pct, phase, speed, eta = val
                    prog_bar.set(pct / 100.0)
                    pct_lbl.configure(text=f"{pct:.0f}%")
                    stage_lbl.configure(text=phase)
                    stat_phase.configure(text=f"阶段：{phase}")
                    stat_speed.configure(text=f"速率：{speed}")
                    stat_eta.configure(text=f"剩余：{eta}")
                elif kind == "frame_ready":
                    frame_path, j_path = val
                    try:
                        bg_img = Image.open(frame_path)
                        preview_engine.set_bg_frame(bg_img)
                        preview_engine.set_samples_from_jsonl(j_path)
                        trigger_render_preview()
                    except Exception:
                        pass
                elif kind == "done":
                    ok, msg = val
                    btn_start.configure(state="normal")
                    btn_cancel.configure(state="disabled")
                    if ok:
                        stage_lbl.configure(text="✓ 烧录完成！")
                        finish_msg_lbl.configure(text="✓ 烧录完成！成片已就绪", text_color=OKC)
                        finish_box.pack(fill="x", padx=16, pady=(0, 10))
                        log(f"✓ {msg}")
                    else:
                        stage_lbl.configure(text="✗ 烧录中断或失败")
                        finish_msg_lbl.configure(text=f"✗ {msg}", text_color=ERRC)
                        finish_box.pack(fill="x", padx=16, pady=(0, 10))
                        log(f"✗ {msg}")
        except queue.Empty:
            pass
        root.after(100, pump)

    # ---------------- 开始执行 ----------------
    def start_burn():
        v = path_var.get().strip().strip('\"')
        if not v or not os.path.isfile(v):
            log("请先选择录播视频文件")
            return
        j = state.get("current_jsonl")
        if not j or not os.path.isfile(j):
            log("找不到配套的 .danmaku.jsonl 弹幕文件")
            return

        is_test = test_mode_var.get()
        t_sec_str = test_sec_var.get()
        max_sec = 0
        if is_test:
            if "30" in t_sec_str:
                max_sec = 30
            elif "1" in t_sec_str:
                max_sec = 60
            elif "3" in t_sec_str:
                max_sec = 180

        suffix = f"_弹幕试看_{max_sec}s.mp4" if is_test else "_弹幕版.mp4"
        out = out_var.get().strip().strip('\"') or (os.path.splitext(v)[0] + suffix)
        state["out_path"] = out

        opts = build_parser().parse_args([])
        opts.output = out
        opts.lines = int(sliders["lines"][0].get())
        opts.font_size = int(sliders["size"][0].get())
        opts.box_radius = int(sliders["radius"][0].get())
        opts.bg_opacity = int(sliders["opacity"][0].get())
        opts.cq = int(cq_slider.get())
        opts.codec = "hevc" if "HEVC" in codec_var.get() else "h264"
        opts.max_sec = max_sec
        opts.tmp = None

        cur_cfg = {
            "size": opts.font_size,
            "lines": opts.lines,
            "opacity": opts.bg_opacity,
            "radius": opts.box_radius,
            "cq": opts.cq,
            "codec": opts.codec,
            "test_mode": is_test,
            "test_sec": t_sec_str
        }
        save_gui_config(cur_cfg)

        stop_flag.clear()
        btn_start.configure(state="disabled")
        btn_cancel.configure(state="normal")
        finish_box.pack_forget()
        prog_bar.set(0)
        pct_lbl.configure(text="0%")
        stage_lbl.configure(text="准备流水线…")

        def work():
            try:
                def prog_relay(pct, phase="运行中", speed="-", eta="-"):
                    q.put(("prog", (pct, phase, speed, eta)))

                ok, msg = burn(v, j, out, opts, log=log,
                               on_progress=prog_relay,
                               should_stop=lambda: stop_flag.is_set())
            except Exception as exc:
                ok, msg = False, f"{type(exc).__name__}: {exc}"
            q.put(("done", (ok, msg)))

        threading.Thread(target=work, daemon=True).start()

    btn_start.configure(command=start_burn)
    btn_cancel.configure(command=lambda: (stop_flag.set(), log("正在取消烧录…")))

    def on_closing():
        try:
            save_gui_config({
                "size": int(sliders["size"][0].get()),
                "lines": int(sliders["lines"][0].get()),
                "opacity": int(sliders["opacity"][0].get()),
                "radius": int(sliders["radius"][0].get()),
                "cq": int(cq_slider.get()),
                "codec": "hevc" if "HEVC" in codec_var.get() else "h264",
                "test_mode": test_mode_var.get(),
                "test_sec": test_sec_var.get()
            })
        except Exception:
            pass
        root.destroy()

    root.protocol("WM_DELETE_WINDOW", on_closing)

    trigger_render_preview()
    pump()
    root.mainloop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
