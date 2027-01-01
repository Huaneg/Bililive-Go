#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
bililive-go 一键部署到群晖（替代手工上传 + docker cp + 重启）

用法：
    ./scripts/deploy.sh                 # 推荐（自动挑选带 paramiko 的 Python）
    python scripts/deploy.py [-y]       # 直接调用；-y 跳过确认

环境变量（可选）：
    NAS_HOST   默认 192.168.31.31
    NAS_USER   默认 nas
    NAS_PASS   默认 123456
    NAS_DOCKER 默认 /usr/local/bin/docker
    BINARY     默认 dist/bililive-linux-amd64

流程：
    1) base64 分块（40KB/块）上传二进制到 /tmp（群晖 SFTP 不可用，只能走 SSH 通道）
    2) 备份容器内旧二进制为 /usr/bin/bililive-go.bak-MMDDhhmm
    3) docker cp 替换 + chmod +x
    4) docker restart + HTTP 健康检查 + 关键日志确认
"""
import os
import sys
import time
import base64
import argparse

try:
    import paramiko
except ImportError:
    sys.stderr.write(
        "❌ 缺少 paramiko。请用带 paramiko 的 Python 运行本脚本，例如：\n"
        '   "C:/Program Files/Python313/python.exe" scripts/deploy.py\n'
        "   或直接运行 ./scripts/deploy.sh（会自动挑选）\n"
    )
    sys.exit(1)

# ---------------- 配置 ----------------
NAS_HOST = os.environ.get("NAS_HOST", "192.168.31.31")
NAS_USER = os.environ.get("NAS_USER", "nas")
NAS_PASS = os.environ.get("NAS_PASS", "123456")
DOCKER = os.environ.get("NAS_DOCKER", "/usr/local/bin/docker")
CONTAINER = "bililive-go"

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BINARY = os.environ.get("BINARY", os.path.join(ROOT, "dist", "bililive-linux-amd64"))

CHUNK_SIZE = 40000          # base64 每块长度（300KB 会导致 SSH 连接被重置）
REMOTE_PART = "/tmp/bg_b64.part"
REMOTE_B64 = "/tmp/bg_new.b64"
REMOTE_BIN = "/tmp/bg_new_bin"


def log(msg):
    print(msg, flush=True)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("-y", "--yes", action="store_true", help="跳过确认")
    args = parser.parse_args()

    if not os.path.isfile(BINARY):
        log(f"❌ 未找到二进制：{BINARY}")
        log("   请先运行：./scripts/build.sh")
        sys.exit(1)

    size_mb = os.path.getsize(BINARY) / 1024 / 1024
    log(f"=== 待部署二进制：{BINARY} ({size_mb:.1f} MB) ===")
    log(f"=== 目标：{NAS_USER}@{NAS_HOST} 容器 {CONTAINER} ===")

    if not args.yes:
        ans = input("确认部署？会重启录制容器（正在录制的分段会正常结束）[y/N] ").strip().lower()
        if ans not in ("y", "yes"):
            log("已取消")
            return

    # ---- 连接 ----
    log("\n[1/5] 连接 SSH ...")
    cli = paramiko.SSHClient()
    cli.set_missing_host_key_policy(paramiko.AutoAddPolicy())
    cli.connect(
        NAS_HOST, port=22, username=NAS_USER, password=NAS_PASS,
        timeout=15, look_for_keys=False, allow_agent=False,
        banner_timeout=30, auth_timeout=30,
    )

    def run(cmd, timeout=60):
        _in, out, err = cli.exec_command(cmd, timeout=timeout)
        return out.read().decode("utf-8", "replace").strip()

    def sudo(cmd, timeout=60):
        return run(f"echo '{NAS_PASS}' | sudo -S {cmd} 2>&1", timeout=timeout)

    try:
        # ---- 上传 ----
        log("\n[2/5] 上传二进制（base64 分块，约 2-3 分钟）...")
        with open(BINARY, "rb") as f:
            b64 = base64.b64encode(f.read()).decode()

        run(f"rm -f {REMOTE_PART} {REMOTE_B64}")
        run(f"touch {REMOTE_PART} && chmod 666 {REMOTE_PART}")

        total = len(b64)
        for i in range(0, total, CHUNK_SIZE):
            run(f"echo '{b64[i:i + CHUNK_SIZE]}' >> {REMOTE_PART}")
            if i % (CHUNK_SIZE * 20) == 0:
                log(f"      {i}/{total}")

        log("      解码 ...")
        out = sudo(
            f"bash -c 'cp {REMOTE_PART} {REMOTE_B64} && base64 -d {REMOTE_B64} > {REMOTE_BIN} "
            f"&& chmod 755 {REMOTE_BIN} && ls -lh {REMOTE_BIN}'", timeout=300
        )
        log("      " + out.replace("Password: ", ""))

        # ---- 备份 + 替换 ----
        log("\n[3/5] 备份旧二进制并替换 ...")
        stamp = time.strftime("%m%d%H%M")
        out = sudo(f"{DOCKER} exec {CONTAINER} cp /usr/bin/bililive-go /usr/bin/bililive-go.bak-{stamp}")
        log(f"      备份 → /usr/bin/bililive-go.bak-{stamp}")

        out = sudo(f"{DOCKER} cp {REMOTE_BIN} {CONTAINER}:/usr/bin/bililive-go")
        if out and "Error" in out:
            log("❌ 替换失败：" + out)
            sys.exit(1)
        sudo(f"{DOCKER} exec {CONTAINER} chmod +x /usr/bin/bililive-go")
        log("      ✅ 已替换")

        # ---- 重启 ----
        log("\n[4/5] 重启容器 ...")
        sudo(f"{DOCKER} restart {CONTAINER}", timeout=120)
        time.sleep(20)

        # ---- 验证 ----
        log("\n[5/5] 验证 ...")
        status = sudo(f"{DOCKER} ps --filter name={CONTAINER} --format '{{{{.Names}}}} | {{{{.Status}}}}'")
        log(f"      容器：{status.replace('Password: ', '')}")

        http = run("curl -s -o /dev/null -w '%{http_code}' --max-time 8 http://127.0.0.1:8080/")
        log(f"      HTTP：{http}")
        if http != "200":
            log("⚠️ HTTP 非 200，请检查日志")

        logs = sudo(f"{DOCKER} logs --tail 40 {CONTAINER}")
        key_lines = [
            ln for ln in logs.splitlines()
            if any(k in ln for k in ("Cookie检测", "Cookie 有效", "Cookie 已失效", "Link Start", "error"))
        ]
        if key_lines:
            log("      关键日志：")
            for ln in key_lines[-6:]:
                log("        " + ln.replace("Password: ", ""))

        # ---- 清理 ----
        sudo(f"rm -f {REMOTE_PART} {REMOTE_B64} {REMOTE_BIN}")
        log("\n✅ 部署完成")
        log("   回滚方式：把 /usr/bin/bililive-go.bak-{} 复制回 /usr/bin/bililive-go 后重启容器".format(stamp))

    finally:
        cli.close()


if __name__ == "__main__":
    main()
