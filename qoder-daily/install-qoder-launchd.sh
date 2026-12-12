#!/bin/bash
# Qoder 每日 Credits · macOS launchd 安装脚本（CN 版 + 国际版）
# 用法：在「终端」里运行  bash ~/Code/auto_checkin/qoder-daily/install-qoder-launchd.sh
# 卸载：bash ~/Code/auto_checkin/qoder-daily/uninstall-qoder-launchd.sh
#
# 排程与 Windows 版 install-qoder-windows.ps1 对齐：
#   每天 10:10 主领取（Credits 按 UTC+8 每天 10:00 刷新，领取后 30 天有效，不补领）
#   11:10 / 15:10 / 19:10 / 23:10 四次兜底（机器睡眠/关机错过 10:10 时补上）
#   分钟数 10 而非 05：给国际版活动下发留 5 分钟缓冲；2026-11-17 从 :05 调整
#   登录时立即跑一次（开机不在线，下次登录补当天的）
#
# 一个任务同时领两个版本（封装器内失败隔离，互不影响）：
#   CN 版    → openapi.qoder.com.cn（脚本默认端点）
#   国际版   → openapi.qoder.sh
set -u

LABEL="qoder-daily-credits"
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"
BACKUP="$PLIST.bak"
LOGDIR="$HOME/Library/Logs/QoderDailyCredits"
DIR="$(cd "$(dirname "$0")" && pwd)"
STUB_CN="/Applications/Qoder CN.app/Contents/MacOS/Qoder CN"
STUB_INTL="/Applications/Qoder.app/Contents/MacOS/Qoder"
PY="/opt/homebrew/bin/python3"
ERRTMP="$(mktemp -t qoderclaim-boot)" || ERRTMP="/tmp/qoderclaim-boot.$$"

# 判断任务是否已加载。用 print 而不是 `launchctl list | grep`：
# 后者在某些环境下会漏判（实测漏过），print 是权威查询。
is_loaded() {
  launchctl print "gui/$(id -u)/$LABEL" >/dev/null 2>&1
}

# ── 前置检查 ────────────────────────────────────────────────
if [ ! -x "$STUB_CN" ] && [ ! -x "$STUB_INTL" ]; then
  echo "✗ 未找到 Qoder 桌面端（CN 或国际版）"
  echo "  请先从 https://qoder.com.cn 下载安装并登录（本脚本依赖它自带的"
  echo "  Electron 运行时解密登录态）"
  exit 1
fi
if [ ! -x "$PY" ]; then
  echo "✗ 找不到 Python：$PY"; exit 1
fi
if [ ! -f "$DIR/qoder-claim-macos.sh" ] || [ ! -f "$DIR/qoder-token.js" ] || [ ! -f "$DIR/qoder_signin.py" ] || [ ! -f "$DIR/qoder-intl-claim.py" ]; then
  echo "✗ 仓库文件不完整：$DIR"
  echo "  需要 qoder-claim-macos.sh / qoder-token.js / qoder_signin.py / qoder-intl-claim.py"
  exit 1
fi

# 任选一个已安装的 Electron 运行时跑解密（钥匙串是系统级的，与用哪个 app 无关）
RUNTIME=""
for stub in "$STUB_CN" "$STUB_INTL"; do
  if [ -x "$stub" ]; then RUNTIME="$stub"; break; fi
done

# 解密自检：对每个已安装版本各跑一次。不联网、不领取，
# 只验证「钥匙串密钥 → auth.v1.dat → token」这条链路通不通。
echo "[0/3] 解密自检（不联网、不领取）"
PREFLIGHT_FAIL=0
preflight_edition() {
  local edition="$1" stub="$2" label="$3"
  if [ ! -x "$stub" ]; then
    echo "  – ${label}：未安装，跳过"
    return 0
  fi
  local info
  if info="$(ELECTRON_RUN_AS_NODE=1 "$RUNTIME" "$DIR/qoder-token.js" "$edition" --info 2>&1)" && [ -n "$info" ]; then
    local expires="${info%%$'\t'*}" who="${info#*$'\t'}"
    echo "  ✓ ${label}：登录态可解密（token 有效期至 ${expires%%T*}，账号 ${who}）"
  else
    echo "  ✗ ${label}：解密自检失败——${info:-无输出}"
    echo "    （可手动运行：ELECTRON_RUN_AS_NODE=1 \"$RUNTIME\" \"$DIR/qoder-token.js\" ${edition}）"
    PREFLIGHT_FAIL=1
  fi
}
preflight_edition cn   "$STUB_CN"   "Qoder CN  "
preflight_edition intl "$STUB_INTL" "Qoder Intl"
if [ "$PREFLIGHT_FAIL" -eq 1 ]; then
  echo
  echo "  → 请打开对应版本的 Qoder 桌面端确认已登录后重试。"
  exit 1
fi

# 国际版还需要一份机器配置：国际 API 对不带 cosy-machine* 头的请求不下发
# 每日 Credits 活动（实测 showCampaign=false、0 项、领取回 409）。
if [ -x "$STUB_INTL" ]; then
  # 设备指纹已改为由账号 uid 稳定派生（见 qoder-intl-claim.py 的 derive_profile），
  # 不再需要抓包；旧的 ~/.qoder-intl-machine.json 仅作兼容保留。
  echo "  ✓ Qoder Intl：设备指纹将按账号 uid 自动派生（无需抓包）"
fi

mkdir -p "$HOME/Library/LaunchAgents" "$LOGDIR"

