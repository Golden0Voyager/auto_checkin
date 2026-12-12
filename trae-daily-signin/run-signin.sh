#!/bin/bash
# launchd 入口：由 shell 在运行时解析 Python 路径。
#
# 约定（沿用 ~/Code/auto_checkin 既有规范）：
#   - plist 的 ProgramArguments[0] 只写 /bin/bash + 本脚本，
#     绝不指向 Homebrew / venv 里的符号链接（升级后 launchd 会以 78 EX_CONFIG 秒退）。
#   - 本项目零第三方依赖：标准库即可签到，令牌续期回落到系统 openssl。
set -u

DIR="$(cd "$(dirname "$0")" && pwd)"

PY=""
for candidate in "${TRAE_PYTHON:-}" /usr/bin/python3 /opt/homebrew/bin/python3 /usr/local/bin/python3; do
  [ -n "$candidate" ] || continue
  if [ -x "$candidate" ] && "$candidate" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 8) else 1)' >/dev/null 2>&1; then
    PY="$candidate"
    break
  fi
done
if [ -z "$PY" ]; then
  PY="$(command -v python3 2>/dev/null || true)"
fi
if [ -z "$PY" ] || [ ! -x "$PY" ]; then
  echo '{"result": "ERROR", "report": "找不到可用的 Python 3", "needs_attention": true}'
  exit 1
fi

if ! command -v openssl >/dev/null 2>&1 && ! "$PY" -c 'import cryptography' >/dev/null 2>&1; then
  echo '{"result": "ERROR", "report": "令牌续期需要系统 openssl 或 cryptography，二者皆不可用", "needs_attention": true}'
  exit 1
fi

exec "$PY" "$DIR/trae_signin.py" --json "$@"
