#!/bin/bash
# 云端签到状态监测（只读）：记录 daily/rq 当天是否已有成功运行，以及 schedule 是否恢复。
#
# 设计目的：GitHub 对本仓的 schedule 曾长期未注册（2026-12-13 起，2026-12-15 恢复），
# 期间靠本机看门狗 dispatch 兜底；看门狗已于 2026-12-15 卸载，本脚本是唯一的外部观测：
#   1) 今天两个 workflow 是否已经有成功（或在途）运行；
#   2) schedule 事件是否恢复（0 → ≥1 时推一次 Bark 收尾）。
#
# 用法：bash scripts/check-cloud-status.sh
# 环境变量：
#   CLOUD_STATUS_REPO      默认 Golden0Voyager/auto_checkin
#   CLOUD_STATUS_LOGDIR    默认 ~/Library/Logs/AutoCheckinWatchdog
#   CLOUD_STATUS_NOTIFY=0  只记录不推送（测试用）
#   CLOUD_STATUS_CONFIG    Bark 配置来源，默认 <repo>/dailycheckin/config.json
#   CLOUD_STATUS_BARK_URL  覆盖 Bark URL（测试用）
set -u

REPO="${CLOUD_STATUS_REPO:-Golden0Voyager/auto_checkin}"
LOGDIR="${CLOUD_STATUS_LOGDIR:-$HOME/Library/Logs/AutoCheckinWatchdog}"
CONFIG="${CLOUD_STATUS_CONFIG:-$(cd "$(dirname "$0")/.." && pwd)/dailycheckin/config.json}"
LOG="$LOGDIR/cloud-status.log"
STATE="$LOGDIR/cloud-status.state"

mkdir -p "$LOGDIR"

PROXY="${CLOUD_STATUS_PROXY:-http://127.0.0.1:7897}"
if [ -n "$PROXY" ]; then
  export https_proxy="$PROXY" http_proxy="$PROXY" HTTPS_PROXY="$PROXY" HTTP_PROXY="$PROXY"
fi

now() { date '+%Y-%m-%d %H:%M:%S'; }

GH="${CLOUD_STATUS_GH:-$(command -v gh 2>/dev/null || true)}"
if [ -z "$GH" ]; then
  for c in /opt/homebrew/bin/gh /usr/local/bin/gh /usr/bin/gh; do
    [ -x "$c" ] && GH="$c" && break
  done
fi
if [ -z "$GH" ]; then
  printf '{"time":"%s","error":"gh not found"}\n' "$(now)" | tee -a "$LOG"
  exit 0
fi

GH_TIMEOUT="${CLOUD_STATUS_GH_TIMEOUT:-60}"
PERL_BIN="$(command -v perl 2>/dev/null || true)"
gh_run() {
  if [ -n "$PERL_BIN" ]; then
    "$PERL_BIN" -e 'alarm shift; exec @ARGV' "$GH_TIMEOUT" "$GH" "$@"
  else
    "$GH" "$@"
  fi
}

# 北京时间今天 00:00 对应的 UTC 时刻
SINCE="$(python3 - <<'PY'
import datetime
tz = datetime.timezone(datetime.timedelta(hours=8))
now = datetime.datetime.now(tz)
print(now.replace(hour=0, minute=0, second=0, microsecond=0)
      .astimezone(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"))
PY
)"

# 当天计数：按 workflow 名称统计（改名免疫），一次 API 调用拿到三个数。
# 输出 "daily rq schedule"；查询失败返回非 0。
cloud_counts() {
  gh_run api "repos/$REPO/actions/runs?per_page=50" --jq '
    [.workflow_runs[] | select(.created_at >= "'"$SINCE"'")] as $r
    | "\([$r[] | select(.name == "Daily Check-in" and ((.conclusion == "success") or (.status != "completed")))] | length) \([$r[] | select(.name == "RQ Check-in" and ((.conclusion == "success") or (.status != "completed")))] | length) \([$r[] | select(.event == "schedule")] | length)"
  ' 2>/dev/null
}

# $1 标题 $2 正文。URL 只进进程内变量，绝不打印；推送不走代理。
bark_push() {
  local title="$1" body="$2" rc
  [ "${CLOUD_STATUS_NOTIFY:-1}" = "0" ] && return 0
  env -u http_proxy -u https_proxy -u HTTP_PROXY -u HTTPS_PROXY -u all_proxy -u ALL_PROXY \
      BARK_URL_VAL="${CLOUD_STATUS_BARK_URL:-}" python3 - "$CONFIG" "$title" "$body" <<'PY'
import json, os, sys, urllib.request

cfg, title, body = sys.argv[1:4]
url = os.environ.get("BARK_URL_VAL", "")
if not url:
    try:
        url = json.load(open(cfg)).get("BARK_URL", "")
    except Exception:
        url = ""
if not url:
    print("bark url not configured; alert skipped", file=sys.stderr)
    sys.exit(0)

base, key = url.rstrip("/").rsplit("/", 1)
payload = {"device_key": key, "title": title, "body": body, "group": "dailycheckin"}
req = urllib.request.Request(
    base + "/push",
    data=json.dumps(payload).encode(),
    headers={"Content-Type": "application/json"},
)
try:
    urllib.request.urlopen(req, timeout=15)
except Exception as e:  # 只报类型：异常消息可能带出 URL 尾部 device key
    print("bark push failed: %s" % type(e).__name__, file=sys.stderr)
    sys.exit(3)
PY
  rc=$?
  [ "$rc" -ne 0 ] && printf '{"time":"%s","watch":"cloud-status","alert":"failed","rc":%s}\n' "$(now)" "$rc" | tee -a "$LOG"
  return 0
}

counts="$(cloud_counts)"
read -r daily rq sched <<< "${counts:-}"

# 查询失败（拿不到三个数）不误报，但要在日志里留下痕迹
query_failed=0
if [ -z "${daily:-}" ] || [ -z "${rq:-}" ] || [ -z "${sched:-}" ]; then
  query_failed=1
  daily="${daily:--1}"; rq="${rq:--1}"; sched="${sched:--1}"
fi

printf '{"time":"%s","daily":%s,"rq":%s,"schedule":%s%s}\n' \
  "$(now)" "$daily" "$rq" "$sched" \
  "$([ "$query_failed" = "1" ] && printf ',"query_failed":true')" | tee -a "$LOG"

if [ "$query_failed" = "0" ]; then
  # 1) 当天某个 workflow 既无成功也无在途运行 → 提醒
  lacking=""
  [ "$daily" -eq 0 ] 2>/dev/null && lacking="$lacking daily"
  [ "$rq" -eq 0 ] 2>/dev/null && lacking="$lacking rq"
  if [ -n "$lacking" ]; then
    bark_push "云端签到未达" "$(now) BJT：$(echo "${lacking# }" | sed 's/ /、/g') 今天还没有云端运行。本机看门狗已于 2026-12-15 卸载，没有自动补跑，请尽快手动触发：gh workflow run <name>-v2.yml -R Golden0Voyager/auto_checkin --ref main。若连续未达请查 Actions 是否被禁用、代理是否正常。"
  fi

  # 2) schedule 恢复（0 → ≥1）只报一次
  prev="$(cat "$STATE" 2>/dev/null || echo "")"
  if [ "$sched" -ge 1 ] 2>/dev/null && [ "${prev:-0}" -eq 0 ] 2>/dev/null; then
    bark_push "schedule 已恢复" "$(now) BJT：本仓 GitHub schedule 终于落地（当日 schedule 运行 $sched 次）。无需操作。"
  fi
  printf '%s' "$sched" > "$STATE"
fi

exit 0
