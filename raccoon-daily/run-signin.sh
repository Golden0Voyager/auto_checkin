#!/bin/bash
# 小浣熊每日积分 · launchd 入口
#
# 沿用 auto_checkin 另外三个任务（qoder / minimax / workbuddy）的模式：
# 由 shell 在执行时解析 Python 解释器，plist 绝不直接指向
# /opt/homebrew/bin/python3 —— 那是 Homebrew 维护的符号链接，升级换版本后
# launchd 缓存的真实路径失效，任务会以 78 (EX_CONFIG) 秒退且日志零输出。
set -u

DIR="$(cd "$(dirname "$0")" && pwd)"
PY="${RACCOON_PYTHON:-/opt/homebrew/bin/python3}"

if [ ! -x "$PY" ]; then
  PY="$(command -v python3 2>/dev/null || true)"
fi
if [ -z "$PY" ] || [ ! -x "$PY" ]; then
  echo '{"result":"ERROR","report":"找不到可用的 Python 3","needs_attention":true}'
  exit 1
fi

# 凭证留在目录内、权限 0600；不依赖调用方的工作目录。
export RACCOON_PROBE_STATE="${RACCOON_PROBE_STATE:-$DIR/.raccoon_probe_state.json}"
export PYTHONIOENCODING=utf-8

exec "$PY" "$DIR/raccoon_checkin_probe.py" daily
