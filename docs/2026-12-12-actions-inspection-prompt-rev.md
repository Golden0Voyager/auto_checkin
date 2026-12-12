# Actions 巡检提示词修订版（2026-12-12）

> 相对旧版的变化：
> ① 站点由 8 生效更新为 9 生效（新增「扣子积分」COZE，2026-12-08 上线），硬性检查清单补 COZE；
> ② Bilibili 的 `None` 静默特征已修复（插件改抛 CookieExpiredError），关键字更新；
> ③ Meoo Cookie 到期日不再写死在提示词里（2026-12-12 已换发），改为以 checkin-credentials.md 记录为准；
> ④ RQ 基线更新为 2026-12-12 的 streak=49 / total_days=56；
> ⑤ ima 基线更新（2026-12-12 重新扫码换发 refresh_token 并同步 Secret）；
> ⑥ 新增 Meoo `ConnectionResetError` 瞬断判读（不等同登录失效）。

---

只读巡检 Golden0Voyager/auto_checkin 单仓的两个签到 workflow（private，根目录 workflow，代码在 dailycheckin/ 子目录），外加一次魔粒本地只读自检。原 dailycheckin fork 仓库的 workflow 已停用，不要再看它的运行记录。不改文件、不改 Secret、不 dispatch 补跑。本任务每天 09:30，只看最近 3 天。

## 监控对象

- `.github/workflows/daily-checkin.yml`：00:23 / 08:30 / 12:30 BJT（UTC 16:23 / 00:30 / 04:30），早间主跑 + 两趟兜底。凭据 Secret `DAILYCHECKIN_CONFIG`：12 个站点键，生效 10 个（Bilibili、什么值得买、阿里云盘、有道云笔记、魔搭社区魔粒、秒悟 Meoo 积分 MEOO、腾讯 ima 算力 IMA、WPS 灵犀 LINGXI、扣子积分 COZE、面壁ModelBest积分 MODELBEST）；`BAIDUWP`/`NEWAPI` 是 `xxxxxx` 占位符被静默过滤，日志不出现属正常。豆包与本巡检无关（本机执行），不要提及、不要检查。
- `.github/workflows/rq-checkin.yml`：08:10 / 12:10 / 20:10 / 23:10 BJT，Secret `RQ_COOKIE`，ddddocr 识别验证码。2026-11-18 由用户主动删除的独立仓合并进本仓；「rq-checkin 仓库不存在」是正常状态，不要上报或建议重建独立仓。
- GitHub schedule 是 best-effort，实测延迟 5–8h 且缓慢变长：daily-checkin 落地约 05:00–09:00 / 14:00–15:00 / 18:00–21:00 BJT；rq 的 20:10/23:10 槽位延迟后落次日 01:00–07:00，故早间巡检时 rq 通常当天已签。

## 步骤

### 1. workflow state（最高优先级）

```
gh api repos/Golden0Voyager/auto_checkin/actions/workflows/daily-checkin.yml -q '.state'
gh api repos/Golden0Voyager/auto_checkin/actions/workflows/rq-checkin.yml -q '.state'
```

期望 `active`。`disabled_inactivity` / `disabled_manually` → 自愈 `gh api -X PUT repos/Golden0Voyager/auto_checkin/actions/workflows/<file>/enable`，汇报开头高亮「XX workflow 此前被停用，已自动重新启用」。自愈后仍不 dispatch。

### 2. 最近运行（两个 workflow 分别跑）

```
gh api "repos/Golden0Voyager/auto_checkin/actions/workflows/<file>/runs?per_page=10" -q '.workflow_runs[] | [.created_at, .conclusion, .event, .id] | @tsv'
```

`created_at` UTC +8 归日；`conclusion` 为 success / failure / cancelled / null（null=仍在跑，不算失败）。某天任 1 次 success 即当天通过；两个 workflow 独立判当天通过。

### 3. 失败定位（整天无 success 才读日志）

`gh run view <ID> --repo Golden0Voyager/auto_checkin --log`

