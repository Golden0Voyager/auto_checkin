#!/bin/bash
# MobileClaw 每日 Token 福利 · launchd 入口（运行时解析解释器）
set -u

DIR="$(cd "$(dirname "$0")" && pwd)"
PY="${MOBILECLAW_PYTHON:-/opt/homebrew/bin/python3}"

if [ ! -x "$PY" ]; then
  PY="$(command -v python3 2>/dev/null || true)"
fi
if [ -z "$PY" ] || [ ! -x "$PY" ]; then
  echo '{"result":"ERROR","report":"找不到可用的 Python 3","needs_attention":true}'
  exit 1
fi

export PYTHONIOENCODING=utf-8
exec "$PY" "$DIR/mobileclaw_signin.py"