# ── 关键安全措施 ──────────────────────────────────────────────
# 必须先备份现有 plist。曾经的顺序是「bootout 旧任务 → bootstrap 新任务」，
# 一旦 bootstrap 失败，系统就停在「旧任务已卸载、新任务装不回来」的状态——
# 真实踩过：一个稳定跑了 24 天的定时器当场消失。
# 有了备份，bootstrap 失败就能原地回滚，绝不把用户的好好的任务弄丢。
if [ -f "$PLIST" ]; then
  cp "$PLIST" "$BACKUP" && echo "[1/3] 已备份现有配置 → $BACKUP"
fi

echo "[1/3] 写入 launchd 配置 → $PLIST"
cat > "$PLIST" <<PLISTEOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>Label</key>
    <string>${LABEL}</string>

    <key>ProgramArguments</key>
    <array>
        <string>/bin/bash</string>
        <string>${DIR}/qoder-claim-macos.sh</string>
    </array>

    <key>WorkingDirectory</key>
    <string>${DIR}</string>

    <!-- 固定时刻触发（不用 StartInterval：它从加载时刻起算，时刻漂移且重启后基准会变；
         独立触发器则每次错过都会在下次开机时补跑）-->
    <key>StartCalendarInterval</key>
    <array>
        <dict>
            <key>Hour</key>
            <integer>10</integer>
            <key>Minute</key>
            <integer>10</integer>
        </dict>
        <dict>
            <key>Hour</key>
            <integer>11</integer>
            <key>Minute</key>
            <integer>10</integer>
        </dict>
        <dict>
            <key>Hour</key>
            <integer>15</integer>
            <key>Minute</key>
            <integer>10</integer>
        </dict>
        <dict>
            <key>Hour</key>
            <integer>19</integer>
            <key>Minute</key>
            <integer>10</integer>
        </dict>
        <dict>
            <key>Hour</key>
            <integer>23</integer>
            <key>Minute</key>
            <integer>10</integer>
        </dict>
    </array>

    <!-- 登录时立即跑一次，补上关机/睡眠期间错过的领取 -->
    <key>RunAtLoad</key>
    <true/>

    <key>EnvironmentVariables</key>
    <dict>
        <key>PYTHONIOENCODING</key>
        <string>utf-8</string>
    </dict>

    <key>StandardOutPath</key>
    <string>${LOGDIR}/out.log</string>

    <key>StandardErrorPath</key>
    <string>${LOGDIR}/err.log</string>
</dict>
</plist>
PLISTEOF

echo "[2/3] 注册服务"
launchctl bootout "gui/$(id -u)/$LABEL" 2>/dev/null || true
if ! launchctl bootstrap "gui/$(id -u)" "$PLIST" 2>"$ERRTMP"; then
  echo "  ✗ bootstrap 失败：$(head -1 "$ERRTMP" 2>/dev/null)"
  # 此刻旧任务已被 bootout 卸掉，系统处于无任务状态 —— 必须立刻回滚
  if [ -f "$BACKUP" ]; then
    echo "  ↺ 正在用备份恢复原配置…"
    cp "$BACKUP" "$PLIST"
    launchctl bootout "gui/$(id -u)/$LABEL" 2>/dev/null || true
    launchctl bootstrap "gui/$(id -u)" "$PLIST" 2>/dev/null
    sleep 2
    if is_loaded; then
      echo "  ✓ 已回滚到原配置，定时任务仍在运行（新配置未生效）"
      rm -f "$ERRTMP"
      exit 1
    fi
    echo "  ✗ 回滚也失败了"
  else
    echo "  ✗ 没有可用备份"
  fi
  echo
  echo "请手动执行： launchctl bootstrap gui/\$(id -u) \"$PLIST\""
  rm -f "$ERRTMP"
  exit 1
fi
rm -f "$ERRTMP"
sleep 2

echo "[3/3] 验证"
echo
if is_loaded; then
  echo "✓ 已注册，排程："
  plutil -extract StartCalendarInterval xml1 -o - "$PLIST" 2>/dev/null \
    | grep integer | sed 's/[^0-9]//g' | paste - - \
    | awk '{printf "    %02d:%02d\n", $1, $2}'
  echo "    + 每次登录/开机时补跑一次"
else
  echo "✗ 注册后仍未找到服务，请重跑本脚本"
  exit 1
fi

echo
echo "────────────────────────────────────────"
echo "日志目录：$LOGDIR"
echo "  out.log  每次运行的汇报（按 [Qoder CN] / [Qoder Intl] 分行）"
echo "  err.log  报错（解密失败、Python 异常、权限问题）"
echo
echo "最近一次运行输出："
sleep 1
tail -n 4 "$LOGDIR/out.log" 2>/dev/null || echo "（暂无，等第一次触发）"
echo
echo "查看全部：tail -f $LOGDIR/out.log"
echo "卸载：    bash $DIR/uninstall-qoder-launchd.sh"
echo "────────────────────────────────────────"
echo
echo "说明："
echo "  · Credits 按 UTC+8 每天 10:00 刷新，窗口 10:00 ~ 次日 09:59，"
echo "    窗口内任意一次触发领取即有效；过期不补领。脚本幂等——已领过只查询。"
echo "  · CN 版 token 约 7 天过期、国际版约 30 天，由各自桌面端负责刷新；"
echo "    若某版本长期不打理导致过期，err.log 会出现 TOKEN_ERROR，"
echo "    届时打开一次对应桌面端即可恢复，不影响另一版本。"
echo "  · 两个版本失败隔离：某版本解密/领取失败只记它自己那份日志，"
echo "    另一个版本照常领取。"
