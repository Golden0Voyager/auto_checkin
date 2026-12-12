#!/bin/bash
# 卸载 MiniMax Code 每日签到定时任务
set -u

LABEL="minimax-daily-signin"
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"
LOGDIR="$HOME/Library/Logs/MiniMaxDailySignin"

launchctl bootout "gui/$(id -u)/$LABEL" 2>/dev/null && echo "✓ 已注销服务" || echo "· 服务本来就没在运行"

rm -f "$PLIST" "$PLIST.bak" && echo "✓ 已删除 $PLIST"
echo "日志保留在 ${LOGDIR}（如需一并删除：rm -rf \"$LOGDIR\"）"
echo
echo "注意：本项目没有改动 MiniMax Code 的任何文件；"
echo "删除本目录即可完全清理：rm -rf ~/code/minimax-daily-signin"
