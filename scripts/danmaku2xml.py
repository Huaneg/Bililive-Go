#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
把弹幕原始记录（.danmaku.jsonl）转换成 B站标准弹幕 XML。

用途：
    程序录制时默认额外保存 `<视频名>.danmaku.jsonl`（每行一条 JSON，含全部原始字段）。
    本脚本把它转成 B站播放器/弹弹play/PotPlayer 等能直接加载的 XML 弹幕。

用法：
    python scripts/danmaku2xml.py <输入.danmaku.jsonl> [输出.xml]
    python scripts/danmaku2xml.py 260821-120000-某某-标题.danmaku.jsonl
    # 不指定输出时，自动生成同名 .xml

B站 XML 的 <d p="..."> 字段顺序（9 段，逗号分隔）：
    视频内时间(秒) , 模式(1滚动/4底部/5顶部) , 字号 , 颜色(十进制RGB) ,
    发送时间(unix秒) , 弹幕池(0普通/1字幕) , 发送人hash , 数据库ID , 重量
"""
import sys
import json
import zlib
import os


def user_hash(name: str) -> str:
    """用 crc32 生成稳定的 8 位十六进制发送人标识（B站原值无法还原，仅作区分）。"""
    if not name:
        return "00000000"
    return format(zlib.crc32(name.encode("utf-8")) & 0xFFFFFFFF, "08x")


def parse_recv_at(rec: dict, fallback_ts: float) -> int:
    """从 recv_at 取 unix 秒，失败时用 0。"""
    s = rec.get("recv_at") or ""
    if not s:
        return 0
    # 形如 2026-10-21T17:54:58.123456789+08:00
    try:
        from datetime import datetime
        # 去掉纳秒部分（Python 只支持到微秒）
        if "." in s:
            head, rest = s.split(".", 1)
            # rest: 123456789+08:00
            frac, _, tz = rest.partition("+")
            frac = (frac[:6]).ljust(6, "0")
            s2 = f"{head}.{frac}" + (f"+{tz}" if tz else "")
        else:
            s2 = s
        return int(datetime.fromisoformat(s2).timestamp())
    except Exception:
        return 0


def convert(src_path: str, dst_path: str) -> tuple:
    count = 0
    skipped = 0
    with open(src_path, "r", encoding="utf-8", errors="replace") as fin, \
            open(dst_path, "w", encoding="utf-8", newline="\n") as fout:
        fout.write('<?xml version="1.0" encoding="UTF-8"?>\n<i>\n')
        fout.write("  <chatserver>chat.bilibili.com</chatserver>\n")
        fout.write("  <chatid>0</chatid>\n")
        fout.write("  <mission>0</mission>\n")
        fout.write("  <maxlimit>0</maxlimit>\n")
        fout.write("  <state>0</state>\n")
        fout.write("  <real_name>0</real_name>\n")
        fout.write("  <source>k-v</source>\n")

        for line in fin:
            line = line.strip()
            if not line:
                continue
            try:
                rec = json.loads(line)
            except json.JSONDecodeError:
                skipped += 1
                continue
            # 目前只导出弹幕（礼物/SC/上舰不属于 B站 XML 弹幕类型）
            if rec.get("kind") != "danmaku":
                skipped += 1
                continue
            try:
                ts = float(rec.get("ts", 0))
            except (TypeError, ValueError):
                ts = 0.0
            if ts < 0:
                ts = 0.0
            color = int(rec.get("color") or 16777215)
            if color <= 0:
                color = 16777215
            uname = rec.get("user") or ""
            text = (rec.get("text") or "").replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
            unix_ts = parse_recv_at(rec, ts)
            seq = int(rec.get("seq") or 0)
            p = f"{ts:.3f},1,25,{color},{unix_ts},0,{user_hash(uname)},{seq},0"
            fout.write(f'  <d p="{p}">{text}</d>\n')
            count += 1

        fout.write("</i>\n")
    return count, skipped


def main():
    if len(sys.argv) < 2:
        print(__doc__)
        sys.exit(1)
    src = sys.argv[1]
    if not os.path.isfile(src):
        sys.stderr.write(f"文件不存在: {src}\n")
        sys.exit(1)
    dst = sys.argv[2] if len(sys.argv) > 2 else os.path.splitext(src)[0] + ".xml"
    if dst.endswith(".jsonl"):
        dst = dst[: -len(".jsonl")] + ".xml"

    count, skipped = convert(src, dst)
    print(f"✅ 已转换：{src}")
    print(f"   → {dst}")
    print(f"   弹幕 {count} 条（跳过 {skipped} 条非弹幕记录）")


if __name__ == "__main__":
    main()
