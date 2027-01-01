#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
danmaku_to_ass.py —— 把原始弹幕记录(.danmaku.jsonl)转成 ASS 字幕

抖音式「底部堆叠」渲染机制：
  每个刷新间隔内画面完全静止；到点把这期间攒到的弹幕**一次性**插入底部，
  整体上移（来几条上移几行），最上面被挤出去。

彩色 emoji：
  默认把 emoji 拆成 COLR v0 字体的彩色图层，用 ASS 矢量绘图(\\p1)内联烧进字幕，
  得到**真彩色** emoji。libass 本身不支持彩色字体，这条路是目前唯一可行的。
  字体按优先级串成链：Win10 的 Segoe（描边风格）打底 → Win11 的 Segoe 补新字形
  → Noto Emoji（单色）给两版都缺的极少数字形画白色线稿。
  加 --no-emoji-color 则整体退回单色线稿。

用法示例：
  # 转整个文件（默认：0.5s / 12行 / 48号 / 彩色 emoji / 背景50% / 边距48,64）
  python scripts/danmaku_to_ass.py "xxx.danmaku.jsonl"

  # 只转前 10 分钟（快速预览）
  python scripts/danmaku_to_ass.py "xxx.danmaku.jsonl" --max-sec 600

  # 自定义样式
  python scripts/danmaku_to_ass.py "xxx.danmaku.jsonl" \\
      --font-size 44 --tick-ms 500 --lines 12 \\
      --bg-opacity 50 --margin-h 48 --margin-v 64

  # 指定彩色字体 / 正文度量字体（换了正文字体时必须同步换）
  python scripts/danmaku_to_ass.py "xxx.danmaku.jsonl" \\
      --emoji-font "C:\\Windows\\Fonts\\seguiemj.ttf" --text-font "C:\\Windows\\Fonts\\msyh.ttc"

  # 退回单色线稿
  python scripts/danmaku_to_ass.py "xxx.danmaku.jsonl" --no-emoji-color

  # 保留抖音 [表情] 代码不转换
  python scripts/danmaku_to_ass.py "xxx.danmaku.jsonl" --keep-tags

参数：
  input                输入 .danmaku.jsonl 路径
  -o, --output         输出 .ass 路径（默认：同目录同名 + _彩色emoji.ass）
  --font-size N        字号（默认 48；注意 1em = 0.75 × 字号）
  --tick-ms N          刷新间隔毫秒（默认 500，可亚秒）
  --lines N            可见行数（默认 12）
  --line-gap N         行距额外像素（默认 16）
  --bg-opacity N       背景条不透明度 0~100（默认 50）
  --margin-h N         距左右边缘像素（默认 48）
  --margin-v N         距底部像素（默认 64）
  --box-pad N          背景条左右各多留几像素（默认 8）
  --box-pad-y N        背景条上下各多留几像素（默认 2）
  --font NAME          正文字体名（默认 "Microsoft YaHei"）
  --emoji-font PATH    彩色 emoji 字体（COLR v0，默认自动找 seguiemj.ttf）
  --no-emoji-color     不用彩色 emoji，退回单色线稿
  --text-font PATH     正文字体文件，用于精确字宽（默认自动找 msyh.ttc）
  --max-sec N          只处理前 N 秒（默认 0 = 全部）
  --keep-tags          保留抖音 [表情] 代码不转换

⚠️ 关键技术结论（实测）：
  libass 0.17.5 不支持任何彩色字体（COLR/CBDT/COLRv1 全废，只会把底色层画成白色）。
  但 \\p1 矢量绘图支持逐层上色，而 COLR v0 恰好是「单色图层 + 调色板」，
  两者结构同构，拆成矢量即可渲染出真彩色。细节见 ass_emoji.py 的模块注释。
  PlayRes 必须与视频分辨率严格一致，否则绘图会被拉伸（Y 轴压缩）。
