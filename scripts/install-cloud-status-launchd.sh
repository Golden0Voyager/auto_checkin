#!/bin/bash
# 安装云端签到状态监测（10:05 / 13:35 / 15:15 / 21:05 / 23:55 + 登录补跑）
#
# 每个槽位都在「云端 cron + 看门狗兜底」之后：
#   10:05 ← daily 09:24 + 看门狗 09:45
#   13:35 ← rq 12:15 + 看门狗 13:30
#   15:15 ← daily 14:24
#   21:05 ← rq 20:15
#   23:55 ← rq 23:15 + 看门狗 23:40
# 只读查询，不 dispatch，不改仓库状态。
set -eu

LABEL="auto-checkin-cloud-status"
DIR="$(cd "$(dirname "$0")/.." && pwd)"
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"
LOGDIR="$HOME/Library/Logs/AutoCheckinWatchdog"

mkdir -p "$HOME/Library/LaunchAgents" "$LOGDIR"

cat > "$PLIST" <<PLISTEOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
	<key>Label</key>
	<string>$LABEL</string>
	<key>ProgramArguments</key>
	<array>
		<string>/bin/bash</string>
		<string>$DIR/scripts/check-cloud-status.sh</string>
	</array>
	<key>StartCalendarInterval</key>
	<array>
		<dict>
			<key>Hour</key>
			<integer>10</integer>
			<key>Minute</key>
			<integer>5</integer>
		</dict>
		<dict>
			<key>Hour</key>
			<integer>13</integer>
			<key>Minute</key>
			<integer>35</integer>
		</dict>
		<dict>
			<key>Hour</key>
			<integer>15</integer>
			<key>Minute</key>
			<integer>15</integer>
		</dict>
		<dict>
			<key>Hour</key>
			<integer>21</integer>
			<key>Minute</key>
			<integer>5</integer>
		</dict>
		<dict>
			<key>Hour</key>
			<integer>23</integer>
			<key>Minute</key>
			<integer>55</integer>
		</dict>
	</array>
	<key>RunAtLoad</key>
	<true/>
	<key>StandardOutPath</key>
	<string>$LOGDIR/cloud-status.out.log</string>
	<key>StandardErrorPath</key>
	<string>$LOGDIR/cloud-status.err.log</string>
	<key>EnvironmentVariables</key>
	<dict>
		<key>PYTHONIOENCODING</key>
		<string>utf-8</string>
	</dict>
</dict>
</plist>
PLISTEOF

launchctl bootout "gui/$(id -u)/$LABEL" 2>/dev/null || true
launchctl bootstrap "gui/$(id -u)" "$PLIST"
launchctl enable "gui/$(id -u)/$LABEL" 2>/dev/null || true
echo "已安装：${LABEL}（10:05 / 13:35 / 15:15 / 21:05 / 23:55 + 登录补跑）"
echo "日志：${LOGDIR}/cloud-status.log"
