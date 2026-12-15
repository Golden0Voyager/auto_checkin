# 调度兜底加固 + 重注册 实施计划

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 让签到兜底链路在 GitHub schedule 未注册期间可靠（重试 + 告警 + 末班槽），并做一次低成本重注册尝试。

**Architecture:** 只改本机 launchd 看门狗的两个 shell 脚本与两个 workflow 的注释行；重注册通过 PR 合入 + `gh workflow disable/enable` 完成。

**Tech Stack:** bash、launchd、GitHub CLI（gh 2.106.1，`/opt/homebrew/bin/gh`）、Python 3（仅用于读 Bark URL 与推送，不落盘）。

**Spec:** `docs/superpowers/specs/2026-12-13-schedule-watchdog-hardening-design.md`

## Global Constraints

- 凭据红线：任何脚本不得 `echo` / 写入日志 Bark URL；只能从 `dailycheckin/config.json` 或 `WATCHDOG_BARK_URL` 读进进程内变量。
- 不打印、不提交 `config.json`、任何 Secret。
- 只动 `scripts/*.sh` 与两个 workflow 的注释行；不改 cron 时刻、不改签到业务代码。
- 看门狗必须幂等：已覆盖（北京时间今天已有 success run）就不 dispatch。
- 一文件一 commit，中英双语，英文在前。
- 分支 `fix/schedule-reregister`，worktree `.worktrees/fix-schedule-reregister`（`.worktrees/` 已被全局 gitignore 覆盖，无需改 .gitignore）。

## Review Focus

- 代理不可用时的行为：`gh` 与 Bark 推送都要失败但不静默——脚本退出码仍为 0（launchd 不重试），失败信息必须进 out.log 与 Bark。
- 命令注入 / 引号：Bark 标题与 body 含中文与 `:`，必须走 JSON 序列化而不是字符串拼接。
- 重复 dispatch 风险：重试循环每次重试前必须重查 `covered`，否则 schedule 突然恢复时会连打 2-3 次。
- 睡眠唤醒补跑：launchd 在 Mac 睡眠错过槽位后唤醒补跑一次，脚本不能因此重复告警（同一槽重复运行时 `covered` 会为 true，自然静默）。
- 凭据泄漏到日志：dry-run 与正常路径都不能打印 URL（含其尾部 device key）。

---

### Task 1: 重写 `scripts/watchdog-dispatch.sh`（重试 + 告警 + dry-run）

**Files:**
- Modify: `scripts/watchdog-dispatch.sh`（整体重写，保留现有 JSONL 日志风格）

**Interfaces:**
- Produces: 脚本 CLI `[--dry-run]`（dry-run 只报告 `would_dispatch`，不调 gh、不 sleep）；环境变量：
  `WATCHDOG_REPO`（默认 `Golden0Voyager/auto_checkin`）、`WATCHDOG_BARK_URL`、`WATCHDOG_RETRIES`（默认 3）、
  `WATCHDOG_BACKOFF`（默认 `20,60`，逗号分隔秒数）、`WATCHDOG_PROXY`（默认 `http://127.0.0.1:7897`）。
  输出仍为每行一个 JSON 到 stdout（launchd 重定向到 `~/Library/Logs/AutoCheckinWatchdog/out.log`）。

- [ ] **Step 1: 写失败用例（本地 stub，不碰真 GitHub）**

新建 `/tmp/wd-test.sh`，把 stub `gh` 前置到 PATH，制造三类场景：
1. 全部覆盖 → 两条 `covered:true`，**不出现** `dispatched`。
2. 未覆盖且 dispatch 全失败 → 出现 `attempts:3`、`dispatched:false`，且脚本退出码 0。
3. 未覆盖且第 2 次成功后 → 出现 `attempts:2`、`dispatched:true`。

```bash
# /tmp/wd-test.sh 核心：把 PATH 前置一个 stub gh，记录调用次数
mkdir -p /tmp/wd-bin && cat > /tmp/wd-bin/gh <<'EOF'
#!/bin/bash
case "$1 $2" in
  "api repos/"*) echo "${FAKE_COVERED:-0}"; exit 0 ;;
  "workflow run"*) n=$(cat /tmp/wd-count 2>/dev/null || echo 0); echo $((n+1)) >/tmp/wd-count
                   [ "${FAKE_DISPATCH_OK:-1}" = "1" ] && exit 0 || exit 1 ;;
esac
exit 0
EOF
chmod +x /tmp/wd-bin/gh
```

- [ ] **Step 2: 跑用例确认失败**

Run: `PATH=/tmp/wd-bin:$PATH FAKE_COVERED=0 FAKE_DISPATCH_OK=0 WATCHDOG_BACKOFF=0,0 bash scripts/watchdog-dispatch.sh`
Expected: 现有脚本没有 `attempts` 字段、也没有 `WATCHDOG_BACKOFF`/`WATCHDOG_REPO` 支持 → 断言失败（这正是要实现的）；同时会在 `~20s+60s` 上白等**两次**，跑前用 `timeout 10` 包一层避免卡住。

- [ ] **Step 3: 实现脚本**

