#!/bin/bash
# 卸载豆包「天天领额度」定时任务。只停用任务，不动 Cookie、日志和状态文件。
set -u

LABEL="doubao-daily-signin"
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"
UID_NUM="$(id -u)"

if launchctl print "gui/$UID_NUM/$LABEL" >/dev/null 2>&1; then
  launchctl bootout "gui/$UID_NUM/$LABEL" 2>/dev/null && echo "✓ 已卸载 $LABEL" || echo "✗ 卸载失败"
else
  echo "• 服务未加载，跳过"
fi

if [ -f "$PLIST" ]; then
  mv "$PLIST" "$PLIST.disabled"
  echo "✓ 配置已重命名为 $(basename "$PLIST").disabled（保留可复查）"
fi

echo "• 日志与状态文件保留："
echo "    $HOME/Library/Logs/DoubaoDailySignin"
echo "    $(cd "$(dirname "$0")" && pwd)/.db_state.json"
echo "• 恢复：mv $PLIST.disabled $PLIST && launchctl bootstrap gui/$UID_NUM $PLIST"
