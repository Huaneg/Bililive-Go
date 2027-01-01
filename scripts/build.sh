#!/usr/bin/env bash
# ============================================================
# bililive-go 一键编译脚本（Windows + Git Bash）
#
# 用法：
#   ./scripts/build.sh          # 仅编译后端（交叉编译 linux/amd64）
#   ./scripts/build.sh web      # 先重建前端产物，再编译后端
#   ./scripts/build.sh win      # 编译 Windows 版（本机调试用）
#
# 产物：dist/bililive-linux-amd64（默认）/ dist/bililive-windows-amd64.exe
# ============================================================
set -euo pipefail

# ---------- 路径：以脚本所在目录的上级为项目根 ----------
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"
cd "$ROOT_DIR"

# Go 是 Windows 程序，必须喂 Windows 风格路径（Git Bash 的 /e/... 它不认）
ROOT_WIN="$(pwd -W 2>/dev/null || pwd)"

GO_BIN="$ROOT_WIN/.tools/go/bin/go.exe"
DIST_DIR="$ROOT_WIN/dist"
MODE="${1:-linux}"

# ---------- 环境自包含 ----------
export GOCACHE="$ROOT_WIN/.build-cache"
export GOPROXY="${GOPROXY:-https://goproxy.cn,direct}"
export GOFLAGS="${GOFLAGS:-}"

# 兜底：go.exe 在含空格的路径下会直接 exit 5（实测 2027-01-01，E:\Vibe Coding 下失败，
# 复制到无空格路径就正常）→ 自动改用外部无空格工具链
if ! "$GO_BIN" version >/dev/null 2>&1; then
  for ALT in "E:/bililive-go-tools/go/bin/go.exe" "$ROOT_WIN/../bililive-go-tools/go/bin/go.exe"; do
    if [ -f "$ALT" ] && "$ALT" version >/dev/null 2>&1; then
      echo "⚠️ 项目内 go 不可用（项目路径含空格），改用外部工具链: $ALT"
      GO_BIN="$ALT"
      break
    fi
  done
fi

if [ ! -x "$GO_BIN" ]; then
  echo "❌ 未找到 Go 工具链：$GO_BIN"
  echo "   请确认 .tools/go/ 存在（本包自带，勿删）。"
  exit 1
fi

echo "=== Go: $("$GO_BIN" version) ==="
echo "=== 项目根: $ROOT_DIR ==="
echo "=== 编译模式: $MODE ==="

# ---------- 前端（可选） ----------
if [ "$MODE" = "web" ]; then
  echo ""
  echo "=== [1/2] 构建前端 ==="
  if [ ! -d "src/webapp/node_modules" ]; then
    echo "⚠️ 缺少 node_modules，正在安装依赖（约需数分钟）..."
    (cd src/webapp && npm install --no-audit --no-fund)
  fi
  (cd src/webapp && npx react-scripts build)
  echo "✅ 前端产物：src/webapp/build"
  TARGET_MODE="linux"
else
  TARGET_MODE="$MODE"
fi

# release tag 需要前端产物
if [ ! -d "src/webapp/build" ]; then
  echo "❌ 缺少 src/webapp/build（-tags release 编译需要）"
  echo "   请先运行：./scripts/build.sh web"
  exit 1
fi

# ---------- 后端 ----------
mkdir -p "$DIST_DIR"

case "$TARGET_MODE" in
  linux)
    OUT="$DIST_DIR/bililive-linux-amd64"
    echo ""
    echo "=== 编译 linux/amd64 → $OUT ==="
    GOOS=linux GOARCH=amd64 CGO_ENABLED=0 \
      "$GO_BIN" build -tags release -trimpath -ldflags "-s -w" -o "$OUT" ./src/cmd/bililive
    ;;
  win|windows)
    OUT="$DIST_DIR/bililive-windows-amd64.exe"
    echo ""
    echo "=== 编译 windows/amd64 → $OUT ==="
    GOOS=windows GOARCH=amd64 CGO_ENABLED=0 \
      "$GO_BIN" build -tags release -trimpath -ldflags "-s -w" -o "$OUT" ./src/cmd/bililive
    ;;
  *)
    echo "❌ 未知模式：$MODE（可用：linux | web | win）"
    exit 1
    ;;
esac

# ---------- 结果 ----------
if [ -f "$OUT" ]; then
  SIZE=$(ls -lh "$OUT" | awk '{print $5}')
  echo ""
  echo "✅ 编译成功：$OUT ($SIZE)"
  echo ""
  echo "下一步：./scripts/deploy.sh    # 部署到群晖"
else
  echo "❌ 编译失败：未生成 $OUT"
  exit 1
fi