"""
import os
import re
import sys
import json
import argparse

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

try:
    from ass_emoji import (
        AssEmojiFont, MonoEmojiFont, TextMetrics, em_px_of, baseline_offset,
        DEFAULT_EMOJI_FONTS, DEFAULT_EMOJI_EXTRA, DEFAULT_MONO_FONTS,
        DEFAULT_TEXT_FONTS, PLACEHOLDER,
        find_first, HAVE_FONTTOOLS,
    )
    HAVE_ASS_EMOJI = True
except ImportError as _exc:                            # 缺 fontTools 等
    HAVE_ASS_EMOJI = False
    _IMPORT_ERROR = str(_exc)

RES_X, RES_Y = 1088, 1920
USER_COLOR = "&H00D7FF&"          # 用户名淡黄（ASS 颜色为 BGR 顺序）
MAIN_FONT = "Microsoft YaHei"
LINE_ART_FONT = "Segoe UI Emoji"  # 拿不到彩色字体时的兜底（画白色底色层）

EMOJI_RE = re.compile(
    "([\U0001F300-\U0001FAFF\U00002600-\U000027BF\U0001F000-\U0001F2FF]"
    "(?:\uFE0F)?(?:\u200D[\U0001F300-\U0001FAFF\U00002600-\U000027BF\U0001F000-\U0001F2FF](?:\uFE0F)?)*"
    "(?:[\U0001F3FB-\U0001F3FF])?)"
)

# 抖音专有表情代码 → Unicode emoji
DOUYIN_TAG_MAP = {
    "捂脸": "😂", "流泪": "😭", "看": "👀", "爱心": "❤️", "发怒": "😡",
    "赞": "👍", "呲牙": "😄", "酷拽": "😎", "打脸": "🤦", "感谢": "🙏",
    "鼓掌": "👏", "微笑": "🙂", "奸笑": "😏", "灵光一闪": "💡",
    "黑薯问号": "❓", "再见": "👋", "抱抱": "🤗", "生气": "😠", "困": "😴",
    "大笑": "😆", "色": "😍", "吐血": "🤮", "翻白眼": "🙄", "汗": "😅",
    "飞吻": "😘", "裂开": "🤣", "比心": "💗", "抠鼻": "🤨",
    "戳手手": "🤲", "委屈": "🥺", "哈欠": "🥱", "偷笑": "🤭", "白眼": "🙄",
}

TAG_RE = re.compile(r"\[([^\[\]]{1,8})\]")


def fmt_time(sec):
    """秒 → ASS 时间 H:MM:SS.cc"""
    sec = max(0.0, sec)
    cs = int(round(sec * 100))
    h, rem = divmod(cs, 360000)
    m, rem = divmod(rem, 6000)
    s, c = divmod(rem, 100)
    return f"{h}:{m:02d}:{s:02d}.{c:02d}"


def convert_tags(s):
    """抖音 [表情] 代码 → Unicode emoji；未收录的直接删除"""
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


def layout(text, x0, max_w, size, em, metrics, emoji_fonts, main_font):
    """把一行文字排成 ASS 文本，同时把 emoji 换成占位符并记下它的左边缘坐标。

    返回 (ass_text, marks)，marks = [(emoji, 左边缘 x)]。
    """
    out, marks = [], []
    x = 0.0
    i, n = 0, len(text)
    truncated = False
    while i < n:
        ch = text[i]
        if ch == "\ufe0f":                 # 变体选择符，丢掉
            i += 1
            continue
        m = EMOJI_RE.match(text, i)
        is_emoji = m is not None
        unit = m.group(0) if is_emoji else ch

        if is_emoji and pick_font(emoji_fonts, unit) is not None:
            w = em
            if x + w > max_w:
                truncated = True
                break
            marks.append((unit, x0 + x))
            out.append(PLACEHOLDER)
        elif is_emoji:
            # 有 emoji 但不是彩色字形 → 用线稿字体画（白色单色）
            w = em
            if x + w > max_w:
                truncated = True
                break
            out.append(f"{{\\fn{LINE_ART_FONT}}}{unit}{{\\fn{main_font}}}")
        else:
            if metrics is not None:
                w = metrics.advance(ch, em)
            else:
                w = size * 0.52 if ord(ch) < 0x80 else size
            if x + w > max_w:
                truncated = True
                break
            out.append(ch)
        x += w
        i += len(unit)

    if truncated:
        out.append("…")
    return "".join(out), marks, x


def _esc(s):
    """去掉会被 ASS 当标签解析的花括号。"""
    return s.replace("{", "").replace("}", "")


def pick_font(fonts, unit):
    """按优先级挑第一个覆盖该字符的字体（字体链：主字体优先，补缺字体兜后）。"""
    for f in fonts:
        if f.covers(unit):
            return f
    return None


def build(items, opts, emoji_fonts, metrics):
    size = opts.font_size
    em = em_px_of(size)
    line_h = size + opts.line_gap
    tick = opts.tick_ms / 1000.0
    max_w = RES_X - opts.margin_h * 2
    base_off = baseline_offset(size)
    # 背景条几何：实测 48 号时 libass 的行盒上沿在锚点上方 48px、下沿在锚点上方 1px
    bg_alpha = 255 - int(opts.bg_opacity / 100.0 * 255.0 + 0.5)
    box_top_off = int(round(size * 1.0)) + opts.box_pad_y
    box_bot_off = opts.box_pad_y - int(round(size / 48.0))

    visible, pending = [], []
    cur, started = 0, False
    lines_out, n_emoji = [], 0

    def render(f_tick, t_tick, vis):
        nonlocal n_emoji
        if not vis or t_tick <= f_tick:
            return
        s, e = fmt_time(f_tick * tick), fmt_time(t_tick * tick)
        n = len(vis)
        for i in range(n):
            it = vis[n - 1 - i]                     # 最新的在最下面
            y = RES_Y - opts.margin_v - i * line_h
            if y < line_h * 2:
                break
            uname = _esc(it["user"])
            pbody, pmarks, pw = layout(uname + "：", opts.margin_h, max_w, size, em,
                                       metrics, emoji_fonts, opts.font)
            body, marks, bw = layout(it["text"], opts.margin_h + pw, max_w - pw,
                                     size, em, metrics, emoji_fonts, opts.font)

            # 背景条自己画。交给 BorderStyle=3 的话，「用户名」和「正文」是两个
            # 颜色段 = 两个盒子，各自带描边内边距，接缝处会叠成一条更黑的竖线。
            box_w = pw + bw + opts.box_pad * 2
            box_x = opts.margin_h - opts.box_pad
            box_y = y - box_top_off
            box_h = box_top_off + box_bot_off
            lines_out.append(
                f"Dialogue: 0,{s},{e},StackBg,,0,0,0,,"
                f"{{\\an7\\pos({box_x},{box_y})\\p1\\bord0\\shad0"
                f"\\c&H000000&\\1a&H{bg_alpha:02X}&}}"
                f"m 0 0 l {box_w:.0f} 0 l {box_w:.0f} {box_h} l 0 {box_h}{{\\p0}}")

            lines_out.append(
                f"Dialogue: 1,{s},{e},StackDanmaku,,0,0,0,,"
                f"{{\\an1\\pos({opts.margin_h},{y})}}"
                f"{{\\c{USER_COLOR}}}{pbody}{{\\c&HFFFFFF&}}{body}")

            marks = pmarks + marks
            if not marks:
                continue
            n_emoji += len(marks)
            baseline = y - base_off
            # 微调：彩色图层是按墨迹包围盒归一到 1em 的，没有字体自带的左右边距，
            # 且 emoji 设计上本来就略微下沉，所以默认右移一点、上抬一点。
            dx = opts.emoji_dx * em
            dy = opts.emoji_dy * em
            for unit, mx in marks:
                fnt = pick_font(emoji_fonts, unit)
                shapes = fnt.shapes(unit, em) if fnt is not None else None
                if not shapes:
                    continue
                layers, _ymin, _ymax = shapes
                # \an7 的 \pos 钉的是绘图**坐标原点**（不是包围盒左上角），
                # 而 shapes() 的坐标原点就是字体基线，所以这里直接用 baseline。
                py = baseline + dy
                for path, tag in layers:
                    lines_out.append(
                        f"Dialogue: 2,{s},{e},StackEmoji,,0,0,0,,"
                        f"{{\\an7\\pos({mx + dx:.1f},{py:.1f})\\p1\\bord0\\shad0{tag}}}"
                        f"{path}{{\\p0}}")

    for it in items:
        t = int(it["ts"] / tick)
        if not started:
            started, cur = True, t
        if t > cur:
            if pending:
                visible.extend(pending)
                if len(visible) > opts.lines:
                    visible = visible[-opts.lines:]
                pending = []
            render(cur, t, visible)
            cur = t
        pending.append(it)
    if pending:
        visible.extend(pending)
        if len(visible) > opts.lines:
            visible = visible[-opts.lines:]
        render(cur, cur + 1, visible)
    return lines_out, n_emoji



def main():
    ap = argparse.ArgumentParser(
        description="把原始弹幕 .danmaku.jsonl 转成抖音式底部堆叠 ASS 字幕")
    ap.add_argument("input", help="输入 .danmaku.jsonl 路径")
    ap.add_argument("-o", "--output", help="输出 .ass 路径（默认同目录同名）")
    ap.add_argument("--font-size", type=int, default=48, help="字号（默认 48）")
    ap.add_argument("--tick-ms", type=int, default=500,
                    help="刷新间隔毫秒（默认 500，可亚秒）")
    ap.add_argument("--lines", type=int, default=12, help="可见行数（默认 12）")
    ap.add_argument("--line-gap", type=int, default=16,
                    help="行距额外像素（默认 16）")
    ap.add_argument("--bg-opacity", type=int, default=50,
                    help="背景条不透明度 0~100（默认 50）")
    ap.add_argument("--margin-h", type=int, default=48, help="左右边距（默认 48）")
    ap.add_argument("--margin-v", type=int, default=64, help="底部边距（默认 64）")
    ap.add_argument("--box-pad", type=int, default=8,
                    help="背景条左右各多留几像素（默认 8）")
    ap.add_argument("--box-pad-y", type=int, default=2,
                    help="背景条上下各多留几像素（默认 2，与 libass 自动盒子一致）")
    ap.add_argument("--font", default=MAIN_FONT,
                    help="正文字体名（默认 Microsoft YaHei）")
    ap.add_argument("--emoji-font", action="append", default=None, metavar="PATH",
                    help="彩色 emoji 字体路径，可重复（或分号分隔）；前面的优先，"
                         "后面的只用来补前面缺的字形")
    ap.add_argument("--emoji-dx", type=float, default=0.06,
                    help="彩色 emoji 水平微调，单位 em（默认 0.06，正数右移）")
    ap.add_argument("--emoji-dy", type=float, default=-0.19,
                    help="彩色 emoji 垂直微调，单位 em（默认 -0.19，负数上移）")
    ap.add_argument("--no-emoji-color", action="store_true",
                    help="不启用彩色 emoji，退回单色线稿")
    ap.add_argument("--text-font", default=None,
                    help="正文字体文件，用于精确字宽（默认自动找 msyh.ttc）")
    ap.add_argument("--max-sec", type=float, default=0,
                    help="只处理前 N 秒（默认 0 = 全部）")
    ap.add_argument("--keep-tags", action="store_true",
                    help="保留抖音 [表情] 代码")
    args = ap.parse_args()

    # ---- 载入字体 ----
    emoji_fonts, metrics = [], None
    if HAVE_ASS_EMOJI:
        if not args.no_emoji_color:
            paths = []
            for v in (args.emoji_font or []):
                paths.extend(p.strip() for p in v.replace(",", ";").split(";") if p.strip())
            if not paths:
                auto = find_first(DEFAULT_EMOJI_FONTS)
                if auto:
                    paths = [auto]
                # 主字体缺的字形从补缺字体里找（Win11 的 Segoe 补 🪜 之类）
                for extra in DEFAULT_EMOJI_EXTRA:
                    p = os.path.normpath(extra)
                    if os.path.isfile(p) and p not in paths:
                        paths.append(p)
            if not paths:
                print("⚠️ 没找到彩色 emoji 字体（seguiemj.ttf），退回单色线稿")
            for p in paths:
                try:
                    emoji_fonts.append(AssEmojiFont(p))
                    print(f"彩色 emoji 字体: {p}")
                except Exception as exc:
                    print(f"⚠️ 跳过 {p}：{exc}")
            # 单色兜底：彩色字体都没有的字形，用 Noto Emoji 的轮廓画白色线稿
            for mp in DEFAULT_MONO_FONTS:
                mp = os.path.normpath(mp)
                if os.path.isfile(mp):
                    try:
                        emoji_fonts.append(MonoEmojiFont(mp))
                        print(f"单色兜底字体: {mp}")
                    except Exception as exc:
                        print(f"⚠️ 单色字体跳过 {mp}：{exc}")
                    break

            if not emoji_fonts:
                print("⚠️ 彩色 emoji 不可用，退回单色线稿")

        tpath = args.text_font or find_first(DEFAULT_TEXT_FONTS)
        if tpath:
            try:
                metrics = TextMetrics(tpath)
                print(f"正文度量字体: {tpath}（{metrics.family}）")
                if metrics.family and metrics.family != args.font:
                    print(f"⚠️ 度量字体 {metrics.family!r} 与字幕字体 {args.font!r} 不一致，"
                          f"emoji 定位可能偏移")
            except Exception as exc:
                print(f"⚠️ 读取正文度量失败（{exc}），字宽改用估算值")
    else:
        print(f"⚠️ 未启用彩色 emoji（{_IMPORT_ERROR}），用单色线稿")

    print(f"读取 {args.input}")
    items = load(args.input, args.max_sec, args.keep_tags)
    print(f"  弹幕 {len(items)} 条")

    bg_alpha = 255 - int(args.bg_opacity / 100.0 * 255.0 + 0.5)
    bg = f"&H{bg_alpha:02X}000000"
    title = "彩色" if emoji_fonts else "单色"
    header = f"""[Script Info]
