#!/bin/bash
# ⚠️ 已非必需（2026-10-27）：国际版设备指纹改为按账号 uid 稳定派生，
# 见 qoder-intl-claim.py 的 derive_profile()。本脚本仅在需要「真实客户端形态」
# 时留作参考：派生值虽能用，但不等于官方机器的指纹。
# 抓取 Qoder 国际版的 cosy-machine* 请求头（供 qoder-intl-claim.py 使用）
#
# 背景：国际版 API 对不带这组头的请求只返回 VIEW_DETAILS 类活动，每日 100
# Credits 会被过滤掉、领取返回 409。这组头由客户端运行时计算，machinetoken
# 不落盘也无法用简单哈希推导，因此只能从客户端真实请求里取一次。
#
# 用法：
#   bash qoder-capture-intl-headers.sh
# 按提示操作即可（会退出并重开客户端，抓完自动还原）。
#
# 产物：~/.qoder-intl-machine.json（权限 0600）与 ~/.qoder-intl-machine.bak
set -u

APP="Qoder"
NETLOG="$HOME/qoder-netlog.json"
PROFILE="$HOME/.qoder-intl-machine.json"
PY="/opt/homebrew/bin/python3"
[ -x "$PY" ] || PY="/usr/bin/python3"

echo "────────────────────────────────────────"
echo " 抓取 Qoder 国际版请求头"
echo "────────────────────────────────────────"
echo "1) 会自动退出并重新打开 Qoder（带网络日志开关）"
echo "2) 打开后请进入「权益中心」/ 活动面板，停留 5 秒"
echo "3) 然后回到这里按回车"
echo
read -r -p "准备好了按回车开始…" _

rm -f "$NETLOG"

# 关键：必须等主进程**真的退出**再 open。
# `open -a X --args ...` 在应用已在运行时只会把窗口唤到前台，参数被丢弃，
# netlog 根本不会生成（2026-10-27 实测踩到）。
is_running() { pgrep -f "Qoder.app/Contents/MacOS/Qoder$" >/dev/null 2>&1; }

echo
echo "正在退出 Qoder…"
osascript -e 'quit app "Qoder"' >/dev/null 2>&1 || true
for _ in $(seq 1 15); do
  is_running || break
  sleep 1
done
if is_running; then
  echo "✗ Qoder 没有退出（可能有未保存的对话或弹窗）。"
  echo "  请手动 Cmd+Q 完全退出后，重新运行本脚本。"
  exit 1
fi
echo "  ✓ 已退出"

sleep 1
open -a "$APP" --args --log-net-log="$NETLOG" --net-log-capture-mode=IncludeSensitive

# 启动后等 netlog 出现；出现即说明启动参数生效
for _ in $(seq 1 20); do
  [ -f "$NETLOG" ] && break
  sleep 1
done
if [ ! -f "$NETLOG" ]; then
  echo "✗ 启动参数没有生效（$NETLOG 未生成）"
  echo "  进程状态：$(pgrep -f 'Qoder.app/Contents/MacOS/Qoder$' | head -1 | sed 's/^/pid=/')"
  echo "  请手动 Cmd+Q 退出后，在「终端」里直接执行下面这条，再回到本脚本解析："
  echo "  open -a \"$APP\" --args --log-net-log=\"$NETLOG\" --net-log-capture-mode=IncludeSensitive"
  exit 1
fi
echo "  ✓ 网络日志已开启"

echo
echo "Qoder 已重新打开。请现在打开活动面板，停留几秒后按回车…"
read -r -p "" _

if [ ! -s "$NETLOG" ]; then
  echo "✗ $NETLOG 为空，可能没有发出任何请求"
  exit 1
fi

"$PY" - "$NETLOG" "$PROFILE" <<'PY'
import json, os, sys

netlog, out_path = sys.argv[1], sys.argv[2]
raw = open(netlog, encoding="utf-8", errors="replace").read()
dec = json.JSONDecoder()

k = raw.find('"events"')
arr = raw.find("[", k)
pos = arr + 1
events = []
while True:
    while pos < len(raw) and raw[pos] in " \n\r\t,":
        pos += 1
    if pos >= len(raw) or raw[pos] == "]":
        break
    try:
        ev, end = dec.raw_decode(raw, pos)
    except Exception:
        break
    events.append(ev)
    pos = end

hdr = None
for ev in events:
    lines = (ev.get("params") or {}).get("headers") or []
    if any(str(l).strip().endswith("me/campaigns") for l in lines):
        hdr = {}
        for line in lines:
            if ": " in line:
                name, value = line.split(": ", 1)
                hdr[name.strip().lower()] = value.strip()
        break

if not hdr or not hdr.get("cosy-machinetoken"):
    print("✗ 没抓到活动请求。请确认：面板确实打开了，且面板里显示了活动。")
    raise SystemExit(1)

profile = {k: v for k, v in hdr.items() if k.startswith("cosy-")}
if os.path.exists(out_path):
    os.replace(out_path, out_path + ".bak")
with open(out_path, "w") as handle:
    json.dump(profile, handle, indent=2)
os.chmod(out_path, 0o600)
print("✓ 已保存 %s（权限 0600）" % out_path)
for key in sorted(profile):
    value = profile[key]
    shown = value if len(value) <= 20 else value[:10] + "…(%d)" % len(value)
    print("    %-22s %s" % (key, shown))
PY

rc=$?
rm -f "$NETLOG"
echo
if [ "$rc" -eq 0 ]; then
  echo "✓ 完成。网络日志（含 token）已删除。"
  echo "  之后每次运行都会复用这份机器配置。"
  echo "  如果某天日志出现 INACTIVE，重新跑一次本脚本即可。"
else
  echo "✗ 抓取失败，详见上面的提示。"
fi
exit "$rc"
