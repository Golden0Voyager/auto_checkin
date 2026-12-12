#!/bin/bash
# AutoClaw 每日签到 · launchd 入口
# plist 只写 /bin/bash + 本脚本，解释器运行时解析（避开软链失效的 EX_CONFIG 78）。
set -u

DIR="$(cd "$(dirname "$0")" && pwd)"
PY="${AUTOCLAW_PYTHON:-/opt/homebrew/bin/python3}"

if [ ! -x "$PY" ]; then
  PY="$(command -v python3 2>/dev/null || true)"
fi
if [ -z "$PY" ] || [ ! -x "$PY" ]; then
  echo '{"result":"ERROR","report":"找不到可用的 Python 3","needs_attention":true}'
  exit 1
fi

export PYTHONIOENCODING=utf-8
exec "$PY" "$DIR/autoclaw_signin.py"
