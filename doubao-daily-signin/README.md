# 豆包「天天领额度」自动签到（macOS）

每天自动领豆包 PC 端「做任务 领额度」里的**每日签到**，并顺手领取已达成的**里程碑奖励**。

**不需要抓包、不需要开调试端口、不需要 CDP。** 登录态直接从豆包客户端（内嵌
Chromium）的 Cookies 库读取，密钥在系统钥匙串里。

---

## 它做什么 / 不做什么

| 做 | 不做 |
|---|---|
| 每日签到（+200 额度，周一翻倍） | 不碰另外 10 个 `chat_activity` 任务——那些要真跑 AI，会消耗额度 |
| 领取 `task_status=2` 的里程碑（500/+200、2000/+500、5000/+1300） | 不修改、不上传、不外发任何凭据 |
| 领取后重拉详情复核累计额度 | 不在登录态失效时尝试任何绕过手段 |
| 幂等：今日已签只查询不发请求 | 不用 OCR / 模拟点击，纯 HTTP |

---

## 为什么不用抓包（技术要点）

豆浆（豆包）macOS 客户端是 Chromium 套壳，Cookie 用 Chromium 标准方案加密：

```
钥匙串 service: Doubao Browser Safe Storage   ← 注意不是 Doubao Safe Storage
       ↓ security find-generic-password -s <service> -w
口令
       ↓ PBKDF2-SHA1(salt="saltysalt", 迭代 1003, 输出 16 字节)
AES-128 密钥
       ↓ AES-128-CBC，IV = 16 个空格，密文去掉 v10 前缀
明文
       ↓ **剥掉前 32 字节**
真正的 cookie 值
```

最后那一步是**关键**：豆包在明文前附加了 32 字节应用层头。社区逆向笔记
`hiclaw168-163/auto-signin-kit` 在 macOS 上判定「本地解密未破解、穷尽约 300 种组合」，
卡的就是这一步——填充校验能通过，但内容是二进制，于是被当成失败。

另外，活动面板 webview 用的是 **`Profile 4`**，它持有最新会话；`Default` 里的
`sessionid` 可能已经失效（接口回 `code=2`）。所以脚本会逐个 profile 试，并把可用的
那个记到 `.db_state.json` 里，下次直接用。

---

## 快速开始

前提：本机装了豆包客户端并**登录过**（`/Applications/Doubao.app`）。

```bash
cd ~/Code/auto_checkin/doubao-daily-signin

python3 db_signin.py --doctor     # 离线自检：钥匙串、Cookie 库、可解密性
python3 db_signin.py --probe      # 联网只读：报告哪个 profile 的会话有效
python3 db_signin.py --dry-run    # 只查询今天签没签，不领取
python3 db_signin.py              # 真正签到
bash install-launchd.sh           # 装定时任务（07:20 / 21:20 + 登录补跑）
```

第一次读钥匙串会弹「允许访问」，选**始终允许**即可，之后不再打扰。

---

## 用法

| 命令 | 说明 |
|---|---|
| `python3 db_signin.py --doctor` | 纯本地自检，不联网。检查钥匙串条目、客户端目录、每个 profile 能否解出 `sessionid`、历史连续失败数 |
| `python3 db_signin.py --probe` | 逐个 profile 打一次只读详情请求，输出 `code` 与累计额度。排查「到底哪个 profile 有效」用这个 |
| `python3 db_signin.py --dry-run` | 完整走一遍流程但不发签到/领奖请求，也不写状态文件 |
| `python3 db_signin.py` | 正常签到 |
| `python3 db_signin.py --json` | 一行 JSON，launchd 与日志用 |

输出示例：

```json
{"time": "2026-11-11 23:36:12", "daily_claimed": false, "milestones_claimed": [],
 "profile": "Profile 4", "account": "金漫游", "total_amount": 200,
 "progress": "连续 1 天，累计 200 点额度，距 500 点还差 300",
 "result": "ALREADY", "report": "今天已签到"}
```

