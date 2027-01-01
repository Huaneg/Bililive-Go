#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""danmaku_layer.py —— 把 .danmaku.jsonl 渲染成 2fps 透明图层 PNG 序列

这是"一体化烧录"的第一段流水线：不产生 ASS，直接用 Pillow 把弹幕画成图。

为什么要 2fps：
    刷新间隔是 0.5 秒，也就是每 10 个视频帧才变一次。按视频帧率渲染是 10 倍
    的重复劳动（实测 libass 逐帧渲染把流水线从 299fps 拖到 103fps）。
    渲染成 2fps 图层后，主视频只需要 overlay 贴图，实测 277fps。

关键优化：
    每条弹幕只渲染**一次**成一张小图（文字+背景条+emoji 全在里面），
    之后每一帧只是把这张小图贴到不同的 y 上。否则 1.9 万帧 × 12 行
    要重复渲染 20 多万次。

用法：
    python scripts/danmaku_layer.py xxx.danmaku.jsonl --out _layer
    python scripts/danmaku_layer.py xxx.danmaku.jsonl --out _layer --max-sec 120
"""
import os
import re
import sys
import json
import argparse
import shutil
import subprocess

try:
    from PIL import Image, ImageDraw, ImageFont
except ImportError:
    sys.exit("需要 Pillow：pip install pillow")

try:
    from fontTools.ttLib import TTFont
except ImportError:
    TTFont = None

HERE = os.path.dirname(os.path.abspath(__file__))

EMOJI_RE = re.compile(
    "([\U0001F300-\U0001FAFF\U00002600-\U000027BF\U0001F000-\U0001F2FF]"
    "(?:\uFE0F)?(?:\u200D[\U0001F300-\U0001FAFF\U00002600-\U000027BF\U0001F000-\U0001F2FF](?:\uFE0F)?)*"
    "(?:[\U0001F3FB-\U0001F3FF])?)")

TAG_RE = re.compile(r"\[([^\[\]]{1,8})\]")
DOUYIN_TAG_MAP = {
    "捂脸": "😂", "流泪": "😭", "看": "👀", "爱心": "❤️", "发怒": "😡",
    "赞": "👍", "呲牙": "😄", "酷拽": "😎", "打脸": "🤦", "感谢": "🙏",
    "鼓掌": "👏", "微笑": "🙂", "奸笑": "😏", "灵光一闪": "💡",
    "黑薯问号": "❓", "再见": "👋", "抱抱": "🤗", "生气": "😠", "困": "😴",
    "大笑": "😆", "色": "😍", "吐血": "🤮", "翻白眼": "🙄", "汗": "😅",
    "飞吻": "😘", "裂开": "🤣", "比心": "💗", "抠鼻": "🤨",
    "戳手手": "🤲", "委屈": "🥺", "哈欠": "🥱", "偷笑": "🤭", "白眼": "🙄",
}

UA_COLOR = (156, 215, 224)   # 抖音用户名的浅青蓝（从截图取样）
WHITE = (255, 255, 255)


def find_font(cands):
    for p in cands:
        if p and os.path.isfile(p):
            return p
    return None


MAIN_FONT_CANDS = [
    r"C:\Windows\Fonts\msyh.ttc",
    r"C:\Windows\Fonts\msyh.ttf",
]
TEXT_FALLBACK_CANDS = [
    r"C:\Windows\Fonts\seguisym.ttf",     # Segoe UI Symbol
    r"C:\Windows\Fonts\seguihis.ttf",     # Segoe UI Historic（埃及圣书体之类）
    r"C:\Windows\Fonts\simhei.ttf",
]
EMOJI_FONT_CANDS = [
    os.path.join(HERE, "..", "assets", "fonts", "seguiemj-1.35.ttf"),   # v1.35，覆盖到 Emoji 15
    os.path.join(HERE, "..", "assets", "fonts", "seguiemj-win11.ttf"),
    r"C:\Windows\Fonts\seguiemj.ttf",
]


def convert_tags(s):
    def rep(m):
        return DOUYIN_TAG_MAP.get(m.group(1), "")
    return TAG_RE.sub(rep, s)


def load(path, max_sec=0, keep_tags=False):
    items = []
    with open(path, encoding="utf-8", errors="replace") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                r = json.loads(line)
            except json.JSONDecodeError:
                continue
            if r.get("kind") != "danmaku":
                continue
            ts = float(r.get("ts") or 0)
            if max_sec and ts > max_sec:
                break
            raw = (r.get("text") or "").strip()
            text = raw if keep_tags else convert_tags(raw)
            if not text:
                continue
            items.append({"ts": max(0.0, ts),
                          "user": (r.get("user") or "匿名").strip(),
                          "text": text})
    return items


class FontBox:
    """一个字体 + 它的字符覆盖表（用于逐字挑字体）"""

    def __init__(self, path, size, index=0):
        self.path = path
        self.font = ImageFont.truetype(path, size, index=index)
        self.cmap = None
        if TTFont is not None:
            try:
                f = TTFont(path, fontNumber=index, lazy=True)
                self.cmap = f.getBestCmap()
            except Exception:
                self.cmap = None
        self._len = {}

    def has(self, ch):
        if self.cmap is None:
            return True
        return ord(ch[0]) in self.cmap      # 可能是 ❤️ 这种多码位序列，只看首码位

    def width(self, s):
        v = self._len.get(s)
        if v is None:
            v = self.font.getlength(s)
            self._len[s] = v
        return v


class LayerRenderer:
    def __init__(self, opts):
        self.o = opts
        self.W, self.H = opts.width, opts.height
        size = opts.font_size
        em = int(round(size * 0.75))

        main_path = opts.font_file or find_font(MAIN_FONT_CANDS)
        if not main_path:
            sys.exit("找不到正文中文字体（msyh.ttc）")
        self.main = FontBox(main_path, em)
        self.text_fonts = [self.main]
        for p in TEXT_FALLBACK_CANDS:
            if os.path.isfile(p) and p != main_path:
                try:
                    self.text_fonts.append(FontBox(p, em))
                except Exception:
                    pass

        emoji_path = opts.emoji_font or find_font(EMOJI_FONT_CANDS)
        self.emoji = FontBox(emoji_path, em) if emoji_path else None
        # 彩色字体没有的字形（Emoji 13/14 那批），退到单色 emoji 字体画线稿，
        # 再没有就跳过——总比画个豆腐块强。
        self.emoji_fallbacks = []
        for p_ in (os.path.join(HERE, "..", "assets", "fonts", "NotoEmoji-VF.ttf"),):
            if os.path.isfile(p_):
                try:
                    self.emoji_fallbacks.append(FontBox(p_, em))
                except Exception:
                    pass

        # Segoe 的 emoji 字形步进约 1.36em，按原尺寸画会超宽、把后面内容挤歪。
        # 等比缩小字号，让一个 emoji 正好占 1em。
        for fb in ([self.emoji] if self.emoji else []) + self.emoji_fallbacks:
            try:
                adv = fb.font.getlength("😀")
                if adv > em * 1.05:
                    fb.font = ImageFont.truetype(fb.path, max(8, int(round(em * em / adv))))
            except Exception:
                pass

        self.line_h = size + opts.line_gap
        self.pad = opts.box_pad
        self.pad_y = opts.box_pad_y
        # 行盒（相对 an1 锚点）
        self.box_top = int(round(size * 1.0)) + self.pad_y
        self.box_bot = self.pad_y - int(round(size / 48.0))
        # 基线相对锚点（实测 libass 是 0.105×字号，这里保持同样的观感）
        # 基线相对盒子上沿的位置：让文字墨迹在盒子里大致垂直居中
        # （实测 base=0.105 时文字贴底，0.26 时上 7px / 下 8px）
        self.baseline_off = int(round(size * 0.26))
        self._tiles = {}

    # ---------- 一行弹幕渲染成小图（缓存） ----------
    def tile(self, item):
        key = id(item)
        if key in self._tiles:
            return self._tiles[key]

        o = self.o
        size = o.font_size
        em = int(round(size * 0.75))
        max_w = self.W - o.margin_h * 2

        segments, width = self._layout(item["user"] + "：" + item["text"], max_w)
        w = int(width + self.pad * 2)
        h = self.box_top + self.box_bot
        img = Image.new("RGBA", (max(1, w), max(1, h)), (0, 0, 0, 0))
        d = ImageDraw.Draw(img)

        alpha = int(255 - o.bg_opacity / 100.0 * 255 + 0.5)
        fill_a = 255 - alpha
        radius = getattr(o, "box_radius", 10)
        if radius > 0:
            # 圆角用 3 倍超采样再缩回来，不然边缘是锯齿
            ss = 3
            mask = Image.new("L", (w * ss, h * ss), 0)
            ImageDraw.Draw(mask).rounded_rectangle(
                [0, 0, w * ss - 1, h * ss - 1], radius=radius * ss, fill=255)
            mask = mask.resize((w, h), Image.LANCZOS)
            img.paste(Image.new("RGBA", (w, h), (0, 0, 0, fill_a)), (0, 0), mask)
        else:
            d.rectangle([0, 0, w - 1, h - 1], fill=(0, 0, 0, fill_a))

        base_y = self.box_top - self.baseline_off   # 基线在小图里的 y
        x = self.pad
        for seg in segments:
            kind = seg[0]
            if kind == "text":
                _, s, color, fb = seg
                d.text((x, base_y), s, font=fb.font, fill=color + (255,), anchor="ls")
                x += fb.width(s)
            else:
                _, ch, adv, ef = seg
                if ef is not None:
                    d.text((x, base_y), ch, font=ef.font, fill=(255, 255, 255, 255),
                           anchor="ls", embedded_color=True)
                x += adv

        self._tiles[key] = img
        return img

    # ---------- 排版：切成「同字体的文本段」和「emoji」 ----------
    def _layout(self, text, max_w):
        o = self.o
        em = int(round(o.font_size * 0.75))
        segs, buf, buf_font, buf_color = [], [], None, None
        x = 0.0
        i, n = 0, len(text)
        truncated = False
        color = UA_COLOR
        seen_colon = False

        def flush():
            nonlocal buf, buf_font
            if buf:
                segs.append(("text", "".join(buf), buf_color, buf_font))
                buf = []

        while i < n:
            ch = text[i]
            if ch == "\ufe0f":
                i += 1
                continue
            m = EMOJI_RE.match(text, i)
            if m is not None:
                flush()
                unit = m.group(0)
                if x + em > max_w:
                    truncated = True
                    break
                segs.append(("emoji", unit, em, self._pick_emoji(unit)))
                x += em
                i += len(unit)
                continue
            fb = self._pick(ch)
            w = fb.width(ch)
            if x + w > max_w:
                truncated = True
                break
            if fb is not buf_font:
                flush()
                buf_font = fb
                buf_color = color
            buf.append(ch)
            if ch == "：" and not seen_colon:
                seen_colon = True
                flush()
                color = WHITE
                buf_font = None
            x += w
            i += 1
        flush()
        if truncated:
            segs.append(("text", "…", WHITE, self.main))
            x += self.main.width("…")
        return segs, x

    def _pick_emoji(self, unit):
        for fb in ([self.emoji] if self.emoji else []) + self.emoji_fallbacks:
            if fb.has(unit):
                return fb
        return None

    def _pick(self, ch):
        for fb in self.text_fonts:
            if fb.has(ch):
                return fb
        return self.main

    # ---------- 主流程 ----------
    def render(self, items, out_dir, tick, video_path=None, ffmpeg=None,
               on_progress=None, should_stop=None):
        """渲染图层。

        video_path 为空 → 输出 PNG 序列（调试用）
        否则 → 把裸 RGBA 帧管道给 ffmpeg 编码成带 alpha 的 qtrle 视频
                （省掉 PNG 压缩的 40~78ms/帧，也省掉几个 GB 的临时文件）
        """
        by_tick = {}
        for it in items:
            by_tick.setdefault(int(it["ts"] / tick), []).append(it)
        if not by_tick:
            return 0
        last = max(by_tick)

        proc = None
        if video_path:
            if not ffmpeg:
                sys.exit("需要 ffmpeg 路径才能输出视频")
            proc = subprocess.Popen(
                [ffmpeg, "-hide_banner", "-loglevel", "error", "-y",
                 "-f", "rawvideo", "-pix_fmt", "rgba",
                 "-s", f"{self.W}x{self.H}", "-r", f"{1.0/tick:.6f}", "-i", "-",
                 "-c:v", "qtrle", "-pix_fmt", "argb", video_path],
                stdin=subprocess.PIPE)
        else:
            os.makedirs(out_dir, exist_ok=True)

        o = self.o
        lines = o.lines
        blank = None
        prev = None
        visible = []
        total = last + 1
        step = max(1, total // 100)
        cancelled = False
        for k in range(total):
            if should_stop is not None and should_stop():
                cancelled = True
                break
            batch = by_tick.get(k)
            if batch:
                visible.extend(batch)
                if len(visible) > lines:
                    visible = visible[-lines:]
                canvas = Image.new("RGBA", (self.W, self.H), (0, 0, 0, 0))
                for i, it in enumerate(list(reversed(visible))):
                    y = self.H - o.margin_v - i * self.line_h
                    canvas.alpha_composite(self.tile(it),
                                           (o.margin_h - self.pad, y - self.box_top))
            elif prev is not None:
                canvas = prev                      # 这一拍没变化，沿用上一帧
            else:
                if blank is None:
                    blank = Image.new("RGBA", (self.W, self.H), (0, 0, 0, 0))
                canvas = blank

            if proc is not None:
                try:
                    proc.stdin.write(canvas.tobytes())
                except (BrokenPipeError, ValueError):
                    cancelled = True
                    break
            else:
                path = os.path.join(out_dir, f"f{k:06d}.png")
                if batch or prev is None:
                    canvas.save(path, compress_level=1)
                else:
                    shutil.copyfile(os.path.join(out_dir, f"f{k-1:06d}.png"), path)
            prev = canvas
            if on_progress is not None and (k % step == 0 or k == total - 1):
                on_progress(k + 1, total)

        if proc is not None:
            try:
                proc.stdin.close()
            except Exception:
                pass
            if cancelled:
                proc.kill()
                return k if "k" in dir() else 0
            if proc.wait() != 0:
                sys.exit("图层视频编码失败")
        return 0 if cancelled else total


def main():
    ap = argparse.ArgumentParser(description="danmaku.jsonl → 2fps 透明图层 PNG 序列")
    ap.add_argument("input")
    ap.add_argument("--out", default=None, help="输出目录（PNG 序列模式）")
    ap.add_argument("--video", default=None, help="输出带 alpha 的 qtrle 视频（推荐）")
    ap.add_argument("--ffmpeg", default=None, help="ffmpeg 路径（--video 模式需要）")
    ap.add_argument("--width", type=int, default=1088)
    ap.add_argument("--height", type=int, default=1920)
    ap.add_argument("--font-size", type=int, default=48)
    ap.add_argument("--font-file", default=None)
    ap.add_argument("--emoji-font", default=None)
    ap.add_argument("--tick-ms", type=int, default=500)
    ap.add_argument("--lines", type=int, default=12)
    ap.add_argument("--line-gap", type=int, default=16)
    ap.add_argument("--box-pad", type=int, default=8)
    ap.add_argument("--box-pad-y", type=int, default=2)
    ap.add_argument("--margin-h", type=int, default=48)
    ap.add_argument("--margin-v", type=int, default=64)
    ap.add_argument("--bg-opacity", type=int, default=50)
    ap.add_argument("--box-radius", type=int, default=10, help="背景条圆角半径（0=直角）")
    ap.add_argument("--user-color", default=None, help="用户名颜色 RRGGBB（默认 9CD7E0）")
    ap.add_argument("--max-sec", type=float, default=0)
    ap.add_argument("--keep-tags", action="store_true")
    args = ap.parse_args()

    global UA_COLOR
    if args.user_color:
        UA_COLOR = tuple(int(args.user_color[i:i + 2], 16) for i in (0, 2, 4))

    tick = args.tick_ms / 1000.0
    print(f"读取 {args.input}")
    items = load(args.input, args.max_sec, args.keep_tags)
    print(f"  弹幕 {len(items)} 条")

    r = LayerRenderer(args)
    n = r.render(items, args.out, tick, args.video, args.ffmpeg)
    print(f"  输出 {n} 帧（{tick}s/帧）")
    if args.video:
        print(f"  → {args.video}  {os.path.getsize(args.video)/1024/1024:.1f} MB")
    elif args.out:
        print(f"  → {args.out}")


if __name__ == "__main__":
    main()