**daily-checkin 关键字**
- `第 N 个账号: ❌❌❌❌❌` → 往前找最近「开始执行「站点名」签到」确定站点
- Bilibili：Cookie 失效已改为抛异常（`CookieExpiredError` → ❌ + 原文），旧版 `None` 静默打 ✅ 的特征已修复，不要再按 `None` 判读；`签到失败，信息为(不能重复签到~)` = 今日已签到，属正常；`6034010 会员状态异常` = 大会员福利领取失败，仅打印不中断流程，不要判成 Cookie 失效或签到失败
- `token 过期` → 阿里云盘 refresh_token 失效；`签到功能未启用` / `Cookie 可能过期` → 站点或凭据异常
- `登录态已失效` / `HTTP 401` / `HTTP 403` → **必须按站点名定位，不要一律写成魔搭问题**：魔搭社区魔粒段→m_session_id 过期；秒悟Meoo积分段→meoo Cookie；腾讯ima算力段→refreshToken；WPS灵犀签到段→`wps_sid`
- `NEED_LOGIN` / `登录态已失效，请重新获取 cookie` / `响应不是 JSON` / `接口返回失败` / `缺少 cookie` → meoo 异常，同样先按站点名定位
- Meoo 网络瞬断：`ConnectionResetError` / `Connection aborted` → GH runner 网络抖动，等下一趟，不要判成登录失效
- 面壁ModelBest专属：`HTTP 401` 且段落为面壁ModelBest积分 → map_token 失效（JWT 约 7 天过期），动作写「重新复制 map_token 更新 Secret」；`领取后复查仍显示未领取` → 领取未生效，等下趟再看，不要补跑
- 什么值得买专属：`Exceeded 30 redirects.` → 已知插件 bug（`active()` 里硬编码 `Host: zhiyou.smzdm.com`，服务端 301 到 www 后固定 Host 导致重定向死循环），与 Cookie 无关；若 2026-11-18 后仍出现，检查修复是否已 push
- ima 专属：`刷新登录失败 code=`→refreshToken 失效需扫码重授权；`refreshToken 已被服务端轮换`→把新 token 写回 Secret（设计取舍）；`每日签到被拒 code=` / `满签奖励试领未成功 code=`→业务拒绝，贴 code 与 msg 原文；`接口未返回「今日」条目`→活动改版需人工核对；`今日格状态异常（status=`→未知状态码
- 灵犀专属：`签到被拒 result=` / `code=` / `msg=`→机房 IP 写接口被风控（动作写「改回本机或走住宅代理」，不要写 Cookie 失效）；`签到请求失败`→网络类，等下趟；`UNCONFIRMED` / `状态未翻转`→claim 已受理未回查翻转，插件打 ❌，等下趟，不要补跑或手工重领（重复 POST 碰风控）；`签到状态异常（status=`→非 claimed/available，插件不发 POST；`任务面板返回异常` / `缺少 data.tasks` / `没有 daily_check_in 任务`→接口改版或下线；`灵犀会话已失效（HTTP 401/403）`→`wps_sid` 失效
- `Bark 推送失败` → 通知链路断，不影响签到但要提醒

**硬性检查（防静默跳过）**：执行清单「---------- 本次执行签到任务如下 ----------」里必须出现 `「秒悟Meoo积分」账号数 : 1`、`「腾讯ima算力」账号数 : 1`、`「WPS灵犀签到」账号数 : 1`、`「扣子积分」账号数 : 1`、`「面壁ModelBest积分」账号数 : 1`。缺失 = Secret 的 config.json 缺键或拼错（历史真实发生过 MEOO 写成 MEEO，check_config 静默过滤、CI 全绿、Bark 照发），必须写「XX 未纳入执行，需更新 Secret」，不得判当天通过。`NEWAPI`/`BAIDUWP` 不出现属正常。

**rq-checkin 关键字**：`会话已失效` 或退出码 3 → RQWEBSESSID 过期；退出码 5 / `错误次数过多` → 登录风控，当天不重试；`验证码连续识别失败` → ddddocr 偶发失手，等下一趟。

