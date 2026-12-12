#!/bin/bash
# 卸载 AutoClaw 每日签到 launchd 任务（只停任务，客户端 .enc 凭证不动）
set -u

LABEL="autoclaw-daily-signin"
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"

launchctl bootout "gui/$(id -u)/$LABEL" 2>/dev/null || true
launchctl disable "gui/$(id -u)/$LABEL" 2>/dev/null || true
rm -f "$PLIST"
echo "已卸载：$LABEL"
