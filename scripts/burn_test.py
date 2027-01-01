#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
烧录测试：把 ASS 弹幕烧进视频的一小段，取回本地播放看效果。

用法：
    # 默认：用 U 版样式烧 60 秒（从第 100 秒开始）
    python scripts/burn_test.py

    # 指定视频 / ASS / 时长 / 起点
    python scripts/burn_test.py --ass "\\\\D3-08\\wd 18t\\录播\\抖音\\_弹幕样式测试\\U_0p5秒_12行_44号_双色.ass" --duration 60 --start 140

    # 多个 ASS 一起烧（每个 60 秒），快速横向对比
    python scripts/burn_test.py --all

    # 降分辨率加速（J1900 软编慢，着急时用）
    python scripts/burn_test.py --duration 60 --scale 540

要点：
    · 容器里原本没有任何字体，所以要先有字体目录 /srv/bililive/fonts
      （宿主机 /volume1/docker/bililive/Videos/fonts，已放 msyh.ttc + simhei.ttf）
    · 烧录用 ffmpeg 的 ass 滤镜 + fontsdir 参数指定字体目录
    · 输出取回到本地 downloads 目录，方便直接播放
"""
import os
import sys
import time
import argparse

os.environ.setdefault("HOME", r"C:\Users\huaneg\Downloads\bililive-go-master (2)\.workbuddy\no_home")
os.environ.setdefault("USERPROFILE", os.environ["HOME"])

try:
    import paramiko
except ImportError:
    sys.exit('❌ 需要 paramiko，请用系统 Python 运行')

NAS_HOST = os.environ.get("NAS_HOST", "192.168.31.31")
NAS_USER = os.environ.get("NAS_USER", "nas")
NAS_PASS = os.environ.get("NAS_PASS", "123456")
DOCKER = "/usr/local/bin/docker"
CONTAINER = "bililive-go"
FFMPEG = "/opt/bililive/tools/linux/amd64/ffmpeg/n8.1-latest/bin/ffmpeg"
FONTS_DIR = "/srv/bililive/fonts"

# 默认视频（抖音 葫芦相声社，1088x1920）
DEFAULT_VIDEO = ("/volume2/WD 18T/录播/抖音/葫芦相声社（贵和购物中心店）/"
                 "[SHANA]261022-101056-葫芦相声社（贵和购物中心店）-葫芦相声社（贵和购物中心店）正在直播.mp4")
DEFAULT_ASS = ("/volume2/WD 18T/录播/抖音/_弹幕样式测试/"
               "U_0p5秒_12行_44号_双色.ass")
ASS_DIR = "/volume2/WD 18T/录播/抖音/_弹幕样式测试"
LOCAL_OUT_DIR = os.path.join(os.path.expanduser("~"), "Downloads", "弹幕烧录测试")


class Nas:
    def __init__(self):
        self.cli = paramiko.SSHClient()
        self.cli.set_missing_host_key_policy(paramiko.AutoAddPolicy())
        self.cli.connect(NAS_HOST, port=22, username=NAS_USER, password=NAS_PASS,
                         timeout=15, look_for_keys=False, allow_agent=False)

    def run(self, cmd, timeout=3600):
        _in, out, _err = self.cli.exec_command(cmd, timeout=timeout)
        return out.read().decode("utf-8", "replace").strip()

    def sudo(self, cmd, timeout=3600):
        return self.run(f"echo '{NAS_PASS}' | sudo -S {cmd} 2>&1", timeout=timeout)

    def dexec(self, args, timeout=3600):
        return self.sudo(f"{DOCKER} exec {CONTAINER} {args}", timeout=timeout)

    def close(self):
        self.cli.close()


def burn_one(nas, video, ass_path, duration, start, scale, crf, preset, label):
    """烧一段，返回 (本地路径, 耗时, 日志)"""
    # ASS 先拷进容器 /tmp 用简单名，避免中文和空格在滤镜参数里的转义地狱
    tmp_ass = "/tmp/burn_test.ass"
    out_remote = f"/tmp/burn_{label}.mp4"

    nas.sudo(f"{DOCKER} exec {CONTAINER} rm -f {tmp_ass} {out_remote}")
    # 从挂载目录拷进容器内（ASS 在 /volume2，容器里同路径可见）
    nas.dexec(f'cp "{ass_path}" {tmp_ass}')

    vf = f"ass={tmp_ass}:fontsdir={FONTS_DIR}"
    scale_arg = f"-vf {vf},scale={scale}:-2" if scale else f"-vf {vf}"
    if scale:
        vf_full = f"{scale_arg}"
    else:
        vf_full = f"-vf {vf}"

    cmd = (f'-y -ss {start} -t {duration} -i "{video}" {vf_full} '
           f'-c:v libx264 -preset {preset} -crf {crf} -pix_fmt yuv420p '
           f'-c:a copy {out_remote}')

    print(f"  烧录中（{duration}s，preset={preset}"
          + (f"，缩放到 {scale}px" if scale else "") + "）...")
    t0 = time.time()
    log = nas.dexec(f"{FFMPEG} {cmd}", timeout=3600)
    elapsed = time.time() - t0

    # 取回本地（base64 走 exec 通道，群晖没开 SFTP）
    b64 = nas.sudo(f"bash -c 'base64 -w0 {out_remote} 2>/dev/null'", timeout=1800)
    b64 = b64.replace("Password:", "").strip()
    os.makedirs(LOCAL_OUT_DIR, exist_ok=True)
    local_path = os.path.join(LOCAL_OUT_DIR, f"burn_{label}.mp4")
    if len(b64) > 1000:
        import base64
        with open(local_path, "wb") as f:
            f.write(base64.b64decode(b64))
        size_mb = os.path.getsize(local_path) / 1024 / 1024
        print(f"  ✅ 已取回：{local_path}  ({size_mb:.1f} MB, 耗时 {elapsed:.0f}s)")
    else:
        local_path = None
        print(f"  ❌ 取回失败: {b64[:200]}")

    nas.dexec(f"rm -f {out_remote}")
    return local_path, elapsed, log


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--video", default=DEFAULT_VIDEO)
    ap.add_argument("--ass", default=DEFAULT_ASS)
    ap.add_argument("--duration", type=int, default=60)
    ap.add_argument("--start", type=float, default=140, help="从第几秒开始（默认 140，弹幕密集段）")
    ap.add_argument("--scale", type=int, default=0, help="输出宽度，0=原分辨率（缩到 540 可大幅加速）")
    ap.add_argument("--crf", type=int, default=23)
    ap.add_argument("--preset", default="ultrafast")
    ap.add_argument("--all", action="store_true", help="把 _弹幕样式测试 目录下所有 .ass 各烧一段")
    args = ap.parse_args()

    nas = Nas()
    try:
        print(f"视频：{os.path.basename(args.video)}")
        print(f"字体：{FONTS_DIR}")
        # 确认字体可见
        fonts = nas.dexec(f"ls {FONTS_DIR}")
        print(f"  容器内字体：{fonts.replace(chr(10), ', ')}")
        print(f"输出目录：{LOCAL_OUT_DIR}\n")

        if args.all:
            listing = nas.sudo(f'bash -c \'ls "{ASS_DIR}"/*.ass 2>/dev/null\'')
            asses = [ln for ln in listing.splitlines() if ln.strip().endswith(".ass")]
            # 只挑最近关心的几个版本，避免烧太多
            pick = [a for a in asses if any(k in os.path.basename(a) for k in (
                "U_0p5秒_12行_44号", "U1_", "U2_", "X3_", "X2_", "P_整秒"))]
            asses = pick or asses[:3]
            print(f"共 {len(asses)} 个样式，每个烧 {args.duration}s\n")
            results = []
            for a in asses:
                name = os.path.splitext(os.path.basename(a))[0]
                print(f"【{name}】")
                local, el, log = burn_one(nas, args.video, a, args.duration,
                                          args.start, args.scale, args.crf, args.preset, name)
                if log and ("Error" in log or "error" in log):
                    bad = [l for l in log.splitlines() if "rror" in l][:3]
                    for b in bad:
                        print(f"     ⚠️ {b[:160]}")
                results.append((name, local, el))
            print("\n===== 汇总 =====")
            for name, local, el in results:
                print(f"  {name}: {'✅ ' + local if local else '❌ 失败'}  ({el:.0f}s)")
        else:
            name = os.path.splitext(os.path.basename(args.ass))[0]
            local, el, log = burn_one(nas, args.video, args.ass, args.duration,
                                      args.start, args.scale, args.crf, args.preset, name)
            if log:
                errs = [l for l in log.splitlines() if "rror" in l or "font" in l.lower()][:5]
                for e in errs:
                    print(f"     {e[:170]}")
    finally:
        nas.close()


if __name__ == "__main__":
    main()