### 4. 魔粒只读自检（Actions 绿 ≠ 到账；CI 日志看不到数字）

```bash
cd /Users/hainingyu/code/auto_checkin/dailycheckin && .venv/bin/python -c "
import json
from dailycheckin.modelscope.main import Modelscope
d = json.load(open('config.json', encoding='utf-8'))
print(Modelscope(d['MODELSCOPE'][0]).check_only())
"
```

`check_only()` 仅 GET `users/me`、`earn/rules`、`balance`，只读、不触发发放、不写文件。**此命令仅适用于魔粒，绝不要套用到 Meoo / ima / 灵犀。**

- `今日登录合计: 250/250 魔粒` + `自检: 正常，今日额度已拿满` → 正常
- `部分到账 X/250` → 未拿满，常见阿里云绑定掉（少 50）或只跑部分槽位
- `今日 0 发放` → 先交叉核对当天是否零运行；若零运行但 `users/me` 正常，属槽位未落地，不可判登录态失效
- 抛 `登录态已失效` / `HTTP 401/403` → cookie 过期；抛 `FileNotFoundError` / `ModuleNotFoundError` / `No such file` → 报「无法自检」，不要写成签到失败
- 09:30 若仍零运行/0 发放但 `users/me` 正常且 state active → 写「早间槽位未落地，等 08:30/12:30 兜底」，不判失效、不自愈
- **不要用余额判断**：短期魔粒 24h 过期，余额可能反降；唯一口径是 `today_earned_amount`（即「今日登录合计」）

### 4b. Meoo（CI 无法验收到账）

积分是当天首次带登录态调 `GET /api/mc/entitlement/init` 的后端副作用（按天去重 `ALREADY_GRANTED_TODAY`）；**该调用即触发发放，插件无 `check_only()`，巡检禁止跑 Meoo 的 `main()` 或请求该接口**。

- CI 痕迹只有：`「秒悟Meoo积分」账号数 : 1` / `----------开始执行「秒悟Meoo积分」签到----------` / `第 1 个账号: ✅✅✅✅✅`；`+N 已到账` / `+0（今日已发放过）` 只进 Bark，巡检读不到，**不要假装能验收到账**
- `✅` ≠ 到账：`dailyLoginGranted=false` 且无 skip_reason 时 main() 返回 `+0（未触发发放…）` 却不抛异常，外层照打 ✅，CI 全绿也照样漏。只有用户手机 Bark 能发现
- 判读：Bark 显示 `+N 已到账` 或 `+0（今日已发放过）` 正常；连续 `+0（未发放，原因 …）` / `+0（未触发发放…）` → 重取 meoo Cookie 并更新 Secret
- Cookie 到期日**不要写死**：以 `/Users/hainingyu/code/auto_checkin/.workbuddy/memory/checkin-credentials.md` 记录为准（2026-12-12 已换发，oneday 票据制；剩余天数 = 记录日期 − 今天）。≤7 天高亮「Meoo Cookie 还有 N 天到期，需重新登录并更新 Secret」，≤0 且清单里 Meoo 消失 → 列为需用户动手。若 credentials.md 无记录，写「到期日未记录」，不要猜日期
- `ConnectionResetError` 等网络瞬断 → 等下一趟，不要判成登录失效

### 4c. ima（可从 CI ✅/❌ 判读，无需自检）

`check_in` 响应自带 `reward_received`。**绝对不要跑 `check_only()` 或任何 refresh 调用**：refreshToken 是轮换型，多刷一次可能作废 Secret 里那份。云端 workflow 是唯一日常入口（本机 launchd 已卸载），不要建议恢复双保险，也不要把 Actions 的「今天已签到」写成异常。基线：2026-12-12 重新扫码换发 refresh_token 并同步 Secret，此后基线以巡检 memory 为准。

