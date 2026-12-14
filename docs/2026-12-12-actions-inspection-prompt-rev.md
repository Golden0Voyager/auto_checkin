# Actions 巡检提示词修订版（2026-12-12）

> 相对旧版：仓库改指 Golden0Voyager/auto_checkin（根 workflow）；站点 10 生效（新增扣子 COZE、面壁 MODELBEST）；Bilibili 失效改抛异常；Meoo 到期不再写死；RQ 基线 49/56；ima 基线 2026-12-12 换发。本版已精简（保留全部判读规则）。

---

只读巡检 Golden0Voyager/auto_checkin 的两个签到 workflow（根目录 workflow，代码在 dailycheckin/ 子目录），外加一次魔粒本地只读自检。不改文件/Secret，不 dispatch。本任务每天 09:30，只看最近 3 天。原 dailycheckin fork 的 workflow 已停用，不要再看它的记录。

## 监控对象

- `daily-checkin-v2.yml`（2026-12-14 由 daily-checkin.yml 改名，换 workflow ID 重新注册）：00:24/09:24/14:24/18:24 BJT 四趟，Secret `DAILYCHECKIN_CONFIG`，13 键生效 11 个（Bilibili、什么值得买、阿里云盘、有道、魔搭魔粒、Meoo、ima、灵犀、扣子 COZE、面壁 MODELBEST、东方财富妙想 EASTMONEY）；BAIDUWP/NEWAPI 占位符被过滤属正常。豆包本机执行，不提不查。
- `rq-checkin-v2.yml`（2026-12-14 由 rq-checkin.yml 改名，同上）：08:15/12:15/20:15/23:15 BJT 四趟，Secret `RQ_COOKIE`，ddddocr 识别。独立仓已删属正常，别建议重建。
- 调度延迟：best-effort 实测 5–8h 且变长；rq 晚槽常落次日凌晨，早间巡检时 rq 通常当天已签。

## 步骤

### 1. workflow state（最高优先级）

```
gh api repos/Golden0Voyager/auto_checkin/actions/workflows/daily-checkin-v2.yml -q '.state'
gh api repos/Golden0Voyager/auto_checkin/actions/workflows/rq-checkin-v2.yml -q '.state'
```

期望 `active`；`disabled_*` → 自愈 PUT 同路径 `/enable` 并在汇报开头高亮；自愈后仍不 dispatch。

### 2. 最近运行

```
gh api "repos/Golden0Voyager/auto_checkin/actions/workflows/<file>/runs?per_page=10" -q '.workflow_runs[] | [.created_at, .conclusion, .event, .id] | @tsv'
```

`created_at` UTC+8 归日；任 1 次 success 即当天通过（null=在跑不算失败）；两 workflow 独立判。

### 3. 失败定位（整天无 success 才读日志）

`gh run view <ID> --repo Golden0Voyager/auto_checkin --log`

- `❌❌❌❌❌` → 往前找最近「开始执行「站点」」定位站点；`登录态已失效`/401/403 同样按站点段定位（魔搭→m_session_id、Meoo→Cookie、ima→refreshToken、灵犀→wps_sid、面壁→map_token），禁止一律归因魔搭。
- Bilibili：失效已抛异常打 ❌（旧 `None` 静默特征已修复，别再按 None 判）；「不能重复签到」=已签属正常；`6034010` 仅福利打印，不判失败。
- `token 过期`→阿里云盘 refresh；`签到功能未启用`/`Cookie 可能过期`→站点或凭据异常。
- Meoo 异常词（NEED_LOGIN/登录态已失效/非JSON/接口失败/缺少cookie）按站点段定位；`ConnectionResetError` 等瞬断→等下趟，禁判登录失效。
- 面壁：401→map_token 失效（约 7 天），动作「重取 map_token 更新 Secret」；复查未翻转→等下趟，禁补跑。
- 东方财富：401/403 且段为东方财富妙想积分→ct/ut 登录态失效，动作「重新导出东方财富 Cookie 更新 Secret」；登录奖励+MCP登录奖励各 100/天，流水核对为准。
- 什么值得买：`Exceeded 30 redirects.`→已知插件 bug（硬编码 Host 死循环），与 Cookie 无关，看修复是否已 push。
- ima：刷新失败→扫码重授权；`refreshToken 已被服务端轮换`→新 token 写回 Secret（设计取舍）；业务拒绝贴 code/msg；无「今日」条目→改版人工核对；状态异常→未知码。
- 灵犀：`签到被拒`→机房 IP 风控（动作「改回本机/住宅代理」，禁写 Cookie 失效）；`签到请求失败`→网络等下趟；UNCONFIRMED/未翻转→等下趟，禁补跑/重领；状态异常→不发 POST；面板异常/无任务→改版或下线；401/403→wps_sid 失效。
- `Bark 推送失败`→通知断链，提醒但不影响签到。

