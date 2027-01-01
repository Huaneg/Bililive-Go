#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
扫描录制目录下的 MP4，做解码完整性检查，自动挑出「播放会花屏/马赛克」的坏文件。

原理：
    花屏/马赛克 = 解码错误。所以用 `ffmpeg -v error -i 文件 -f null -` 完整解码一遍，
    统计报错行数即可判定：0 = 正常，>0 = 有问题（并给出错误样例）。

用法：
    # 扫描单个目录（UNC 路径或群晖容器内路径都行）
    python scripts/verify_mp4.py "\\\\D3-08\\wd 18t\\录播\\抖音"

    # 递归扫描子目录
    python scripts/verify_mp4.py "\\\\D3-08\\wd 18t\\录播" --recursive

    # 只测最近 N 天的文件（默认全部）
    python scripts/verify_mp4.py "\\\\D3-08\\wd 18t\\录播\\抖音" --days 7

    # 完整解码（慢，但最彻底）；默认只抽测开头/中间/结尾各 60 秒
    python scripts/verify_mp4.py "目录" --full

    # 只看结果汇总，不显示错误样例
    python scripts/verify_mp4.py "目录" --quiet

输出：
    ✅ 正常 / ⚠️ 有解码错误 / ❌ 无法探测
    最后给出「问题文件清单」，可直接拿去排查。

注意：
    需要 paramiko（用系统 Python 跑），NAS 密码默认 123456，可用环境变量 NAS_PASS 覆盖。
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
    sys.exit('❌ 缺少 paramiko，请用系统 Python：\n   "C:/Program Files/Python313/python.exe" scripts/verify_mp4.py ...')

NAS_HOST = os.environ.get("NAS_HOST", "192.168.31.31")
NAS_USER = os.environ.get("NAS_USER", "nas")
NAS_PASS = os.environ.get("NAS_PASS", "123456")
DOCKER = "/usr/local/bin/docker"
CONTAINER = "bililive-go"
FFMPEG = "/opt/bililive/tools/linux/amd64/ffmpeg/n8.1-latest/bin/ffmpeg"
FFPROBE = "/opt/bililive/tools/linux/amd64/ffmpeg/n8.1-latest/bin/ffprobe"


def to_container_path(p):
    """把 Windows UNC / 盘符路径转换为群晖容器内路径"""
    p = p.replace("\\", "/").rstrip("/")
    # \\D3-08\wd 18t\...  →  /volume2/WD 18T/...
    for unc, mount in [
        ("//D3-08/wd 18t", "/volume2/WD 18T"),
        ("//D3-08/volume2", "/volume2"),
        ("//D3-08/volume1", "/volume1"),
    ]:
        if p.lower().startswith(unc.lower()):
            rest = p[len(unc):].lstrip("/")
            return mount + ("/" + rest if rest else "")
    if p.startswith("//"):
        # 其它共享：去掉主机名
        parts = p.split("/", 3)
        return "/" + (parts[3] if len(parts) > 3 else "")
    return p


class Nas:
    def __init__(self):
        self.cli = paramiko.SSHClient()
        self.cli.set_missing_host_key_policy(paramiko.AutoAddPolicy())
        self.cli.connect(NAS_HOST, port=22, username=NAS_USER, password=NAS_PASS,
                         timeout=15, look_for_keys=False, allow_agent=False)

    def run(self, cmd, timeout=300):
        _in, out, err = self.cli.exec_command(cmd, timeout=timeout)
        return out.read().decode("utf-8", "replace").strip()

    def dexec(self, args, timeout=300):
        """在容器里执行 ffmpeg/ffprobe（参数直传，不经 shell 二次解析）"""
        return self.run(f"echo '{NAS_PASS}' | sudo -S {DOCKER} exec {CONTAINER} {args} 2>&1",
                        timeout=timeout)

    def close(self):
        self.cli.close()


def ffprobe_meta(nas, path):
    out = nas.dexec(f'{FFPROBE} -v error -show_entries "format=duration" '
                    f'-select_streams v:0 -show_entries stream=codec_name,width,height,'
                    f'start_time,nb_frames -of default=noprint_wrappers=1 "{path}"', timeout=120)
    meta = {}
    for ln in out.splitlines():
        if "Password:" in ln or "=" not in ln:
            continue
        k, v = ln.split("=", 1)
        meta[k.strip()] = v.strip()
    return meta


