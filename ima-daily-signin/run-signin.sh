#!/bin/bash
# launchd 入口：由 shell 在运行时解析 Python 路径。
#
# 2026-10-27 的教训：plist 的 ProgramArguments[0] 若直接指向
# /opt/homebrew/bin/python3 这类符号链接，Homebrew 升级 python 后
# launchd 缓存的解析路径会失效，任务以 78 (EX_CONFIG) 秒退且日志零输出。
# 因此 plist 只写 /bin/bash + 本脚本，解释器在每次运行时现查。
set -u

DIR="$(cd "$(dirname "$0")" && pwd)"

# launchd 的 PATH 很窄（通常只有 /usr/bin:/bin:/usr/sbin:/sbin），
# 所以先按绝对路径逐个探测，最后才用 command -v 兜底。
# 每个候选都实跑一次版本检查，避开 Xcode 占位壳与失效的符号链接。
PY=""
for candidate in "${IMA_PYTHON:-}" /opt/homebrew/bin/python3 /usr/local/bin/python3 /usr/bin/python3; do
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

exec "$PY" "$DIR/ima_signin.py" --json "$@"