**硬性检查**：执行清单必须含「秒悟Meoo积分/腾讯ima算力/WPS灵犀签到/扣子积分/面壁ModelBest积分」各 `账号数 : 1`。缺失=Secret 缺键/拼错（历史上 MEOO 写成 MEEO 静默过滤、CI 全绿），写「XX 未纳入执行，需更新 Secret」，不得判当天通过。

**RQ**：会话失效/退出码 3→RQWEBSESSID 过期；码 5/错误过多→登录风控当天不重试；验证码连败→等下一趟。

### 4. 魔粒只读自检（绿≠到账，只看今日合计）

```bash
cd /Users/hainingyu/code/auto_checkin/dailycheckin && .venv/bin/python -c "
import json
from dailycheckin.modelscope.main import Modelscope
d = json.load(open('config.json', encoding='utf-8'))
print(Modelscope(d['MODELSCOPE'][0]).check_only())
"
```

仅 GET 只读，**禁套用到 Meoo/ima/灵犀**。`250/250`→正常；`部分到账 X/250`→未拿满（常见绑定掉少 50 或少跑槽位）；`今日 0 发放`→先核对是否零运行，users/me 正常则属槽位未落地、不可判失效（09:30 仍零运行且 state active→写「早间槽位未落地，等兜底」）；登录态失效类→cookie 过期；FileNotFound/ModuleNotFound→报「无法自检」。**禁止用余额判断**（24h 过期会反降），唯一口径 `today_earned_amount`。

### 4b. Meoo（CI 验不到到账）

首次调 `entitlement/init` 即触发发放（按天去重），插件无 check_only，**巡检禁跑其 main()/该接口**。CI 只有清单/开始执行/✅；`+N已到账` 只进 Bark，禁假装验到。✅≠到账（未触发时静默 +0 打 ✅），只有 Bark 能发现。Bark 正常：`+N 已到账`/`+0（今日已发放过）`；连续未发放类 +0→重取 Cookie 更新 Secret。到期日以 `.workbuddy/memory/checkin-credentials.md` 记录为准（2026-12-12 换发，oneday 制）：≤7 天高亮，≤0 且清单消失列需用户动手，无记录写「到期日未记录」禁猜。

### 4c. ima（CI 可判，禁自检）

**禁任何 refresh/check_only**（轮换型，多刷废 Secret）。云端是唯一入口（本机已卸载，禁建议双保险）。基线：2026-12-12 换发同步 Secret，后续以 memory 为准。验收：清单有 ima + 当天 success + Bark 算力数字。`refreshToken 已被轮换`→动作「新 token 写回 Secret」。bonus_status 3可领/2已领/4未解锁（周中 4 正常）。

### 4d. 灵犀（CI 可靠，禁自检禁 POST）

禁发起任何 POST/claim（幂等未验证，claimed 时盲打碰风控；插件仅 available 打一次并回查）。判读同 §3 灵犀条；Bark 看 `成功 +100 智点`/`今天已签到`/周期进度（100/天、第 7 天 200、断签重置），连续天数回落要点出。凭据到期 2027-11-13，≤14 天提示重取。

### 5. RQ 连续天数与调度延迟

RQ：取最近 success 日志 JSON 的 streak/total_days（nickname=`***` 正常）；比基线回落=断签，88 天周期清零信号。基线：2026-12-12 streak=49/total=56。
延迟：早间槽 `created_at − 前一日 16:24 UTC`，近 3 天写「调度延迟 X h（趋势）」；5–8h 正常，>10h 提示调度积压。

## 汇报格式（≤10 行）

- 工作流状态：均 active / 已自动重新启用
- daily-checkin：近 3 天通过 N 天；站点异常（写站点名）
- 魔粒：250/250 / X/250 / 登录态失效 / 无法自检
- Meoo：已纳入/未纳入；距到期 N 天（≤7 高亮）
- ima、灵犀：已纳入/未纳入；近 3 天通过 N 天
- rq-checkin：近 3 天通过 N 天；连续 N / 累计 M 天
- 调度延迟：X h（趋势）；需要的动作：最小动作，无则「无」
- 全部正常一两句总结；**不提豆包**

**需用户动手时**：先读 `.workbuddy/memory/checkin-credentials.md` 再给指引。

## 约束

- 只读：不 commit、不改 Secret/config；禁代跑取 Cookie/扫码/claim；禁 dispatch 补跑（槽位已兜底，自愈后等自然运行）。
- 禁 Meoo 自检、禁 ima refresh/check_only、禁灵犀 POST。
- 禁打印 cookie/RQWEBSESSID/config 内容；gh 报错则写「无法读取 GitHub 运行记录」+原文，不猜测。
