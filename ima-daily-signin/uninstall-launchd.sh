#!/bin/bash
# 卸载 ima 每日签到定时任务。不删除凭证，只停用任务并把 plist 留作备份。
set -u

LABEL="ima-daily-signin"
DIR="$(cd "$(dirname "$0")" && pwd)"
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"
UID_NUM="$(id -u)"

if launchctl print "gui/$UID_NUM/$LABEL" >/dev/null 2>&1; then
  launchctl bootout "gui/$UID_NUM/$LABEL" && echo "✓ 已停止任务 $LABEL"
else
  echo "· 任务未加载，跳过 bootout"
fi

if [ -f "$PLIST" ]; then
  mv "$PLIST" "$PLIST.removed-$(date +%Y%m%d-%H%M%S)" && echo "✓ plist 已移走备份（未删除）"
else
  echo "· 未找到 $PLIST"
fi

echo "凭证与日志保留在 ${DIR}，如需重新安装：bash $DIR/install-launchd.sh"
