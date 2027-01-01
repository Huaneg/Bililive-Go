#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""check_emoji_font.py —— 判断一个彩色字体能不能喂给 danmaku_to_ass.py

用法：
    python scripts/check_emoji_font.py "C:\\path\\to\\font.ttf"
    python scripts/check_emoji_font.py font.ttf --jsonl "xxx.danmaku.jsonl"

硬性条件（libass 只认这一种）：
    COLR 版本必须是 **0**，而且轮廓必须在 **glyf** 表里（TrueType 轮廓）。

不行的格式：
    · COLR v1      —— libass 的 \\p1 绘图表达不了图形树（渐变、变换）
    · CBDT/CBLC    —— 位图字体（Noto Color Emoji 就是），libass 不加载位图
    · SVG 表       —— libass 不解析
    · sbix         —— Apple 的位图格式，同上

注意：格式合格 ≠ 覆盖够。Windows 10 自带的 Segoe UI Emoji 是 Version 1.29
（© 2018，2786 个彩色字形），只覆盖到 Emoji 12 上下；🪜(13.0)、🥹(14.0)、
🪹(14.0) 都不在里面。
"""
import argparse
import json
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from ass_emoji import HAVE_FONTTOOLS

EMOJI_RE = re.compile(
    "([\U0001F300-\U0001FAFF\U00002600-\U000027BF\U0001F000-\U0001F2FF]"
    "(?:\uFE0F)?(?:\u200D[\U0001F300-\U0001FAFF\U00002600-\U000027BF\U0001F000-\U0001F2FF](?:\uFE0F)?)*"
    "(?:[\U0001F3FB-\U0001F3FF])?)")


def main():
    ap = argparse.ArgumentParser(description="检查彩色字体能否用于 ASS 矢量 emoji")
    ap.add_argument("font", help="字体文件路径（.ttf/.otf/.ttc）")
    ap.add_argument("--jsonl", help="顺带统计该记录文件里的 emoji 覆盖率")
    ap.add_argument("--face", type=int, default=0, help="ttc 里的第几个字形集（默认 0）")
    args = ap.parse_args()

    if not HAVE_FONTTOOLS:
        sys.exit("需要 fontTools：pip install fonttools")

    from fontTools.ttLib import TTFont

    path = args.font
    if not os.path.isfile(path):
        sys.exit(f"文件不存在: {path}")

    f = TTFont(path, fontNumber=args.face, lazy=True)
    tables = set(f.keys())
    print(f"文件    : {path}  ({os.path.getsize(path)/1024/1024:.2f} MB)")
    print(f"字体名  : {f['name'].getDebugName(4) or '?'}  版本 {f['name'].getDebugName(5) or '?'}")
    print(f"表      : {'glyf' if 'glyf' in tables else 'CFF' if 'CFF ' in tables else '?'}  "
          f"COLR={'有' if 'COLR' in tables else '无'}  "
          f"CPAL={'有' if 'CPAL' in tables else '无'}  "
          f"CBDT={'有' if 'CBDT' in tables else '无'}  "
          f"SVG={'有' if 'SVG ' in tables else '无'}")

    ok = True
    if "COLR" not in tables:
        print("\n❌ 没有 COLR 表 —— 这不是彩色字体")
        ok = False
    else:
        ver = f["COLR"].version
        print(f"COLR    : v{ver}")
        if ver != 0:
            print(f"\n❌ COLR v{ver} —— libass 只支持 v0，这个用不了")
            ok = False
        elif "glyf" not in tables:
            print("\n❌ 轮廓不在 glyf 表里 —— 本工具只支持 TrueType 轮廓")
            ok = False
        else:
            n = len(f["COLR"].ColorLayers)
            print(f"彩色字形: {n} 个")
            if n == 0:
                print("\n❌ COLR 表是空的")
                ok = False

    if "CBDT" in tables:
        print("⚠️ 这个字体还有 CBDT 位图表；如果 COLR 检查通过问题不大，"
              "否则 libass 会把它画成空白")

    if not ok:
        print("\n结论：❌ 不能用")
        return

    cmap = f.getBestCmap()
    colr = f["COLR"].ColorLayers
    probe = ["🪜", "🥹", "🪹", "💗", "😂", "🎉", "👍"]
    miss = [c for c in probe if not (cmap.get(ord(c[0])) and colr.get(cmap[ord(c[0])]))]
    print(f"\n抽查    : 缺 {' '.join(miss) if miss else '无'}")
    print("\n结论：✅ 格式可用（覆盖够不够见上）")

    if not args.jsonl:
        return
    if not os.path.isfile(args.jsonl):
        sys.exit(f"jsonl 不存在: {args.jsonl}")

    from collections import Counter
    raw = Counter()
    with open(args.jsonl, encoding="utf-8", errors="replace") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            try:
                r = json.loads(line)
            except json.JSONDecodeError:
                continue
            if r.get("kind") != "danmaku":
                continue
            for e in EMOJI_RE.findall(r.get("text") or ""):
                raw[e] += 1

    total = sum(raw.values())
    bad = {e: c for e, c in raw.items()
           if not (cmap.get(ord(e[0])) and colr.get(cmap[ord(e[0])]))}
    print(f"\n覆盖率    : {(total - sum(bad.values())) / total * 100:.2f}%  "
          f"({total} 次原始 emoji，缺 {sum(bad.values())} 次)")
    for e, c in sorted(bad.items(), key=lambda x: -x[1])[:15]:
        print(f"   ✗ U+{ord(e[0]):05X}  {c} 次")


if __name__ == "__main__":
    main()
