#!/bin/bash
# check-cloud-status.sh 的行为断言（stub gh + 本地 Bark mock，不碰真 GitHub、不真推手机）
set -u
HERE="$(cd "$(dirname "$0")" && pwd)"
SCRIPT="$HERE/check-cloud-status.sh"
T="$(mktemp -d /tmp/cloud-status-test.XXXXXX)"
trap 'rm -rf "$T"' EXIT

mkdir -p "$T/bin"
cat > "$T/bin/gh" <<'EOF'
#!/bin/bash
# 脚本现在只发一次 runs?per_page=50 查询，jq 输出 "daily rq schedule" 三数
case "$*" in
  *"/actions/runs?per_page=50"*)
    [ "${FAIL_ALL:-0}" = "1" ] && exit 1
    echo "${DAILY_N:-1} ${RQ_N:-1} ${SCHED_N:-0}"; exit 0 ;;
esac
echo ""; exit 0
EOF
chmod +x "$T/bin/gh"

cat > "$T/bark-mock.py" <<'EOF'
import http.server, pathlib, signal, sys
out, port, want = pathlib.Path(sys.argv[1]), int(sys.argv[2]), int(sys.argv[3])
seen = {"n": 0}
signal.alarm(15)
class H(http.server.BaseHTTPRequestHandler):
    def do_POST(self):
        n = int(self.headers.get("Content-Length", 0))
        out.open("a").write(self.rfile.read(n).decode() + "\n")
        seen["n"] += 1
        self.send_response(200); self.send_header("Content-Type", "application/json"); self.end_headers()
        self.wfile.write(b'{"code":200}')
        if seen["n"] >= want:
            raise SystemExit(0)
    def log_message(self, *a):
        pass
httpd = http.server.HTTPServer(("127.0.0.1", port), H)
httpd.timeout = 1
for _ in range(15):
    httpd.handle_request()
EOF

fails=0
check() { if [ "$2" = "$3" ]; then echo "PASS  $1"; else echo "FAIL  $1 (期望 $2，实际 $3)"; fails=$((fails + 1)); fi; }

run() { # $@ = env 赋值
  CLOUD_STATUS_GH="$T/bin/gh" CLOUD_STATUS_LOGDIR="$T/log" CLOUD_STATUS_CONFIG=/dev/null \
    "$@" bash "$SCRIPT" >"$T/out.txt" 2>&1
  echo $? > "$T/rc"
}

# ---- 用例 1：两个都覆盖、schedule=0 → 只记录，不推送 ----
rm -rf "$T/log"; mkdir -p "$T/log"
run env DAILY_N=2 RQ_N=1 SCHED_N=0
check "1 退出码=0" "0" "$(cat "$T/rc")"
check "1 日志 1 行" "1" "$(wc -l < "$T/log/cloud-status.log" | tr -d ' ')"
check "1 计数字段正确" "1" "$(grep -c '"daily":2,"rq":1,"schedule":0' "$T/log/cloud-status.log")"
check "1 state 写入 0" "0" "$(cat "$T/log/cloud-status.state" 2>/dev/null)"
check "1 无推送" "0" "$(grep -c '云端签到未达\|schedule 已恢复' "$T/out.txt")"

# ---- 用例 2：rq 未达 → 推「云端签到未达」，正文点名 rq ----
rm -rf "$T/log" "$T/bark2.jsonl"; mkdir -p "$T/log"
python3 "$T/bark-mock.py" "$T/bark2.jsonl" 18801 1 & m=$!; sleep 1
run env DAILY_N=1 RQ_N=0 SCHED_N=0 CLOUD_STATUS_NOTIFY=1 CLOUD_STATUS_BARK_URL="http://127.0.0.1:18801/KEY2"
wait $m 2>/dev/null
check "2 收到 1 条推送" "1" "$(wc -l < "$T/bark2.jsonl" 2>/dev/null | tr -d ' ')"
check "2 标题为未达" "True" "$(python3 -c "
import json,sys
d=json.loads(open(sys.argv[1]).readline()); print('云端签到未达' in d.get('title',''))" "$T/bark2.jsonl" 2>/dev/null)"
check "2 正文点名 rq 不点 daily" "True|False" "$(python3 -c "
import json,sys
d=json.loads(open(sys.argv[1]).readline()); b=d.get('body',''); print('%s|%s' % ('rq' in b, 'daily' in b))" "$T/bark2.jsonl" 2>/dev/null)"

# ---- 用例 3：schedule 0→2 只推一次「已恢复」 ----
rm -rf "$T/log" "$T/bark3.jsonl"; mkdir -p "$T/log"; echo 0 > "$T/log/cloud-status.state"
python3 "$T/bark-mock.py" "$T/bark3.jsonl" 18802 1 & m=$!; sleep 1
run env DAILY_N=1 RQ_N=1 SCHED_N=2 CLOUD_STATUS_NOTIFY=1 CLOUD_STATUS_BARK_URL="http://127.0.0.1:18802/KEY3"
wait $m 2>/dev/null
check "3 收到恢复推送" "1" "$(wc -l < "$T/bark3.jsonl" 2>/dev/null | tr -d ' ')"
check "3 标题为已恢复" "True" "$(python3 -c "
import json,sys
d=json.loads(open(sys.argv[1]).readline()); print('schedule 已恢复' in d.get('title',''))" "$T/bark3.jsonl" 2>/dev/null)"
check "3 state 更新为 2" "2" "$(cat "$T/log/cloud-status.state")"
run env DAILY_N=1 RQ_N=1 SCHED_N=3 CLOUD_STATUS_NOTIFY=1 CLOUD_STATUS_BARK_URL="http://127.0.0.1:18802/KEY3"
check "3 第二次不再推" "1" "$(wc -l < "$T/bark3.jsonl" 2>/dev/null | tr -d ' ')"

# ---- 用例 4：查询失败 → 记录 query_failed，不误报 ----
rm -rf "$T/log" "$T/bark4.jsonl"; mkdir -p "$T/log"
python3 "$T/bark-mock.py" "$T/bark4.jsonl" 18803 1 & m=$!; sleep 1
run env FAIL_ALL=1 DAILY_N=0 RQ_N=1 SCHED_N=0 CLOUD_STATUS_NOTIFY=1 CLOUD_STATUS_BARK_URL="http://127.0.0.1:18803/KEY4"
wait $m 2>/dev/null
check "4 记录 query_failed" "1" "$(grep -c '"query_failed":true' "$T/log/cloud-status.log")"
check "4 不误报" "0" "$([ -f "$T/bark4.jsonl" ] && wc -l < "$T/bark4.jsonl" || echo 0)"

# ---- 用例 5：日志与输出不得泄漏 Bark URL ----
check "5 无 api.day.app" "0" "$(grep -c 'api\.day\.app' "$T/log/cloud-status.log" "$T/out.txt" 2>/dev/null | awk -F: '{s+=$2} END {print s}')"

echo "----"
[ "$fails" -eq 0 ] && { echo "ALL PASS"; exit 0; }
echo "$fails 项失败"; exit 1
