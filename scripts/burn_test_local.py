#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
本地烧录测试（在本机 Windows 上跑，绝不用 NAS 编码！）
把 ASS 弹幕烧进视频的一小段，输出到 Downloads\\弹幕烧录测试\\

依赖：imageio-ffmpeg 自带的 ffmpeg（已装），带 libass + fontconfig
字体：直接用 Windows 系统字体（微软雅黑等），无需额外配置

用法：
    python scripts/burn_test_local.py                    # 默认几个样式各烧 60 秒
    python scripts/burn_test_local.py --duration 30
    python scripts/burn_test_local.py --ass "某文件.ass"  # 只烧指定 ASS
    python scripts/burn_test_local.py --list             # 列出测试目录下的样式
"""
import os
import sys
import time
import shutil
import argparse
import subprocess

try:
    import imageio_ffmpeg
except ImportError:
    sys.exit("❌ 缺少 imageio-ffmpeg：pip install imageio-ffmpeg")

FFMPEG = imageio_ffmpeg.get_ffmpeg_exe()

# 视频（NAS 走 SMB 直读，只 seek 到需要的片段，不会整文件传输）
DEFAULT_VIDEO = (r"\\D3-08\wd 18t\录播\抖音\葫芦相声社（贵和购物中心店）"
                 r"\[SHANA]261022-101056-葫芦相声社（贵和购物中心店）-葫芦相声社（贵和购物中心店）正在直播.mp4")
ASS_DIR = r"\\D3-08\wd 18t\录播\抖音\_弹幕样式测试"
WORK_DIR = r"C:\temp\burn_test"
OUT_DIR = os.path.join(os.path.expanduser("~"), "Downloads", "弹幕烧录测试")

# 默认挑这几个对比：当前选中样式 / 背景方案 / 透明度验证
DEFAULT_PICKS = [
    "U_0p5秒_12行_44号_双色",
    "X3_区域半透明黑块",
    "X2_粗描边无背景",
    "U4_行距16_背景20%",
]


def list_styles():
    if not os.path.isdir(ASS_DIR):
        print(f"❌ 目录不存在: {ASS_DIR}")
        return []
    files = [f for f in os.listdir(ASS_DIR) if f.lower().endswith(".ass")]
    files.sort()
    print(f"可用样式（{len(files)} 个）：")
    for f in files:
        print(f"  {f}")
    return files


def burn(ass_src, video, duration, start, crf, preset, scale=0):
    os.makedirs(WORK_DIR, exist_ok=True)
    os.makedirs(OUT_DIR, exist_ok=True)

    name = os.path.splitext(os.path.basename(ass_src))[0]
    # 复制到纯英文工作路径，避免 ffmpeg 滤镜参数里的中文/空格转义问题
    local_ass = os.path.join(WORK_DIR, "current.ass")
    shutil.copy2(ass_src, local_ass)

    out_file = os.path.join(OUT_DIR, f"{name}.mp4")
    vf = "ass=current.ass" + (f",scale={scale}:-2" if scale else "")

    cmd = [
        FFMPEG, "-y", "-hide_banner", "-loglevel", "error",
        "-ss", str(start), "-t", str(duration),
        "-i", video,
        "-vf", vf,
        "-c:v", "libx264", "-preset", preset, "-crf", str(crf),
        "-pix_fmt", "yuv420p", "-c:a", "copy",
        out_file,
    ]
    print(f"  烧录 {duration}s ...", end="", flush=True)
    t0 = time.time()
    r = subprocess.run(cmd, cwd=WORK_DIR, capture_output=True)
    el = time.time() - t0

    if r.returncode != 0:
        err = r.stderr.decode("utf-8", "replace")
        print(f"  ❌ 失败")
        for ln in err.splitlines()[:5]:
            print(f"     {ln[:160]}")
        return None, el

    size_mb = os.path.getsize(out_file) / 1024 / 1024
    print(f"  ✅ {el:.1f}s  ({size_mb:.0f} MB)  →  {out_file}")
    return out_file, el


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--video", default=DEFAULT_VIDEO)
    ap.add_argument("--ass", help="只烧这一个 ASS 文件")
    ap.add_argument("--duration", type=int, default=60)
    ap.add_argument("--start", type=float, default=140, help="起始秒（默认 140，弹幕密集段）")
    ap.add_argument("--crf", type=int, default=23)
    ap.add_argument("--preset", default="ultrafast")
    ap.add_argument("--scale", type=int, default=0, help="输出宽度，0=原分辨率")
    ap.add_argument("--list", action="store_true", help="列出可用样式")
    args = ap.parse_args()

    if args.list:
        list_styles()
        return

    print(f"ffmpeg: {FFMPEG}")
    print(f"输出目录: {OUT_DIR}\n")

    targets = []
    if args.ass:
        targets = [args.ass]
    else:
        for pick in DEFAULT_PICKS:
            p = os.path.join(ASS_DIR, pick + ".ass")
            if os.path.isfile(p):
                targets.append(p)
            else:
                print(f"⚠️ 跳过（不存在）: {pick}.ass")

    if not targets:
        sys.exit("❌ 没有可烧的 ASS")

    results = []
    for a in targets:
        print(f"【{os.path.splitext(os.path.basename(a))[0]}】")
        out, el = burn(a, args.video, args.duration, args.start, args.crf, args.preset, args.scale)
        results.append((os.path.basename(a), out, el))

    print("\n" + "=" * 60)
    ok = sum(1 for _, o, _ in results if o)
    print(f"完成 {ok}/{len(results)} 个，总耗时 {sum(e for _, _, e in results):.0f}s")
    print(f"打开目录看效果：{OUT_DIR}")


if __name__ == "__main__":
    main()