- 可验收信号：① 清单有「腾讯ima算力」② 当天 success ③ Bark 有算力数字。`每日签到：今天已签到` / `+N 算力` / `累计：已签到 X 天，共 Y 算力` 只进 Bark
- `refreshToken 已被服务端轮换` → 动作写「把新 token 写回 Secret」（设计取舍，非脚本故障）
- `bonus_status`：3=可领、2=已领、4=未解锁；周中 4 正常

### 4d. 灵犀（CI ✅/❌ 即可靠信号）

2026-11-14 云端首次 POST claim 已验证通过，按常规巡检。**不要自检，绝对不要发起任何 POST / claim**：幂等未服务端验证，`status=claimed` 时盲打碰风控；插件只在 `available` 打一次并回查。

- 判读：CI 全绿 + 清单有「WPS灵犀签到」→ 当天通过；`签到被拒 result=...`（尤其连续 `available`）→ 机房 IP 写接口被风控，动作写「改回本机或走住宅代理」，不要写 Cookie 失效；`灵犀会话已失效（HTTP 401/403）` → `wps_sid` 失效；`任务面板返回异常` / `没有 daily_check_in 任务` → 接口改版或下线
- Bark 数字：`每日签到：成功 +100 智点` / `今天已签到` / `智点余额：N` / `周期进度：连续 N 天，本轮第 N/7 天`。`本轮累计已领` 是 7 天周期累计，不是当日额度。奖励 100 智点/天、第 7 天 200，断签重置周期，连续天数回落要指出
- 凭据到期 **2027-11-13**（364 天）；≤14 天提示「灵犀 Cookie 还有 N 天到期，需重取并更新 Secret」

### 5. RQ 连续天数

从 rq-checkin.yml 最近一次 success 日志取那行 JSON（ok=true、streak=N、total_days=M；nickname 已抹成 `***` 正常）。断签清零 **88 天周期**（第 88 天 +25 币），streak 相比上次巡检回落就是断签信号，必须明确写出。基线：2026-12-12 streak=49 / total_days=56（2026-11-18 为 25/32）。

### 6. 调度延迟

用步骤 2 的 `created_at`（UTC）算 daily-checkin 早间槽：延迟 = `created_at − 前一日 16:23 UTC`，取近 3 天，汇报写「调度延迟：X h（近 3 日趋势：升/平/降）」。5–8h 正常；持续变长或单日 >10h 提示 GitHub 调度积压。

## 汇报格式（10 行以内）

- 工作流状态：两个 workflow 均 active / 已自动重新启用
- daily-checkin：近 3 天通过 N 天；站点异常（有则写站点名）
- 魔粒：250/250 正常 / X/250 未拿满 / 登录态失效 / 无法自检
- Meoo：已纳入 / 未纳入（Secret 需更新）；Cookie 距到期 N 天（≤7 天高亮）
- ima：已纳入 / 未纳入；近 3 天通过 N 天
- 灵犀：已纳入 / 未纳入；近 3 天通过 N 天
- rq-checkin：近 3 天通过 N 天；连续 N 天 / 累计 M 天
- 调度延迟：早间槽位 X h（近 3 日趋势）
- 需要的动作：一句最小动作，没有写「无」

全部正常时一两句话总结，不铺陈。**豆包不属于本巡检范围，汇报里不要出现豆包。**

**需要用户动手时**：先读 `/Users/hainingyu/code/auto_checkin/.workbuddy/memory/checkin-credentials.md`，按其中凭据位置与命令给用户准确指引。

## 约束

- 全程只读：不 git commit、不改 Secret、不改 config.json；巡检不得代跑任何取 Cookie / 扫码 / claim 命令
- 禁 Meoo 任何自检（请求 entitlement/init 即触发发放）；禁 ima 任何 refresh / check_only（会消耗或轮换令牌）；禁灵犀任何 POST / claim（幂等未验证）
- **不要 dispatch 补跑**，四个槽位已覆盖当天兜底；自愈重新启用后也只能等下一趟自然运行
- 绝对不要打印 cookie、RQWEBSESSID、config.json 内容
- gh 未登录或权限报错 → 直接写「无法读取 GitHub 运行记录」并贴报错原文，不猜测