`result` 取值：

| 值 | 含义 | 退出码 |
|---|---|---|
| `CLAIMED` | 本次真的领到了（签到或里程碑） | 0 |
| `ALREADY` | 今天已签过，幂等放行 | 0 |
| `PARTIAL` | 有部分成功、有部分被拒 | 1 |
| `ERROR` | 全部失败（非鉴权原因） | 1 |
| `NEED_AUTH` | 登录态不可用，需要人工打开客户端登录 | 1 |

---

## 登录态怎么维持

- **有效期**：豆包网页会话 `sessionid` 属长期 cookie（社区实测约 30 天），签到成功会顺延。
- **失效信号**：接口返回 `code=710012001` 或 `code=2`，脚本判定 `NEED_AUTH` 并退出非 0。
- **恢复方式**：打开豆包客户端登录一次（`open -a Doubao`），Cookie 落盘后下次排程自动恢复。
  **不需要重新抓包，也不需要改任何配置。**
- **客户端运行时 Cookie 可能滞后**：最新会话可能只在内存里，磁盘库停在最后一次落盘时间。
  遇到 `NEED_AUTH` 时脚本会先判断客户端是否在跑，并给出「先完全退出豆包再试」的提示。

---

## 定时任务

`install-launchd.sh` 注册 `doubao-daily-signin`：

- 排程：每天 **07:20** 主跑、**21:20** 兜底，外加 `RunAtLoad`（登录/开机补跑）
- 日志：`~/Library/Logs/DoubaoDailySignin/out.log`（每次一行 JSON）、`err.log`
- 卸载：`bash uninstall-launchd.sh`（只停任务，Cookie / 日志 / 状态都保留）

沿用 `~/Code/auto_checkin` 既有约定：

| 约定 | 原因 |
|---|---|
| plist 只写 `/bin/bash` + `run-signin.sh`，解释器运行时现查 | 2026-10-27 教训：`ProgramArguments` 直指 `/opt/homebrew/bin/python3`，Homebrew 换版本后任务以 `78: EX_CONFIG` 秒退且日志零输出 |
| 写新 plist 前备份，`bootstrap` 失败自动回滚 | 不丢掉已有任务 |
| 用 `launchctl print` 判活，不用 `list \| grep` | `list` 实测会漏判 |
| 装完做健康检查：`out.log` 有没有新行 | 78 秒退时日志零输出，必须能看到输出才算真被 exec |

> **注册必须由你在终端执行一次**：非 GUI 登录会话（比如某些自动化环境）里
> `launchctl bootstrap` 会返回 `5: Input/output error`，连只执行 `/bin/echo` 的极简
> plist 也一样失败——这是会话权限限制，不是配置问题。

---

## 与社区方案对比

2026-11-11 用 GitHub 检索 + 代码级特征词（`Doubao Browser Safe Storage`、
`campaign/landing/checkin`、`pc_incentive_task_mvp_v3`）扫过：

| 项目 | 取登录态方式 | 差异 |
|---|---|---|
| `aombom/doubao-qx`（★10，无 LICENSE） | Quantumult X 抓 Cookie | 协议记录最完整，含里程碑领取；依赖手工抓包 |
| `meliissy/doubao-daily-checkin`（★?，MIT） | 手工配置 Cookie + Actions | 配置驱动，有测试；Cookie 需人工定期换 |
| `xmyfun/doubao-checkin`（MIT） | CDP 连客户端 9225 调试端口 | 要开无鉴权调试端口，安全面更大 |
| `mubai2464/doubao-checkin` | Playwright 登录态 + Actions | Actions 跑美国 IP，有风控风险 |
| `hiclaw168-163/auto-signin-kit` | 笔记形式 | 明确写「macOS 本地解密未破解」，只走 CDP |
| **本项目** | **直接读客户端 Cookie 库 + 钥匙串解密** | 免抓包、免调试端口、免第三方服务；纯标准库 + 可选 AES 后端 |

