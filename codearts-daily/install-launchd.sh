#!/bin/bash
# 安装 CodeArts 每日福利 launchd 任务（每天 10:17 / 21:35 + 登录补跑）
set -eu

LABEL="codearts-daily-signin"
DIR="$(cd "$(dirname "$0")" && pwd)"
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"
LOGDIR="$HOME/Library/Logs/CodeArtsDailySignin"

mkdir -p "$HOME/Library/LaunchAgents" "$LOGDIR"

cat > "$PLIST" <<PLISTEOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
	<key>Label</key>
	<string>$LABEL</string>
	<key>ProgramArguments</key>
	<array>
		<string>/bin/bash</string>
		<string>$DIR/run-signin.sh</string>
	</array>
	<key>WorkingDirectory</key>
	<string>$DIR</string>
	<key>StartCalendarInterval</key>
	<array>
		<dict>
			<key>Hour</key>
			<integer>10</integer>
			<key>Minute</key>
			<integer>17</integer>
		</dict>
		<dict>
			<key>Hour</key>
			<integer>21</integer>
			<key>Minute</key>
			<integer>35</integer>
		</dict>
	</array>
	<key>RunAtLoad</key>
	<true/>
	<key>StandardOutPath</key>
	<string>$LOGDIR/out.log</string>
	<key>StandardErrorPath</key>
	<string>$LOGDIR/err.log</string>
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
echo "已安装：${LABEL}（每天 10:17 / 21:35 + 登录补跑）"
echo "日志：${LOGDIR}/out.log"