必须包含以下三个函数（名字与行为固定）：

```bash
# 返回 0 表示北京时间今天已有 success run
covered() { local file="$1"; ... }        # 现有实现保留，3 次重试读 GitHub 不变

# 一次 dispatch 尝试；成功返回 0
dispatch_once() { local file="$1"; "$GH" workflow run "$file" -R "$REPO" --ref main >/dev/null 2>&1; }

# $1 标题 $2 正文；无 URL 或推送失败都只写 stderr，绝不打印 URL
bark_push() {
  local title="$1" body="$2" url=""
  url="${WATCHDOG_BARK_URL:-}"
  BARK_URL_VAL="$url" python3 - "$CONFIG" "$title" "$body" <<'PY'
import json, os, sys, urllib.request
cfg, title, body = sys.argv[1:4]
url = os.environ.get("BARK_URL_VAL", "")
if not url:
    try:
        url = json.load(open(cfg)).get("BARK_URL", "")
    except Exception:
        url = ""
if not url:
    sys.exit(0)
base, key = url.rstrip("/").rsplit("/", 1)
req = urllib.request.Request(
    base + "/push",
    data=json.dumps({"device_key": key, "title": title, "body": body,
                     "group": "dailycheckin"}).encode(),
    headers={"Content-Type": "application/json"},
)
try:
    urllib.request.urlopen(req, timeout=15)
except Exception as e:      # noqa: BLE001
    print("bark push failed:", e, file=sys.stderr)
PY
}
```

重试循环（每对 workflow 内），退避取 `WATCHDOG_BACKOFF` 的第 attempts-1 项：

```bash
attempts=0; ok=0
while [ "$attempts" -lt "$RETRIES" ]; do
  attempts=$((attempts + 1))
  if dispatch_once "$file"; then ok=1; break; fi
  covered "$file" && { ok=1; covered_after_retry=1; break; }   # 重试前重查，防重复 dispatch
  [ "$attempts" -lt "$RETRIES" ] && sleep "$(backoff_for "$attempts")"
done
```

dry-run 分支在循环之前短路：未覆盖时输出 `{"would_dispatch":true,...}`，不调 gh、不 sleep。

收尾告警规则：
- `failures` 非空 → `bark_push` 标题 `签到兜底需人工`（BJT ≥ 23:00 时前缀改为 `签到兜底需人工（末班 23:40）`），正文含北京时间、未覆盖的 workflow 名、各自最后一次 dispatch 结果。
- `failures` 为空 → 不推送。
- 日志行字段：`time`、`watchdog`、`covered`、`dispatched`、`attempts`、`mode`（仅在 `--dry-run` 时加）、`error`。

- [ ] **Step 4: 跑三个用例确认通过**

Run: `bash -n scripts/watchdog-dispatch.sh` → 无输出
Run: `PATH=/tmp/wd-bin:$PATH FAKE_COVERED=1 bash scripts/watchdog-dispatch.sh` → 两条 `"covered":true`，无 `dispatched`
Run: `PATH=/tmp/wd-bin:$PATH FAKE_COVERED=0 FAKE_DISPATCH_OK=0 WATCHDOG_BACKOFF=0,0 bash scripts/watchdog-dispatch.sh` → `"attempts":3,"dispatched":false`，`echo $?` 为 0
Run: `PATH=/tmp/wd-bin:$PATH FAKE_COVERED=0 FAKE_DISPATCH_OK=1 WATCHDOG_BACKOFF=0,0 bash scripts/watchdog-dispatch.sh` → `"attempts":1,"dispatched":true`

- [ ] **Step 5: 用失败路径验证 Bark 真的能收到（打一次真告警）**

Run: `WATCHDOG_REPO=Golden0Voyager/definitely-not-a-repo WATCHDOG_RETRIES=1 bash scripts/watchdog-dispatch.sh`
Expected: 手机收到「签到兜底需人工」；stdout 里**不出现** `api.day.app` 或任何 device key 片段（`grep -c "api.day.app"` 为 0）。

- [ ] **Step 6: Commit**

```bash
git add scripts/watchdog-dispatch.sh
git commit -m "fix(watchdog): retry dispatch, bark on uncovered, add dry-run

看门狗补 dispatch 失败无重试、无告警：改为 3 次退避重试（每次重试前
重查覆盖状态），未覆盖时推 Bark，新增 --dry-run 便于本地断言。"
```

---

### Task 2: 槽位改 4 个（含 23:40 末班）

**Files:**
- Modify: `scripts/install-watchdog-launchd.sh`

**Interfaces:**
- Consumes: Task 1 的脚本 CLI（无需参数）。
- Produces: 生成的 plist 含 4 个 `StartCalendarInterval`：09:45 / 13:30 / 21:45 / 23:40。

- [ ] **Step 1: 加 23:40 槽位并更新注释**

在 `StartCalendarInterval` 数组末尾追加：

```xml
		<dict>
			<key>Hour</key>
			<integer>23</integer>
			<key>Minute</key>
			<integer>40</integer>
		</dict>
```

并把文件头注释与末尾 `echo` 改成「09:45 / 13:30 / 21:45 / 23:40 + 登录补跑」。