def check_decode(nas, path, duration, full=False, segment=60):
    """解码检查，返回 (错误行数, 错误样例列表)"""
    if full or not duration or duration <= segment * 3:
        # 全量解码
        out = nas.dexec(f'{FFMPEG} -v error -i "{path}" -f null -', timeout=3600)
    else:
        # 抽测：开头 / 中间 / 结尾各 segment 秒
        errors = []
        points = [0, max(0, duration / 2 - segment / 2), max(0, duration - segment)]
        for st in points:
            out = nas.dexec(
                f'{FFMPEG} -v error -ss {st:.0f} -t {segment} -i "{path}" -f null -',
                timeout=900)
            errors.extend(out.splitlines())
        out = "\n".join(errors)
    lines = [ln for ln in out.splitlines() if ln.strip() and "Password:" not in ln]
    return len(lines), lines[:3]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("dir", help="目录（UNC 路径或群晖路径）")
    ap.add_argument("--recursive", "-r", action="store_true", help="递归子目录")
    ap.add_argument("--days", type=int, default=0, help="只看最近 N 天修改的文件")
    ap.add_argument("--full", action="store_true", help="完整解码（默认抽测三段）")
    ap.add_argument("--quiet", "-q", action="store_true", help="不打印错误样例")
    args = ap.parse_args()

    root = to_container_path(args.dir)
    print(f"扫描目录（容器内）：{root}")
    if args.full:
        print("模式：完整解码（慢）")
    else:
        print("模式：抽测开头/中间/结尾各 60 秒（更快；要彻底请加 --full）")

    nas = Nas()
    try:
        # 列出文件（用 find，带 mtime 过滤）
        mtime_filter = ""
        if args.days > 0:
            mtime_filter = f"-mtime -{args.days} "
        depth = "" if args.recursive else "-maxdepth 1 "
        out = nas.run(f"echo '{NAS_PASS}' | sudo -S bash -c "
                      f"'find \"{root}\" {depth}{mtime_filter}-name \"*.mp4\" -size +1M "
                      f"-printf \"%T@|%s|%p\\n\" 2>/dev/null | sort -t\"|\" -k1 -r' 2>&1")
        files = []
        for ln in out.splitlines():
            parts = ln.split("|", 2)
            if len(parts) != 3:
                continue
            try:
                ts = float(parts[0])
            except ValueError:
                continue
            files.append((ts, int(parts[1]), parts[2]))

        if not files:
            print("❌ 没找到 MP4 文件")
            return

        print(f"找到 {len(files)} 个 MP4（>1MB），开始检查...\n")
        bad, ok, unknown = [], 0, []
        t0 = time.time()

        for i, (ts, size, path) in enumerate(files, 1):
            name = os.path.basename(path)
            size_gb = size / 1024 / 1024 / 1024
            mt = time.strftime("%m-%d %H:%M", time.localtime(ts))
            print(f"[{i}/{len(files)}] {mt} {size_gb:5.2f}GB {name[:60]}", end="", flush=True)

            meta = ffprobe_meta(nas, path)
            if not meta.get("duration") and not meta.get("codec_name"):
                print("  ❌ 无法探测（文件损坏或无视频流）")
                unknown.append((name, path))
                continue
            try:
                dur = float(meta.get("duration", 0) or 0)
            except ValueError:
                dur = 0

            err_cnt, samples = check_decode(nas, path, dur, full=args.full)

            # start_time 检查：实测发现「解码无错但播放花屏」的文件，特征是 start_time ≠ 0
            # （部分播放器/硬件解码器对非零起始时间戳处理有 bug）
            st_raw = meta.get("start_time", "0")
            try:
                st = abs(float(st_raw))
            except ValueError:
                st = 0.0
            suspicious = st > 0.001

            if err_cnt == 0 and not suspicious:
                print("  ✅ 正常")
                ok += 1
            elif err_cnt == 0 and suspicious:
                print(f"  ⚠️ 解码无错，但 start_time={st_raw}（非零，可能播放花屏）")
                bad.append((name, path, 0, [], meta))
            else:
                print(f"  ⚠️ {err_cnt} 条解码错误")
                bad.append((name, path, err_cnt, samples, meta))
                if not args.quiet:
                    for s in samples:
                        print(f"        {s[:130]}")

        # 汇总
        print(f"\n{'=' * 78}")
        print(f"检查完成，耗时 {time.time() - t0:.0f}s")
        print(f"  ✅ 正常     {ok}")
        print(f"  ⚠️ 有问题   {len(bad)}")
        print(f"  ❌ 无法探测 {len(unknown)}")

        if bad:
            print(f"\n{'=' * 78}\n问题文件清单（建议保留原文件以便排查）：")
            for name, path, cnt, _s, meta in bad:
                tag = f"[{cnt} 解码错误]" if cnt else "[start_time 非零]"
                print(f"\n  {tag} {name}")
                print(f"     路径: {path}")
                print(f"     视频: {meta.get('codec_name')} {meta.get('width')}x{meta.get('height')} "
                      f"start_time={meta.get('start_time')} frames={meta.get('nb_frames')}")
            print("\n👉 排查方法见 docs/ISSUE-flv转mp4花屏.md")
        if unknown:
            print(f"\n无法探测的文件：")
            for name, path in unknown:
                print(f"  {name}\n     {path}")
    finally:
        nas.close()


if __name__ == "__main__":
    main()
