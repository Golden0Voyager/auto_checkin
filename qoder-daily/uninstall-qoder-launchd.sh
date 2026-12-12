#!/bin/bash
# Qoder CN 每日 Credits · macOS launchd 卸载脚本
# 用法：bash ~/Code/auto_checkin/qoder-daily/uninstall-qoder-launchd.sh
set -u

LABEL="qoder-daily-credits"
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"
LOGDIR="$HOME/Library/Logs/QoderDailyCredits"

echo "=== 卸载 $LABEL ==="
if launchctl print "gui/$(id -u)/$LABEL" >/dev/null 2>&1; then
  launchctl bootout "gui/$(id -u)/$LABEL" && echo "  ✓ 已从 launchd 注销"
else
  echo "  （任务未在运行，跳过注销）"
fi

if [ -f "$PLIST" ]; then
  rm -f "$PLIST" && echo "  ✓ 已删除 $PLIST"
else
  echo "  （plist 不存在，跳过）"
fi

if [ -f "$PLIST.bak" ]; then
  rm -f "$PLIST.bak" && echo "  ✓ 已删除备份 $PLIST.bak"
fi

echo
echo "日志保留在 ${LOGDIR}（如需一并删除：rm -rf \"$LOGDIR\"）"
echo "仓库里的脚本（qoder-claim-macos.sh / qoder-token.js）未动，"
echo "以后想恢复：bash ~/Code/auto_checkin/qoder-daily/install-qoder-launchd.sh"
