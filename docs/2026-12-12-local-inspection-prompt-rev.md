# WorkBuddy 本机签到巡检提示词（修订版，2026-12-12）

> 用途：粘贴到 WorkBuddy 自动化巡检任务。相对旧版：删 Qoder（已暂停）、Raccoon 按 12-09 新模型、豆包与 CodeArts 恢复检查；2026-12-12 晚补 AutoClaw/MobileClaw/WorkBuddy AI 三个新任务，表格 9 行。

---

workbuddy 自动巡检：巡检本机签到 launchd 任务。**只读，不签到，不调用任何签到接口。**

## 通用取证（每任务 4 条）

```
launchctl print gui/$(id -u)/<label> | grep -E "state =|runs =|last exit code"
stat -f "%Sm" -t "%Y-%m-%d %H:%M" <日志> ; tail -n 4 <日志> ; wc -c <err日志>  # err 0 字节=无报错
```

判定：mtime 是今天 + 末条 `needs_attention` 为 false/缺失 + `result` 正常（CLAIMED/ALREADY/OK 等）+ err 为 0 → 今日成功（禁止用 `is False` 严格比较）。mtime 非今天 → 未跑成，看 exit code/err。`runs` 是加载以来累计、重载归零，只看 mtime 判今天跑没跑。沙箱里 `launchctl list` 可能为空，以 `print` 为准；`print` 报找不到服务时查 `print-disabled`，`disabled` 标「已暂停」不报异常。无时间戳日志（MiniMax/WorkBuddy/Raccoon/豆包/CodeArts 多行报告/AutoClaw/MobileClaw/WorkBuddy AI）靠 mtime 判读。

## 清单说明

- ima、WPS 灵犀已上云（09:30 巡检负责），本机无 launchd：不报漏配、不建议补装。
- Qoder（`qoder-daily-credits`）2026-12-12 因 CN+Intl 活动下线已暂停（disabled）：不检查、不报警、不建议恢复（恢复见 `workbuddy-auto-signin/README.md` 备注）。
- MobileClaw（`mobileclaw-daily-signin`）2026-12-13 暂停（disabled，短时令牌无法自动获取）：不检查、不报警、不建议恢复（恢复见 `mobileclaw-daily/README.md` 备注）。
- 豆包、CodeArts 已于 2026-12-12 恢复上线，照常检查（见各节）。AutoClaw、MobileClaw、WorkBuddy AI 版同日新上线（见第 7–9 节），照常检查，前两天首跑结果不稳时按原文展开 report。

### 1. MiniMax `minimax-daily-signin` 10:05 · `~/Library/Logs/MiniMaxDailySignin/out.log`

- 正常 CLAIMED/ALREADY，报 `day_no`、`points`。AUTH_REJECTED/NO_AUTH → 需重登桌面端（轮换令牌，禁并发刷新）。NEED_RELOGIN 若为 DNS 错误是误标，动作写「检查网络」。NETWORK → 单趟无重试、可能漏签，明确指出。FORBIDDEN → 风控，当天别再试。

### 2. WorkBuddy `workbuddy-auto-signin` 00:05/01:00/05:00/09:00/13:00/17:00/21:00 · `~/Library/Logs/WorkBuddyAutoSignin/out.log`

- 正常 CLAIMED/ALREADY，报今日 +N、`streak_days`、`total_credits`；7 趟是设计，禁建议减趟。**streak 比基线回落 = 断签，必须单独指出**（growth 异常不展开）。token 约 28 天过期，AUTH_ERROR/401 即此因。

### 3. Raccoon `raccoon-daily-signin` 10:05/14:05/22:05 · `~/Library/Logs/RaccoonDailySignin/out.log`

12-09 起为显式领取：先 WKWebView 自动尝试（每天一次），失败通知人工拖验证码，之后账单复核。唯一入口是本 launchd，禁另建入口；3 趟兜底是设计，禁建议减趟。

- CLAIMED（+300 延效7天）/ALREADY 且 needs_attention=false → 正常（`wkclaim_state=granted` 注明自动领取；ALREADY 是幂等，禁建议重跑）。
- NEED_CLAIM → needs_attention=true 属预期，写「已通知待人工领取」（附 notified），动作「打开积分页拖验证滑块」，禁判脚本故障。CLAIM_PENDING → 已领待同步（false），下趟复查，禁报故障。CLAIM_UNKNOWN → 展开 report。
- NEED_RELOGIN（token_days_left<7）→ 动作「本机跑 `raccoon_checkin_probe.py login`」，巡检禁代跑；天数以日志为准，禁止写死日期。CLAIMED_NO_EXTEND/NO_GRANT/ERROR → 展开 report、err 非 0 贴尾行。

