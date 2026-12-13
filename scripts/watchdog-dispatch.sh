#!/bin/bash
# 云端调度看门狗：GitHub schedule 在本仓库未注册（2026-12-13 实测探针亦不触发）。
# 每次运行检查今天（北京时间）daily/rq 是否已有成功运行；没有才补 dispatch。
# GitHub 调度恢复后本脚本自然空转（有成功运行就不触发），可长期保留。
set -u

export https_proxy="${https_proxy:-http://127.0.0.1:7897}"
export http_proxy="${http_proxy:-http://127.0.0.1:7897}"
export HTTPS_PROXY="${HTTPS_PROXY:-http://127.0.0.1:7897}"
export HTTP_PROXY="${HTTP_PROXY:-http://127.0.0.1:7897}"

REPO="Golden0Voyager/auto_checkin"
# launchd 的 PATH 很窄，gh 通常在 Homebrew 目录，显式解析绝对路径。
GH="${WATCHDOG_GH:-$(command -v gh 2>/dev/null || true)}"
if [ -z "$GH" ]; then
  for c in /opt/homebrew/bin/gh /usr/local/bin/gh /usr/bin/gh; do
    [ -x "$c" ] && GH="$c" && break
  done
fi
if [ -z "$GH" ]; then
  echo "{\"time\":\"$(date '+%Y-%m-%d %H:%M:%S')\",\"error\":\"gh not found\"}"
  exit 0
fi
SINCE="$(date -u -v-8H +%Y-%m-%dT16:00:00Z 2>/dev/null || date -u -d '8 hours ago' +%Y-%m-%dT16:00:00Z)"

covered() {
  local file="$1"
  local out=""
  for _ in 1 2 3; do
    out="$("$GH" api "repos/$REPO/actions/workflows/$file/runs?per_page=10" \
      --jq "[.workflow_runs[] | select(.created_at >= \"$SINCE\" and .conclusion == \"success\")] | length" 2>/dev/null)" && break
    sleep 5
  done
  [ "${out:-0}" -gt 0 ] 2>/dev/null
}

dispatched=""
for pair in "daily-checkin.yml daily" "rq-checkin.yml rq"; do
  # shellcheck disable=SC2086
  set -- $pair
  file="$1"; name="$2"
  if covered "$file"; then
    echo "{\"time\":\"$(date '+%Y-%m-%d %H:%M:%S')\",\"watchdog\":\"$name\",\"covered\":true}"
  else
    if "$GH" workflow run "$file" -R "$REPO" --ref main >/dev/null 2>&1; then
      echo "{\"time\":\"$(date '+%Y-%m-%d %H:%M:%S')\",\"watchdog\":\"$name\",\"covered\":false,\"dispatched\":true}"
      dispatched="$dispatched $name"
    else
      echo "{\"time\":\"$(date '+%Y-%m-%d %H:%M:%S')\",\"watchdog\":\"$name\",\"covered\":false,\"dispatched\":false,\"error\":\"gh dispatch failed\"}"
    fi
  fi
done
exit 0
