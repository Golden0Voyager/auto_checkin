#!/bin/bash
# launchd 入口 v3（2026-12-12）：纯 HTTP（db_signin.py），不再依赖 CDP 工具。
#
# 变更背景：v2 的 CDP 工具目录已不存在（2026-11-28 起任务因此停摆）。
# 2026-12-12 复核 GitHub 实现（yuw868349-commits/doubao-checkin）发现关键差异：
# 真实前端签到前先 POST /alice/ug/campaign/landing/report 上报点击，
# 缺了它 checkin 可能直接被服务端以 710010702 拒绝；db_signin.py 已补上
# 该前置上报，并把 710010702 重新定性为 SIGNIN_CLOSED（平台临时拒绝，
# 登录态正常、等下趟重试），不再按「无活动」静默放弃。
# 若后续连续多日 SIGNIN_CLOSED，再回退评估 CDP 真客户端点击（xmyfun）。
#
# 2026-10-27 的教训保留：plist 只写 /bin/bash + 本脚本，解释器每次运行时现查。
set -u

# ── 代理中和（2026-11-27）─────────────────────────────────────────────────────
# 用户实测：开着代理（系统代理）豆包就无法签到。db_common.py 已用显式空
# ProxyHandler 的 opener 直连；这里再中和环境变量，覆盖手动在开代理的终端里跑的情况。
export no_proxy='*' NO_PROXY='*'
unset http_proxy https_proxy all_proxy HTTP_PROXY HTTPS_PROXY ALL_PROXY 2>/dev/null || true

DIR="$(cd "$(dirname "$0")" && pwd)"

# ── Python 探测（launchd PATH 窄，按绝对路径逐个验证）────────────────────────
PY=""
for candidate in "${DB_PYTHON:-}" /opt/homebrew/bin/python3 /usr/local/bin/python3 /usr/bin/python3; do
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

ARGS="--json"
case "${*:-}" in *dry-run*) ARGS="$ARGS --dry-run";; esac

exec "$PY" "$DIR/db_signin.py" $ARGS