### 4. TRAE CN `trae-daily-signin` 07:30/21:30 · `~/Library/Logs/TraeDailySignin/out.log`

- 正常 CLAIMED/ALREADY（needs_attention=false），报 `balance`、`today_credits`（今日额度≠余额）；ALREADY 双闸门属正常，禁建议重跑。UNCONFIRMED → 下趟重试，禁手工补签；RATE_LIMITED → 已自动换设备冷却，等下趟，禁判封号。SKIP → 未开放，短句带过。
- NEED_AUTH → 动作「双击工作区 `trae-login.command` 网页授权，回调链接交回助手」；巡检禁代跑、禁调 refresh、禁打开/打印 `credentials.json`。不装客户端、不迁云端。

### 5. 豆包 `doubao-daily-signin` 10:10/21:20 · `~/Library/Logs/DoubaoDailySignin/out.log`

纯 HTTP（签到前点击上报）。CLAIMED/ALREADY → 报 `continuous_days`、`total_amount`。SIGNIN_CLOSED（710010702 临时拒绝，登录态正常）→ 等下趟重试，禁判脚本故障，连续多日才展开。NEED_AUTH → 「打开豆包客户端登录一次」（客户端在跑先提示完全退出）。禁建议改回 CDP，除非连续多日 SIGNIN_CLOSED。

### 6. CodeArts `codearts-daily-signin` 10:17/21:35 · `~/Library/Logs/CodeArtsDailySignin/out.log`（多行文本报告，非 JSON）

- `✅ 福利已确认到账`/`今日福利已确认到账` → 正常。`本地限流：不足10分钟` → 正常节流，看当天更早趟。`终态：凭据已失效` → 动作「跑 codearts_login.py 重新登录」，巡检禁代跑、禁打印凭据。`❌ 异常` 展开原文；`尚未确认到账` → 等下趟补确认，禁判失败。禁执行 `codearts_daily.py` 验证。

### 7. WorkBuddy AI 版 `workbuddy-ai-signin` 10:08/21:30 · `~/Library/Logs/WorkBuddyAISignin/out.log`

国际版（www.workbuddy.ai），与国内版任务独立、共用同一脚本不同凭据文件。正常 CLAIMED/ALREADY，报今日 +N、`streak_days`、`total_credits`；streak 回落同样单独指出。NEED_RELOGIN/AUTH 错误 → 动作「打开 WorkBuddy AI 客户端重新登录」。巡检禁改两个任务的凭据文件、禁混报两版结果。

### 8. AutoClaw `autoclaw-daily-signin` 10:07/21:45 · `~/Library/Logs/AutoClawDailySignin/out.log`

智谱 AutoClaw 每日 300 积分，读桌面客户端加密凭据自动续期。正常 CLAIMED/ALREADY，报 `amount`、`streak_days`。CLAIM_PENDING → 等下趟复查，禁判失败。NO_CARD/NO_GRANT → 本区无签到，短句带过。NEED_RELOGIN → 「打开 AutoClaw 桌面端重新登录」（脚本会自动刷新，巡检禁执行验证）。

### 9. MobileClaw `mobileclaw-daily-signin` 10:12/21:55 · `~/Library/Logs/MobileClawDailySignin/out.log`

移动云每日 Token 福利。正常 CLAIMED/ALREADY，报 `credits`（余额）。CLAIM_PENDING → 等下趟复查。NEED_REALNAME → 实名问题，动作写「完成移动云实名认证」。NEED_RELOGIN → 动作「从 MobileClaw 开发者工具重新复制 Authorization/Cookie 按 README 写入 .mobileclaw_state.json」，巡检禁代抄、禁打印。

## 输出（≤15 行）

9 行表，顺序：MiniMax、WorkBuddy、Raccoon、TRAE CN、豆包、CodeArts、WorkBuddy AI、AutoClaw、MobileClaw。列：任务｜今日状态｜结果｜连续/累计｜需要的动作。

- 今日状态仅：`已跑（最后 HH:MM）`/`今日未运行`/`未加载`。日志不存在 →「日志缺失，可能从未运行成功」并摘要 err。
- 连续/累计：MiniMax `第N天/M分`；WorkBuddy 与 WorkBuddy AI 写 streak+累计（分开写、禁混报）；Raccoon `—`（可带 token_days_left）；TRAE `余额M点`；豆包连续+累计额度；AutoClaw 连续天数；MobileClaw `余额N`；CodeArts `—`。
- 每格 ≤25 字；无动作写「无」。

## 约束

- 只读：不 commit、不改配置/Secret/文件；禁打印 cookie/token 值；禁执行签到脚本验证、禁 dispatch 补跑；禁恢复 Qoder（除非用户要求）。
- 基线（streak/day_no/credits、token_days_left、balance、配置变更）记入本任务 memory.md。