**查重结论**：不做公开仓库也不做 GitHub Actions——Cookie 在 macOS 钥匙串里，
Actions 环境根本拿不到。这是本项目与上面所有方案的**结构性差异**，
也是它只能本地跑的原因。

协议事实参考上面这些仓库的公开实现，代码为独立重写，未复制其源码。

---

## 已知风险

1. **前端已在加签名**：2026-11-07 起活动页请求开始带 `a_bogus` / `msToken` / `web_id`。
   目前裸 HTTP 仍可用；若服务端改为强校验，签名失效，只能退回界面手动点。
2. **活动改版**：`campaign_group_code` 或 `campaign_code` 变了，脚本会报
   「活动详情里没有「每日签到」任务，活动可能已改版」，不会瞎猜着重试。
3. **额度不是 API 余额**：这是「活动额度」，只能在豆包产品内用，不能调开放平台接口，
   不能提现。有效期以客户端说明为准（社区实测 30 天，非当日清零）。
4. **只签到一个动作**：另外 10 个任务是「真跑 AI 才发奖」，脚本刻意不碰。
5. **钥匙串授权**：若定时任务读不到口令（例如登录钥匙串未解锁），会报
   `NEED_AUTH`；在「钥匙串访问」里给 `/usr/bin/security` 放行即可。

---

## 故障排查

```bash
# 任务有没有被真正执行
launchctl print gui/$(id -u)/doubao-daily-signin | grep -E "state|last exit code"

# 最近几次结果
tail -3 ~/Library/Logs/DoubaoDailySignin/out.log

# 登录态到底哪个 profile 有效
python3 db_signin.py --probe

# 离线看本地状态
python3 db_signin.py --doctor
```

| 现象 | 处理 |
|---|---|
| `78: EX_CONFIG` + 日志零输出 | 程序根本没被 exec，不要去查脚本逻辑；重跑 `install-launchd.sh` |
| `NEED_AUTH` 且客户端在跑 | 完全退出豆包（⌘Q）后再跑，让 Cookie 落盘 |
| `code=2` 但客户端能用 | 该 profile 会话已失效，换 `--probe` 里标记 valid 的那个（脚本会自动换） |
| 解密全部返回 `None` | 客户端改了加密方案；用 `--probe` 确认，必要时退回界面手动签到 |
| `NO_ACTIVITY`（`code=710010702 系统错误`） | **账号 / 活动侧状态，不是脚本故障**。见下方专节，不要改配置、不要反复重跑 |

### `710010702` 是什么（2026-11-12 初判，2026-11-13 已更正）

> **⚠️ 下面「与请求侧无关 / 账号活动侧」的结论是错的，2026-11-13 检索社区源码后已推翻。**
> 真实主因是 **纯 HTTP 缺 `a_bogus` 签名 + 设备指纹参数**，详见文末「更正」一节的
> 成功案例清单。本节保留原始排除实验记录，仅作为「哪些变量不足以解决」的证据。

`POST /alice/ug/campaign/landing/checkin` 返回 `{"code":710010702,"msg":"系统错误","data":null}`。
维护中的社区实现 `dsh-checkin-all@1.0.1` 把它命名为 `NO_ACTIVITY`，注释写的是
「服务端认这个 cookie，但这个账号没有可领的签到活动」；`techysy/CreditDaddy` 也把
工作版 / 飞书企业账号归到这一码。**它不是 `710012001` 登录失效**。

本项目 2026-11-12 做了排除实验，确认**下列变量单独调整都不足以解决**：

