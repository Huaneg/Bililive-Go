#!/usr/bin/env bash
# ============================================================
# bililive-go 一键部署到群晖（Windows + Git Bash）
#
# 用法：
#   ./scripts/deploy.sh          # 交互确认后部署
#   ./scripts/deploy.sh -y       # 跳过确认
#
# 说明：
#   群晖 SFTP 子系统不可用，deploy.py 走 SSH 通道 base64 分块上传。
#   本脚本自动挑选带 paramiko 的 Python 解释器。
# ============================================================
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"
cd "$ROOT_DIR"

# Windows Python 需要 Windows 风格路径（Git Bash 的 /e/... 会被误解析）
ROOT_WIN="$(pwd -W 2>/dev/null || pwd)"

# 候选 Python（按优先级）
CANDIDATES=(
  "C:/Program Files/Python313/python.exe"
  "/c/Program Files/Python313/python.exe"
  "python3"
  "python"
)

PY=""
for c in "${CANDIDATES[@]}"; do
  if [ "$c" = "python3" ] || [ "$c" = "python" ]; then
    command -v "$c" >/dev/null 2>&1 || continue
  elif [ ! -x "$c" ]; then
    continue
  fi
  if "$c" -c "import paramiko" >/dev/null 2>&1; then
    PY="$c"
    break
  fi
done

if [ -z "$PY" ]; then
  echo "❌ 没找到带 paramiko 的 Python。"
  echo "   尝试安装： \"C:/Program Files/Python313/python.exe\" -m pip install paramiko"
  exit 1
fi

echo "=== 使用 Python: $PY ==="
exec "$PY" "$ROOT_WIN/scripts/deploy.py" "$@"
