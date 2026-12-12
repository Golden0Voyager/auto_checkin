#!/bin/bash
# 卸载 CodeArts 每日福利 launchd 任务（凭据文件保留）
set -u

LABEL="codearts-daily-signin"
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"

launchctl bootout "gui/$(id -u)/$LABEL" 2>/dev/null || true
launchctl disable "gui/$(id -u)/$LABEL" 2>/dev/null || true
rm -f "$PLIST"
echo "已卸载：${LABEL}"