| 试过的变量 | 结果 |
|---|---|
| 补齐桌面 webview 全部指纹参数（`version_code` / `pc_version` / `web_platform` / `web_id` / `tea_uuid` / `use-olympus-account` 等） | 仍 710010702 |
| 换成 `DoubaoDesktop/2.32.6 Chrome/147` UA + `Origin` / `Referer` | 仍 710010702 |
| body 换 `campaign_group_code` / `campaign_code` / `campaign_item_code` / `task_kind` / `scene=daily_signin` | 仍 710010702 |
| 路径加 / 去尾斜杠；URL 补 `msToken`、`web_id` 查询参数 | 仍 710010702 |
| 重启客户端刷新 Cookie（排除旧快照）、客户端在线时重跑 | 仍 710010702 |
| 改走 `item/reward/claim` | 返回 `code=0` 但只是「领取结果确认中」，回查额度未变 |

同期 `v3/detail` 始终 `code=0`，账号是个人号（`is_staff_user=false`）、面板里有
`daily_signin` 任务且 `checked_in_today=false`，但 `task_status=1`（按本项目口径是
「未解锁 / 不可领取」）。所以现象是：**面板还在，领取闸门没开**。可能原因包括活动灰度、
资格回收、或改版后需要先满足客户端内的活跃条件。

脚本侧的正确处理（已实现）：单独归类 `NO_ACTIVITY`，`needs_attention=true` 但
`retry_next_run=false`，hint 明确写「打开客户端确认入口、必要时手动领取，不要反复重跑」。
**不要把它当地网络/凭据故障去改配置**，那只会刷屏并招风控。

要进一步定位只能抓客户端真实领取请求。注意：豆包桌面端的 CDP 只暴露 `Network` 域，
`Runtime.evaluate` / `Page.captureScreenshot` 都返回内部错误，且其 API 请求疑似走
Electron 主进程而非页面 target——页面级抓包抓不到，需要本地代理。

### 更正：`710010702` 的真实主因与社区成功案例（2026-11-13）

检索 GitHub 后找到多个**有真机成功记录**的实现，它们一致指向请求签名 / 设备指纹，
而不是账号资格。按可信度排序：

| 项目 | 星 / 更新 | 成功做法 | 关键证据 |
|---|---|---|---|
| `smart-open/TraeWorkAssistant` | 476★ / 11-11 | 本地代理抓客户端**真实请求**，复用完整 query + UA + 设备 Cookie | 源码注释原话：「修复 CLI 签到 710010702 system error：客户端参数集含 `device_id` / `web_id` / `fp` 等设备指纹，CLI 缺失被风控拒绝」；参数按 sessionid 分账号存、24h 新鲜期 |
| `wangmingdong/workbuddy-signin` | — | Playwright 打开豆包页，**在页面内 fetch** 让前端包装层自动补 `a_bogus`；或直接点官方客户端 UI | 源码注释：「写接口强制要求 `a_bogus` 签名，由前端包 `window.fetch` 算出，closure 内无法直接调用」「2026-10-31 起脚本化 checkin 一律 710010702，只有官方客户端 UI 点击能成功」 |
| `xmyfun/doubao-checkin` | 2★ / 11-09 | macOS 专版，CDP 驱动**真实客户端 UI 点击**「立即签到」，用完还原客户端 | README 兼容性表有真机记录：2.33.3 / 2.33.5 / 2.34.6 各成功签到；明确「脚本用客户端自己的登录态，不读不存凭证」 |
| `L0NE-6/DoubaoWork-Daily` | 5★ / 11-10 | 纯 HTTP，但补齐 `aid=1044603`（**豆包工作专用，不是 497858**）、`device_id` / `web_id` / `fp=verify_*`、`Agw-Js-Conv` 头、先发 `landing/report` 事件 | 源码对 710010702 的提示：「需要官方活动页 SDK 生成的 `biz_params` / `AgwCommonParam`，纯 HTTP 无法可靠完成」；issue #1（11-12）有人反馈脚本跑后连手动签到也被封一天 |
| `dreamsoldierwang-spec/doubao-daily-checkin` | 1★ / 11-01 | 无头浏览器访问活动页点「立即签到」 | 自动从本机客户端版本构造 `SamanthaDoubao/<版本>` UA |
| `meliissy/doubao-daily-checkin` | 0★ / 10-23 | GitHub Actions 纯 HTTP | **早于 10-31 风控收紧，参考价值低** |

