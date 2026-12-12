#!/bin/bash
# 安装豆包「天天领额度」定时任务（macOS launchd）
#
# 排程：每天 07:20 主跑、21:20 兜底，登录/开机时补跑一次。
# 刻意与 ima 任务（07:10 / 21:10）错开，避免同一分钟抢钥匙串访问。
# 安全措施沿用 ~/Code/auto_checkin 既有约定：
#   - 写新 plist 前先备份；bootstrap 失败自动回滚，绝不丢掉已有任务
#   - 用 launchctl print 判断是否加载（list | grep 实测会漏判）
#   - plist 只写 /bin/bash + 包装脚本，解释器运行时解析
set -u

LABEL="doubao-daily-signin"
DIR="$(cd "$(dirname "$0")" && pwd)"
SCRIPT="$DIR/db_signin.py"
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"
BACKUP="$PLIST.bak"
LOGDIR="$HOME/Library/Logs/DoubaoDailySignin"

PY=""
for candidate in "${DB_PYTHON:-}" /opt/homebrew/bin/python3 /usr/local/bin/python3 /usr/bin/python3; do
  [ -n "$candidate" ] || continue
  if [ -x "$candidate" ] && "$candidate" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 8) else 1)' >/dev/null 2>&1; then
    PY="$candidate"
    break
  fi
done
if [ -z "$PY" ]; then
  PY="$(command -v python3 2>/dev/null || true)"
fi
if [ -z "$PY" ] || [ ! -x "$PY" ]; then
  echo "✗ 未找到可用的 Python 3（可用 DB_PYTHON=/path/to/python3 指定）"
  exit 1
fi
if [ ! -f "$SCRIPT" ] || [ ! -f "$DIR/run-signin.sh" ]; then
  echo "✗ 项目文件不完整：$SCRIPT / run-signin.sh"
  exit 1
fi
chmod +x "$DIR/run-signin.sh" 2>/dev/null || true

echo "[0/4] 离线自检"
INFO="$("$PY" "$SCRIPT" --doctor 2>&1)"
echo "  $INFO"
case "$INFO" in
  *'"result": "NEED_AUTH"'*)
    echo "  ⚠ 登录态不可用：任务会先装上，但每天会报 NEED_AUTH。"
    echo "    打开豆包客户端登录一次即可：open -a Doubao"
    ;;
esac

echo "[1/4] 检查钥匙串授权"
if ! security find-generic-password -s "Doubao Browser Safe Storage" >/dev/null 2>&1; then
  echo "  ⚠ 钥匙串里没有 Doubao Browser Safe Storage 条目"
  echo "    这通常意味着豆包客户端从未在本机登录过，先登录一次再来"
else
  echo "  ✓ 条目存在（若定时任务读不到，需在钥匙串访问里给 /usr/bin/security 放行）"
fi

mkdir -p "$HOME/Library/LaunchAgents" "$LOGDIR"

if [ -f "$PLIST" ]; then
  cp "$PLIST" "$BACKUP" && echo "[2/4] 已备份现有配置 → $BACKUP"
fi

echo "[2/4] 写入配置 → $PLIST"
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
    <key>StartCalendarInterval</key>
    <array>
        <dict>
            <key>Hour</key><integer>10</integer>
            <key>Minute</key><integer>10</integer>
        </dict>
        <dict>
            <key>Hour</key><integer>21</integer>
            <key>Minute</key><integer>20</integer>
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
        <key>PYTHONIOENCODING</key><string>utf-8</string>
        <key>DB_PYTHON</key><string>$PY</string>
        <key>PATH</key><string>/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin</string>
    </dict>
</dict>
</plist>
PLISTEOF

plutil -lint "$PLIST" >/dev/null || { echo "✗ plist 语法错误"; [ -f "$BACKUP" ] && cp "$BACKUP" "$PLIST"; exit 1; }

echo "[3/4] 注册服务"
UID_NUM="$(id -u)"
BEFORE_LINES="$([ -f "$LOGDIR/out.log" ] && wc -l < "$LOGDIR/out.log" | tr -d ' ' || echo 0)"
launchctl bootout "gui/$UID_NUM/$LABEL" >/dev/null 2>&1 || true
BOOTSTRAP_ERR="$(launchctl bootstrap "gui/$UID_NUM" "$PLIST" 2>&1)" && BOOTSTRAP_OK=1 || BOOTSTRAP_OK=0
if [ "$BOOTSTRAP_OK" -ne 1 ]; then
  echo "  ✗ bootstrap 失败：$BOOTSTRAP_ERR"
  echo "  → 配置已写入 ${PLIST}，未改动任何正在运行的任务"
  case "$BOOTSTRAP_ERR" in
    *"Input/output error"*)
      echo "  诊断：当前进程不在 GUI 登录会话，无权注册 LaunchAgent（连极简探针也会失败）。"
      echo "        请在「终端」里执行：bash $DIR/install-launchd.sh"
      echo "        或手动加载：launchctl bootstrap gui/$UID_NUM $PLIST"
      ;;
  esac
  if [ -f "$BACKUP" ]; then
    cp "$BACKUP" "$PLIST"
    launchctl bootstrap "gui/$UID_NUM" "$PLIST" >/dev/null 2>&1 || true
    echo "  已尝试恢复备份"
  fi
  exit 1
fi

echo "[4/4] 验证"
if ! launchctl print "gui/$UID_NUM/$LABEL" >/dev/null 2>&1; then
  echo "  ✗ 服务未加载"
  exit 1
fi

echo
echo "✓ 已注册，排程：07:20 / 21:20 + 每次登录补跑"
echo "────────────────────────────────────────"
echo "日志目录：$LOGDIR"
echo "   out.log    每次运行的一行 JSON"
echo "   err.log    报错"
echo "   signin.log $DIR/signin.log"
echo "卸载：bash $DIR/uninstall-launchd.sh"
echo "────────────────────────────────────────"

# 健康检查：RunAtLoad 会立刻跑一次，必须看到新输出才算真的被 exec。
# 退出码 78 (EX_CONFIG) + 日志零输出 = 程序根本没启动，不要去查脚本逻辑。
sleep 8
AFTER_LINES="$([ -f "$LOGDIR/out.log" ] && wc -l < "$LOGDIR/out.log" | tr -d ' ' || echo 0)"
if [ "${AFTER_LINES:-0}" -gt "${BEFORE_LINES:-0}" ]; then
  echo "✓ 健康检查通过（本次已产生输出）"
  tail -n 1 "$LOGDIR/out.log" 2>/dev/null | cut -c1-220
else
  echo "⚠ 健康检查未通过：任务已注册但没有新输出"
  echo "  诊断：launchctl print gui/$UID_NUM/$LABEL | grep 'last exit code'"
  echo "  若为 78: EX_CONFIG，重跑本安装脚本即可"
fi
