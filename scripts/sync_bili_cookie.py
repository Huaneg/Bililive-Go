#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
B站 Cookie 自动同步工具 —— 解决"Cookie 老是失效、每次都要手动复制"的问题。

原理：
    用一个**独立的 Playwright 浏览器 profile**（目录 .bili-profile/）保存 B站登录态。
    你在里面扫码登录一次，之后脚本每次运行都会：
        1) 启动该 profile 访问 bilibili.com
        2) B站据此续期 Cookie（活跃会话不会自然过期）
        3) 读出 Cookie 并推送到群晖上的 bililive-go
    所以只要你不在别处把 B站登录顶掉，就不需要再手动复制 Cookie。

用法：
    # 首次：弹出浏览器，扫码登录 B站（只需一次）
    python scripts/sync_bili_cookie.py --login

    # 日常：无界面同步（可挂到 Windows 计划任务，每天跑一次）
    python scripts/sync_bili_cookie.py

    # 只看当前登录状态，不推送
    python scripts/sync_bili_cookie.py --check

常用参数：
    --login         弹出浏览器供扫码登录
    --check         仅检查登录状态与 Cookie 有效期
    --headless      强制后台运行（--login 时不建议）
    --no-push       不推送到群晖
    --profile DIR   自定义 profile 目录

环境变量（可选）：
    BILILIVE_URL    程序地址，默认 http://192.168.31.31:8080