**为什么之前那套排除实验会误判**：我们试的「补齐指纹参数」用的是 `dsh-checkin-all` 的
`COMMON_PARAMS`（`web_id` / `tea_uuid` 由账号种子派生 + `web_platform=desktop`），
缺的恰恰是 `device_id`、`fp=verify_*`、`Agw-Js-Conv`、`agw-js-conv`、
`AgwCommonParam` / `biz_params`，以及最关键的 **`a_bogus` 一次性签名**（前端 SDK 闭包
生成，CLI 无法可靠复现）。所以「试过指纹参数仍失败」只能说明**试的那组不完整**，
不能推出「与请求侧无关」。

**本机能直接落地的路线**（按侵入性从低到高，均未执行）：
1. 用本机 Chrome（已有 9222 调试端口）打开活动页，在**页面上下文内 fetch** 让 SDK 补签；
2. 装 `xmyfun/doubao-checkin`（macOS 原生、真机验证过），但要重启客户端、且 2.35.12
   比它验证过的 2.34.6 新，选择器需复核；
3. 本地代理抓一次客户端真实领取请求，把完整 query 存下来复用（TraeWorkAssistant 做法）。

⚠️ 另有一条风险线索：`L0NE-6` issue #1 与 `xmyfun` 注释都提到，脚本化签到尝试可能
触发账号级风控，导致**连官方客户端手动点击也失败一段时间**——这与 11-13 观察到的
现象吻合。若以后再排查，应先把自动任务停掉、静置一天再做对照。

### 2026-12-12 复核：补齐点击上报，纯 HTTP 路线回归

任务自 2026-11-28 因 CDP 工具目录消失停摆。复核社区实现
（`yuw868349-commits/doubao-checkin`，2026-12-01 更新）发现两个可落地的差异：

1. **签到前先上报点击**：真实前端会先 `POST /alice/ug/campaign/landing/report`
   （`event_type=click`、`biz_event_name=daily_signin`），缺了它 `checkin`
   可能直接被服务端拒绝——这与上文 L0NE 实现「先发 landing/report 事件」一致。
   本项目此前从未发这个上报。已补上（`db_signin.py` 的 `report_click`），
   实测上报返回 `code=0`，其后 checkin 返回 `code=0`（`idempotent=true`）。
2. **710010702 重新定性**：不再归类为「无活动」静默放弃，改为
   `SIGNIN_CLOSED`——平台临时拒绝（灰度/风控/时段），登录态正常，
   等下趟排程重试（社区口径：入口恢复后同一请求可成功）。

`run-signin.sh` 已切回纯 HTTP（v3），删除对已消失的 CDP 工具目录的依赖；
launchd 重新安装（10:10 / 21:20，2026-12-12）。首次未签到状态下的真实领取
验证在次日首趟；若连续多日 `SIGNIN_CLOSED`，再回退评估 CDP 点击方案
（xmyfun，客户端版本需先复核选择器）。

---

## 文件说明

| 文件 | 作用 |
|---|---|
| `db_common.py` | 钥匙串、AES 解密、Cookie 库解析、HTTP、活动数据解析、状态读写 |
| `db_signin.py` | 主脚本：`--doctor` / `--probe` / `--dry-run` / `--json` |
| `run-signin.sh` | launchd 入口，运行时解析 Python 与 AES 后端 |
| `install-launchd.sh` / `uninstall-launchd.sh` | 安装 / 卸载定时任务 |
| `tests/test_offline.py` | 49 个纯离线单测（全程 mock，不联网、不读真实钥匙串） |

## 自测

```bash
python3 -m unittest discover -s tests -v
ruff check --select F,E9,N818,E731,C408,B904,E501 db_common.py db_signin.py tests/test_offline.py
```