- [ ] **Step 2: 验证生成的 plist 合法（不 bootstrap）**

Run: `bash -n scripts/install-watchdog-launchd.sh`
Run: `bash -c 'sed "s/^launchctl/#launchctl/" scripts/install-watchdog-launchd.sh | bash' && plutil -lint ~/Library/LaunchAgents/auto-checkin-watchdog.plist`
Expected: `OK`；`grep -c "<integer>23</integer>" ~/Library/LaunchAgents/auto-checkin-watchdog.plist` 为 1，`grep -c "<integer>40</integer>"` 为 1

> 注：正式 `bootstrap` 在 Task 5 合并后从主 checkout 执行（plist 里写的是 `$DIR` 绝对路径，必须是主 checkout，不能是 worktree）。

- [ ] **Step 3: Commit**

```bash
git add scripts/install-watchdog-launchd.sh
git commit -m "chore(watchdog): add 23:40 last-chance slot

RQ 最后一槽 23:15，原槽位 21:45 之后无兜底：新增 23:40 末班。"
```

---

### Task 3: 触碰 workflow 文件（强制重新解析）

**Files:**
- Modify: `.github/workflows/daily-checkin.yml`
- Modify: `.github/workflows/rq-checkin.yml`

**Interfaces:**
- Produces: 两个文件内容变更（仅注释行），触发 GitHub 重新解析 workflow 并刷新默认分支状态。

- [ ] **Step 1: 各加一行注释**

在 `on:` 之前加：

```yaml
# 2026-12-13: schedule 在本仓库未注册（31h 零落地），此处触碰以强制重新解析。
```

- [ ] **Step 2: 验证 YAML 未破坏**

Run: `python3 -c "import yaml,sys; [yaml.safe_load(open(f)) for f in ['.github/workflows/daily-checkin.yml','.github/workflows/rq-checkin.yml']]; print('ok')"`
Expected: `ok`
Run: `git diff --stat` → 每个文件 1 insertion

- [ ] **Step 3: Commit（一文件一 commit）**

```bash
git add .github/workflows/daily-checkin.yml
git commit -m "ci(daily): touch workflow to force re-parse

schedule 未注册，触碰文件以触发 GitHub 重新解析。"
git add .github/workflows/rq-checkin.yml
git commit -m "ci(rq): touch workflow to force re-parse

同上。"
```

---

### Task 4: PR 合入 + disable/enable 重注册

**Files:** 无代码改动（仅远端操作）

**Interfaces:**
- Consumes: Task 1-3 的分支提交。

- [ ] **Step 1: 推送并开 PR**

Run: `git push -u origin fix/schedule-reregister`
Run: `gh pr create --base main --title "fix(watchdog): 加固调度兜底并尝试重注册 schedule" --body "<含背景/改动/验证三节>"`

- [ ] **Step 2: 确认 PR 上无失败检查后合并**

Run: `gh pr checks --watch`（无 check 则跳过）
Run: `gh pr merge --squash --delete-branch`
Expected: 输出 merged；`git log origin/main -1` 含该提交

- [ ] **Step 3: 主 checkout 同步并在主 checkout 正式重装 launchd**

Run: `cd /Users/hainingyu/Code/auto_checkin && git pull --ff-only origin main`
Run: `bash scripts/install-watchdog-launchd.sh`
Expected: `已安装：auto-checkin-watchdog（09:45 / 13:30 / 21:45 / 23:40 + 登录补跑）`；`launchctl print gui/$(id -u)/auto-checkin-watchdog | grep -c "23:40"` 或 plist lint OK

- [ ] **Step 4: 让 GitHub 重新注册两个 workflow**

Run: `gh workflow disable daily-checkin.yml -R Golden0Voyager/auto_checkin && gh workflow enable daily-checkin.yml -R Golden0Voyager/auto_checkin`
Run: `gh workflow disable rq-checkin.yml -R Golden0Voyager/auto_checkin && gh workflow enable rq-checkin.yml -R Golden0Voyager/auto_checkin`
Expected: 无报错；`gh api repos/Golden0Voyager/auto_checkin/actions/workflows --jq '.workflows[]|"\(.name) \(.state)"'` 全部 `active`

- [ ] **Step 5: 验证（下一个 cron 槽）**

下一个槽为 `16:24Z`（北京 12-14 00:24）。等待后执行：

Run: `gh api "repos/Golden0Voyager/auto_checkin/actions/runs?per_page=20" --jq '[.workflow_runs[]|select(.event=="schedule")]|length'`
Expected: ≥1 表示重注册成功；仍为 0 则按 spec 升级为「换文件名换 workflow ID」，并回报用户。

Run: `tail -5 ~/Library/Logs/AutoCheckinWatchdog/out.log`
Expected: 若 schedule 已落地 → `"covered":true` 且无 `dispatched`；未落地 → 出现 `"dispatched":true`（兜底正常，不算失败）

- [ ] **Step 6: 清理 worktree**

Run: `git worktree remove .worktrees/fix-schedule-reregister && git branch -d fix/schedule-reregister`