"""
import os
import sys
import json
import time
import argparse
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEFAULT_PROFILE = os.path.join(ROOT, ".bili-profile")
DEFAULT_URL = os.environ.get("BILILIVE_URL", "http://192.168.31.31:8080")

# 只同步这些字段：核心登录凭证 + 设备指纹 + 票据。
# 刻意不整包搬运——B站 Cookie 里有很多含引号/空格的字段（如 bmg_af_sc={"..."}），
# Go 的 http.Cookie 解析会丢弃它们，甚至影响整串解析，所以保持干净。
WANTED = [
    "SESSDATA", "bili_jct", "DedeUserID", "DedeUserID__ckMd5", "sid",
    "buvid3", "buvid4", "buvid_fp", "b_nut", "_uuid",
    "bili_ticket", "bili_ticket_expires",
    "CURRENT_QUALITY", "LIVE_BUVID", "bsource",
]


def log(msg):
    print(msg, flush=True)


def parse_sessdata_exp(cookie_str: str):
    """从 SESSDATA 解析编码的过期时间（第 2 段为 unix 秒）"""
    from datetime import datetime
    for part in cookie_str.split(";"):
        part = part.strip()
        if not part.startswith("SESSDATA="):
            continue
        val = part[len("SESSDATA="):]
        segs = val.split("%2C")
        if len(segs) >= 2:
            try:
                return datetime.fromtimestamp(int(segs[1]))
            except Exception:
                return None
    return None


def extract_cookies(context, domain="https://live.bilibili.com"):
    """从浏览器上下文提取 B站 Cookie 并拼成 header 字符串"""
    raw = context.cookies([domain, "https://www.bilibili.com"])
    kv = {}
    for c in raw:
        host = c.get("domain", "")
        if "bilibili.com" not in host:
            continue
        name, value = c.get("name"), c.get("value")
        if not name or value is None:
            continue
        # 跳过会干扰 Go 解析的脏值
        if '"' in str(value) or "\n" in str(value):
            continue
        kv[name] = value

    ordered = [f"{k}={kv[k]}" for k in WANTED if k in kv]
    # 兜底：把其它短小且干净的字段也带上（有些设备指纹字段名不固定）
    for k, v in kv.items():
        if k in WANTED:
            continue
        if len(v) <= 200 and all(ch not in v for ch in '"\n'):
            ordered.append(f"{k}={v}")
    return "; ".join(ordered) + ";" if ordered else ""


def check_login(page):
    """用页面上下文请求 nav 接口，返回 (是否登录, 用户名, 大会员状态, 提示)"""
    try:
        resp = page.request.get("https://api.bilibili.com/x/web-interface/nav", timeout=20000)
        data = resp.json()
    except Exception as e:
        return False, "", 0, f"请求 nav 失败: {e}"
    if data.get("code") != 0:
        return False, "", 0, f"nav 返回 code={data.get('code')} {data.get('message')}"
    d = data.get("data") or {}
    if not d.get("isLogin"):
        return False, "", 0, "未登录"
    return True, d.get("uname", ""), d.get("vipStatus", 0), ""


def push_to_bililive(api_url: str, cookie_str: str):
    """把 Cookie 推送到 bililive-go 的配置接口"""
    payload = json.dumps({"cookies": {"live.bilibili.com": cookie_str}}).encode("utf-8")
    req = urllib.request.Request(
        f"{api_url.rstrip('/')}/api/config",
        data=payload,
        method="PATCH",
        headers={"Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            body = r.read().decode("utf-8", "replace")
    except Exception as e:
        return False, f"推送失败: {e}"
    try:
        j = json.loads(body)
        if j.get("err_no") == 0:
            return True, "推送成功"
        return False, f"推送返回异常: {body[:200]}"
    except Exception:
        return False, f"推送返回无法解析: {body[:200]}"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--login", action="store_true", help="弹出浏览器扫码登录")
    ap.add_argument("--check", action="store_true", help="仅检查，不推送")
    ap.add_argument("--headless", action="store_true", help="强制无界面")
    ap.add_argument("--no-push", action="store_true", help="不推送到群晖")
    ap.add_argument("--profile", default=DEFAULT_PROFILE)
    ap.add_argument("--url", default=DEFAULT_URL)
    args = ap.parse_args()

    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        sys.stderr.write("❌ 缺少 playwright：pip install playwright && python -m playwright install chromium\n")
        sys.exit(1)

    os.makedirs(args.profile, exist_ok=True)
    headless = False if args.login else True
    if args.headless:
        headless = True

    log(f"=== 浏览器 profile: {args.profile} ===")
    log(f"=== 模式: {'可见（登录）' if not headless else '后台（同步）'} ===")

    with sync_playwright() as p:
        context = p.chromium.launch_persistent_context(
            user_data_dir=args.profile,
            headless=headless,
            args=["--disable-blink-features=AutomationControlled"],
            viewport={"width": 1280, "height": 800},
        )
        try:
            page = context.pages[0] if context.pages else context.new_page()
            log("打开 bilibili.com ...")
            try:
                page.goto("https://www.bilibili.com", timeout=60000, wait_until="domcontentloaded")
            except Exception as e:
                log(f"⚠️ 打开首页失败（继续尝试 nav 校验）: {e}")

            ok, uname, vip, hint = check_login(page)

            # 首次登录：等用户扫码
            if not ok and args.login:
                log("")
                log("=" * 60)
                log("请在打开的浏览器里扫码登录 B站（扫码或账号密码都行）")
                log("登录完成后脚本会自动继续，最多等待 5 分钟 ...")
                log("=" * 60)
                deadline = time.time() + 300
                while time.time() < deadline:
                    time.sleep(3)
                    ok, uname, vip, hint = check_login(page)
                    if ok:
                        break
                    # 也检查页面本身是否已登录（用户可能还在操作）
                if not ok:
                    log(f"❌ 等待超时，仍未检测到登录（{hint}）")
                    return 1

            if not ok:
                log(f"❌ 当前 profile 未登录（{hint}）")
                log("   首次使用请运行：python scripts/sync_bili_cookie.py --login")
                return 2

            log(f"✅ 已登录：{uname}" + ("（大会员）" if vip else "（非大会员，原画可能受限）"))

            # 多停留一会儿，让 B站刷新/续期 Cookie
            try:
                page.goto("https://live.bilibili.com", timeout=30000, wait_until="domcontentloaded")
                time.sleep(2)
            except Exception:
                pass

            cookie_str = extract_cookies(context)
            if not cookie_str:
                log("❌ 未能提取到 Cookie")
                return 3

            log(f"✅ 提取到 Cookie（{len(cookie_str)} 字符）")
            exp = parse_sessdata_exp(cookie_str)
            if exp:
                days = (exp - __import__("datetime").datetime.now()).days
                log(f"   SESSDATA 编码有效期：{exp:%Y-%m-%d %H:%M}（还有 {days} 天）")

            if args.check or args.no_push:
                log("（已按参数跳过推送）")
                return 0

            ok2, msg = push_to_bililive(args.url, cookie_str)
            log(f"{'✅' if ok2 else '❌'} {msg}")
            if ok2:
                log("   提示：程序内正在录制的分段会在下次重连时使用新 Cookie")
            return 0 if ok2 else 4
        finally:
            try:
                context.close()
            except Exception:
                pass


if __name__ == "__main__":
    sys.exit(main())
