#!/bin/bash
# launchd 入口：由 shell 在执行时解析 Python 路径。
#
# 2026-10-27 的教训：WorkBuddy 的定时任务把 plist 的 ProgramArguments[0] 直接写成
# /opt/homebrew/bin/python3（符号链接），Homebrew 把 python@3.14 换成 3.15 后，
# launchd 缓存的解析路径失效，任务每次启动即以 78 (EX_CONFIG) 秒退、且日志零输出，
# 白丢了一整天的签到。这里改用 bash 转发，升级不再影响定时任务。
set -u

DIR="$(cd "$(dirname "$0")" && pwd)"
PY="${MINIMAX_PYTHON:-/opt/homebrew/bin/python3}"

if [ ! -x "$PY" ]; then
  PY="$(command -v python3 2>/dev/null || true)"
fi
if [ -z "$PY" ] || [ ! -x "$PY" ]; then
  echo '{"result": "ERROR", "report": "找不到可用的 Python 3", "needs_attention": true}'
  exit 1
fi

exec "$PY" "$DIR/minimax-signin.py" "$@"
