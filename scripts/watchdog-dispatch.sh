#!/bin/bash
# 云端调度看门狗：GitHub schedule 在本仓库未注册（2026-12-13 实测探针亦不触发）。
# 每次运行检查今天（北京时间）daily/rq 是否已有成功运行；没有才补 dispatch。
# - 单次 dispatch 失败会退避重试（默认 3 次），每次重试前重查覆盖状态，避免重复 dispatch；
# - 本轮结束仍有未覆盖时推 Bark 告警；23:00 之后的告警标题带「末班」前缀；
# - GitHub 调度恢复后本脚本自然空转（有成功运行就不触发），可长期保留。
set -u

REPO="${WATCHDOG_REPO:-Golden0Voyager/auto_checkin}"
RETRIES="${WATCHDOG_RETRIES:-3}"
BACKOFF_SPEC="${WATCHDOG_BACKOFF:-20,60}"
PROXY="${WATCHDOG_PROXY:-http://127.0.0.1:7897}"

if [ -n "$PROXY" ]; then
  export https_proxy="$PROXY" http_proxy="$PROXY" HTTPS_PROXY="$PROXY" HTTP_PROXY="$PROXY"
fi

DIR="$(cd "$(dirname "$0")/.." && pwd)"
CONFIG="${WATCHDOG_CONFIG:-$DIR/dailycheckin/config.json}"

DRY_RUN=0
case "${1:-}" in
  "") ;;
  --dry-run) DRY_RUN=1 ;;
  *)
    printf '{"time":"%s","error":"unknown arg %s"}\n' "$(date '+%Y-%m-%d %H:%M:%S')" "$1"
    exit 0
    ;;
esac

now() { date '+%Y-%m-%d %H:%M:%S'; }

# launchd 的 PATH 很窄，gh 通常在 Homebrew 目录，显式解析绝对路径。
GH="${WATCHDOG_GH:-$(command -v gh 2>/dev/null || true)}"
if [ -z "$GH" ]; then
  for c in /opt/homebrew/bin/gh /usr/local/bin/gh /usr/bin/gh; do
    [ -x "$c" ] && GH="$c" && break
  done
fi
if [ -z "$GH" ]; then
  printf '{"time":"%s","error":"gh not found"}\n' "$(now)"
  exit 0
fi

