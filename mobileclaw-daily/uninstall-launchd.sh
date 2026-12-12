#!/bin/bash
# 卸载 MobileClaw 每日签到 launchd 任务
set -u

LABEL="mobileclaw-daily-signin"
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"

launchctl bootout "gui/$(id -u)/$LABEL" 2>/dev/null || true
launchctl disable "gui/$(id -u)/$LABEL" 2>/dev/null || true
rm -f "$PLIST"
echo "已卸载：${LABEL}"