Title: 弹幕（{title} emoji）
ScriptType: v4.00+
WrapStyle: 2
ScaledBorderAndShadow: yes
PlayResX: {RES_X}
PlayResY: {RES_Y}

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: StackBg,{args.font},{args.font_size},&H00000000,&H000000FF,&H00000000,&H00000000,0,0,0,0,100,100,0,0,1,0,0,7,0,0,0,1
Style: StackDanmaku,{args.font},{args.font_size},&H00FFFFFF,&H000000FF,{bg},&H00000000,0,0,0,0,100,100,0,0,1,0,0,1,0,0,0,1
Style: StackEmoji,{args.font},{args.font_size},&H00FFFFFF,&H000000FF,&H00000000,&H00000000,0,0,0,0,100,100,0,0,1,0,0,7,0,0,0,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""

    lines_out, n_emoji = build(items, args, emoji_fonts, metrics)
    print(f"  生成 {len(lines_out)} 行字幕，矢量 emoji {n_emoji} 个（含白色线稿）")

    out_path = args.output
    if not out_path:
        base = os.path.splitext(os.path.basename(args.input))[0]
        base = base.replace(".danmaku", "")
        tag = "彩色emoji" if emoji_fonts else "线稿emoji"
        out_path = os.path.join(os.path.dirname(args.input), f"{base}_{tag}.ass")

    out_dir = os.path.dirname(out_path)
    if out_dir:
        os.makedirs(out_dir, exist_ok=True)
    with open(out_path, "w", encoding="utf-8") as f:
        f.write(header)
        f.write("\n".join(lines_out) + "\n")

    print(f"\n✅ 已生成: {out_path}")
    print(f"   大小 {os.path.getsize(out_path)/1024/1024:.2f} MB")
    print("\n提示: 用 ffmpeg 烧录时 PlayRes 必须与视频分辨率一致，否则 emoji 会被拉伸。")


if __name__ == "__main__":
    main()