# 北京时间今天 00:00 对应的 UTC 时刻（= 前一日 16:00Z）。中国无夏令时，固定 +8。
SINCE="$(python3 - <<'PY'
import datetime
tz = datetime.timezone(datetime.timedelta(hours=8))
now = datetime.datetime.now(tz)
start = now.replace(hour=0, minute=0, second=0, microsecond=0)
print(start.astimezone(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"))
PY
)"
if [ -z "$SINCE" ]; then
  # 退化路径：仍是「北京今天 00:00」= 前一日 16:00Z（-16H 在全时段都成立）
  SINCE="$(date -u -v-16H +%Y-%m-%dT16:00:00Z 2>/dev/null || date -u +%Y-%m-%dT00:00:00Z)"
fi

# gh 调用统一加硬超时：代理黑洞时 Go 的 HTTP client 可能长时间不返回，
# 而 launchd 不会并发再起一个，卡死等于兜底静默死亡。
GH_TIMEOUT="${WATCHDOG_GH_TIMEOUT:-60}"
PERL_BIN="$(command -v perl 2>/dev/null || true)"
gh_run() {
  if [ -n "$PERL_BIN" ]; then
    "$PERL_BIN" -e 'alarm shift; exec @ARGV' "$GH_TIMEOUT" "$GH" "$@"
  else
    "$GH" "$@"
  fi
}

# 返回 0 表示北京时间今天已有成功「或仍在跑」的运行
# 在途 run 必须算覆盖：dispatch 后 run 需数分钟才 concluded，
# 否则登录补跑/唤醒补跑/相邻槽位会重复 dispatch。
covered() {
  local file="$1" out=""
  for _ in 1 2 3; do
    out="$(gh_run api "repos/$REPO/actions/workflows/$file/runs?per_page=10" \
      --jq "[.workflow_runs[] | select(.created_at >= \"$SINCE\" and ((.conclusion == \"success\") or (.status != \"completed\")))] | length" 2>/dev/null)" && break
    sleep 5
  done
  [ "${out:-0}" -gt 0 ] 2>/dev/null
}

# 一次 dispatch 尝试；返回码与最后一行错误留给告警正文
DISPATCH_RC=0
DISPATCH_ERR=""
dispatch_once() {
  local out rc
  out="$(gh_run workflow run "$1" -R "$REPO" --ref main 2>&1)"; rc=$?
  DISPATCH_RC="$rc"
  DISPATCH_ERR="$(printf '%s' "$out" | tail -1 | tr -d '"\\' | cut -c1-160)"
  return "$rc"
}

# 第 n 次失败后等待的秒数；超出列表长度时沿用最后一项
backoff_for() {
  local i="$1" val
  val="$(printf '%s' "$BACKOFF_SPEC" | cut -d, -f"$i")"
  if [ -z "$val" ]; then
    val="$(printf '%s' "$BACKOFF_SPEC" | awk -F, 'NF{print $NF}')"
  fi
  printf '%s' "${val:-20}"
}

# $1 标题 $2 正文。URL 只进进程内变量，绝不打印。
# WATCHDOG_NOTIFY=0 时只跳过推送（自测/单测用），不影响 dispatch 逻辑。
# 推送本身不走代理：api.day.app 境内可直连，跟着死代理一起挂会自伤。
bark_push() {
  local title="$1" body="$2" rc
  [ "${WATCHDOG_NOTIFY:-1}" = "0" ] && return 0
  env -u http_proxy -u https_proxy -u HTTP_PROXY -u HTTPS_PROXY -u all_proxy -u ALL_PROXY \
      BARK_URL_VAL="${WATCHDOG_BARK_URL:-}" python3 - "$CONFIG" "$title" "$body" <<'PY'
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
except Exception as e:  # 只报异常类型：异常消息可能带出 URL 尾部 device key
    print("bark push failed: %s" % type(e).__name__, file=sys.stderr)
    sys.exit(3)
PY
  rc=$?
  if [ "$rc" -ne 0 ]; then
    # 告警自身失败必须进 stdout（out.log），否则这一轮等于什么都没发生
    printf '{"time":"%s","watchdog":"alert","alert":"failed","rc":%s}\n' "$(now)" "$rc"
  fi
  return 0
}

failures=""
for pair in "daily-checkin-v2.yml daily" "rq-checkin-v2.yml rq"; do
  # shellcheck disable=SC2086
  set -- $pair
  file="$1"; name="$2"

  if covered "$file"; then
    printf '{"time":"%s","watchdog":"%s","covered":true}\n' "$(now)" "$name"
    continue
  fi

  if [ "$DRY_RUN" = "1" ]; then
    printf '{"time":"%s","watchdog":"%s","covered":false,"would_dispatch":true,"mode":"dry-run"}\n' "$(now)" "$name"
    continue
  fi

  attempts=0; ok=0; after_retry=0
  while [ "$attempts" -lt "$RETRIES" ]; do
    attempts=$((attempts + 1))
    if dispatch_once "$file"; then
      ok=1
      break
    fi
    # 重试前重查：schedule 可能刚好恢复，避免重复 dispatch
    if covered "$file"; then
      ok=1; after_retry=1
      break
    fi
    if [ "$attempts" -lt "$RETRIES" ]; then
      sleep "$(backoff_for "$attempts")"
    fi
  done

  if [ "$ok" = "1" ] && [ "$after_retry" = "0" ]; then
    printf '{"time":"%s","watchdog":"%s","covered":false,"dispatched":true,"attempts":%s}\n' "$(now)" "$name" "$attempts"
  elif [ "$after_retry" = "1" ]; then
    printf '{"time":"%s","watchdog":"%s","covered":false,"dispatched":false,"covered_after_retry":true,"attempts":%s}\n' "$(now)" "$name" "$attempts"
  else
    printf '{"time":"%s","watchdog":"%s","covered":false,"dispatched":false,"attempts":%s,"rc":%s,"error":"dispatch failed","detail":"%s"}\n' \
      "$(now)" "$name" "$attempts" "$DISPATCH_RC" "$DISPATCH_ERR"
    failures="$failures ${name}(attempts=${attempts}, rc=${DISPATCH_RC}${DISPATCH_ERR:+: ${DISPATCH_ERR}})"
  fi
done

if [ -n "$failures" ]; then
  hour="$(date '+%H')"
  title="签到兜底需人工"
  [ "$hour" -ge 23 ] 2>/dev/null && title="签到兜底需人工（末班 23:40）"
  bark_push "$title" "$(now) BJT 补跑失败：${failures# }。请确认 gh 登录/代理（${PROXY}）与 GitHub 状态。"
fi

exit 0
