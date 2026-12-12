#!/bin/bash
# 安装 MiniMax Code 每日签到定时任务（macOS launchd）
#
# 排程：每天 09:05 主跑、21:05 兜底，登录时补跑一次。
# 不做多点轮询——refreshToken 单次轮换，跑得越勤越容易和客户端抢刷新。
#
# 安全措施（沿用 WorkBuddy/Qoder 定时器的教训）：
#   - 写新 plist 前先备份；bootstrap 失败自动回滚，绝不把已有任务弄丢
#   - 用 launchctl print 判断是否已加载（list | grep 在某些环境会漏判）
#   - 固定 Python 路径，避开 /usr/bin/python3 占位壳
set -u

LABEL="minimax-daily-signin"
DIR="$(cd "$(dirname "$0")" && pwd)"
SCRIPT="$DIR/minimax-signin.py"
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"
BACKUP="$PLIST.bak"
LOGDIR="$HOME/Library/Logs/MiniMaxDailySignin"

PY="${MINIMAX_PYTHON:-/opt/homebrew/bin/python3}"
[ -x "$PY" ] || PY="$(command -v python3 2>/dev/null || true)"
if [ -z "$PY" ] || [ ! -x "$PY" ] || [ "$PY" = "/usr/bin/python3" ]; then
  echo "✗ 未找到可用的 Python 3（建议 brew install python）"
  echo "  可用 MINIMAX_PYTHON=/path/to/python3 指定"
  exit 1
fi
if [ ! -f "$SCRIPT" ]; then
  echo "✗ 找不到 $SCRIPT"
  exit 1
fi
if [ ! -f "$DIR/run-signin.sh" ]; then
  echo "✗ 找不到启动包装脚本：$DIR/run-signin.sh"
  exit 1
fi
chmod +x "$DIR/run-signin.sh" 2>/dev/null || true

# 前置自检：纯本地，不联网、不领取
echo "[0/3] 自检"
if ! info="$("$PY" "$SCRIPT" --doctor 2>&1)"; then
  echo "  ✗ 自检失败：$info"
  exit 1
fi
echo "  $info" | sed 's/^/  /'
case "$info" in
  *'"result": "OK"'*) ;;
  *) echo "  ✗ 登录态不可用，请先打开 MiniMax Code 登录一次"; exit 1 ;;
esac

mkdir -p "$HOME/Library/LaunchAgents" "$LOGDIR"

if [ -f "$PLIST" ]; then
  cp "$PLIST" "$BACKUP" && echo "[1/3] 已备份现有配置 → $BACKUP"
fi

echo "[1/3] 写入配置 → $PLIST"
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
        <string>$DIR/run-signin.sh</string>
    </array>
    <key>WorkingDirectory</key>
    <string>$DIR</string>

    <!-- 每天 09:05 主跑、21:05 兜底 -->
    <key>StartCalendarInterval</key>
    <array>
        <dict>
            <key>Hour</key>
            <integer>9</integer>
            <key>Minute</key>
            <integer>5</integer>
        </dict>
        <dict>
            <key>Hour</key>
            <integer>21</integer>
            <key>Minute</key>
            <integer>5</integer>
        </dict>
    </array>

    <key>RunAtLoad</key>
    <true/>
    <key>ProcessType</key>
    <string>Background</string>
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

plutil -lint "$PLIST" >/dev/null || { echo "✗ plist 语法错误"; [ -f "$BACKUP" ] && cp "$BACKUP" "$PLIST"; exit 1; }

echo "[2/3] 注册服务"
UID_NUM="$(id -u)"
BEFORE_LINES="$([ -f "$LOGDIR/out.log" ] && wc -l < "$LOGDIR/out.log" | tr -d ' ' || echo 0)"
launchctl bootout "gui/$UID_NUM/$LABEL" >/dev/null 2>&1 || true
if ! launchctl bootstrap "gui/$UID_NUM" "$PLIST" 2>/dev/null; then
  echo "  ✗ bootstrap 失败，正在回滚"
  if [ -f "$BACKUP" ]; then
    cp "$BACKUP" "$PLIST"
    launchctl bootstrap "gui/$UID_NUM" "$PLIST" >/dev/null 2>&1 || true
    echo "  已尝试恢复备份"
  fi
  exit 1
fi

echo "[3/3] 验证"
if ! launchctl print "gui/$UID_NUM/$LABEL" >/dev/null 2>&1; then
  echo "  ✗ 服务未加载"
  exit 1
fi

echo
echo "✓ 已注册，排程："
echo "    09:05"
echo "    21:05"
echo "    + 每次登录/开机时补跑一次"
echo "────────────────────────────────────────"
echo "日志目录：$LOGDIR"
echo "out.log  每次运行的汇报"
echo "err.log  报错"
echo "卸载：    bash $DIR/uninstall-launchd.sh"
echo "────────────────────────────────────────"

# 健康检查：RunAtLoad 会在注册后立刻跑一次，必须看到新输出才算真的可用。
# 程序没被 exec 时（如解释器路径失效）退出码 78，且日志一个字都不写。
sleep 8
AFTER_LINES="$([ -f "$LOGDIR/out.log" ] && wc -l < "$LOGDIR/out.log" | tr -d ' ' || echo 0)"
if [ "${AFTER_LINES:-0}" -gt "${BEFORE_LINES:-0}" ]; then
  echo "✓ 健康检查通过（本次已产生输出）"
  tail -n 1 "$LOGDIR/out.log" 2>/dev/null | cut -c1-200
else
  echo "⚠ 健康检查未通过：任务已注册，但注册后没有任何新输出"
  echo "  诊断：launchctl print gui/$UID_NUM/$LABEL | grep 'last exit code'"
  echo "  若为 78: EX_CONFIG，说明解释器路径失效（重跑本脚本即可）"
fi
