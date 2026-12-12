# 小浣熊每日积分：社区实现调研（2026-12-12）

> 背景：2026-12-09 上游把每日 300 积分改成「当天显式领取 + 阿里云验证码 2.0」：
> `POST /api/web/points/v2/daily-claim/prepare` → `claim_token`，
> `POST /api/web/points/v2/daily-claim` body `{claim_token, captcha_param}`。
> 本机原方案（GET setting_info 副作用发放）失效，2026-12-12 已改为
> 「检测 + 系统通知 + 人工拖滑块 + 账单回查」的半自动方案。
> 本文档是当天的代码调研结论，所有链接均为一手仓库源码/提交记录。

## 结论摘要

1. **没有人破解滑块。** 跟进改版的仓库一致结论：`captcha_param` 只能由官方
   AliyunCaptcha SDK 在真实浏览器上下文产出；空串 → `100000 request_body_error`，
   假串 → `1000201 captcha_invalid`（justin0406 的提交信息里有实测记录）。
2. **大多数仓库的最终形态就是我们现在的半自动方案**：读 `setting_info.daily_point_claim`
   判状态，`claimable` 时提示人工领取，`claimed` 记已签，不代过验证码
   （justin0406/raccoon2api-hub、qingyiwss/token-gateway、zcvic/token-farm、
   DaBinBinah/xiaohuanxiong-bridge、xxhhlk/magpie-raccoon-auth）。
3. **唯一给出全自动实测的例外是 mickeu/raccoon-gateway**：宿主 App 用 WKWebView
   打开官网页面，在页面上下文里跑官方 SDK 的整条领取链路（prepare → 初始化
   验证 → claim），提交信息称「实测 16/18 账号自动领取成功」。原理不是破解：
   阿里云无感验证在真实 WebKit 环境里风险分低时直接放行回调；Playwright 的
   Chromium 带自动化指纹，所以我们昨天弹了滑块。
4. **没有任何迹象表明存在无需验证码的服务端领取端点**；旧的
   desktop/mobile login points grant 已恒返回 `granted:false`（justin0406 提交记录）。
5. 工程上多家的做法与我们一致：以收入账单（`points/v2/bills?type=income`）为
   到账判据、不轻信接口返回；账号间错峰、失败有限重试、验证码失败不逐号硬撞。

## 仓库逐个盘点

### 已跟进 12-09 改版

| 仓库 | 最后更新 | 领取策略 | 证据 |
|---|---|---|---|
| mickeu/raccoon-gateway | 2026-12-12 | **全自动尝试**：Go 层先空验证码试探一次，放行则全量领取；宿主层 WKWebView 跑官方 SDK 链路（`app/WBClaimRunner.m` 的 `kClaimJS`：注入 SDK → prepare → `initAliyunCaptcha`（SceneId `1pkmy0x3`，prefix `hk1r5l`）→ 600ms 后点隐藏按钮触发验证 → 回调后 claim；35s 无回调判失败）。提交 `fae487d` 称实测 16/18 成功，余下按 10 分钟重试；`d8efbef`（12-12）改为失败账号 3 分钟补一轮、验证等待 35 秒 | github.com/mickeu/raccoon-gateway `go/claim.go`、`go/claim_native.go`、`app/WBClaimRunner.m` |
| justin0406/raccoon2api-hub | 2026-12-12 | 半自动：`probe_daily_claim` 只调 prepare 判槽位；探到后等 3 秒重读账单（实测无验证码放行时到账比探测晚几秒落库），仍未到账才标「待人工领取」并给领取页；当日标记防重复探测。数据源自 niyouqianma/workbuddy2api-hub 抽取，公式见 README「吸收来源」表 | `raccoon_client.py:4100` `probe_daily_claim`；提交 `ebaecbc`（12-11）、`279069f`（12-12） |
| qingyiwss/token-gateway | 2026-12-11 | 半自动：`fetchRaccoonClaimStatus` 以 setting_info 的 `daily_point_claim` 为主判据、账单为兜底；`signInRaccoon` 已弃用为只查状态。`prepareRaccoonClaim`/`claimRaccoonPoints` 仅备好接口，明确只接受官方滑块返回值 | `src/claim.js`（头部注释仍残留旧「user_info 续期」说法，与代码不一致，以代码为准） |
| zcvic/token-farm | 2026-12-11 | 半自动 + 人工逃生口：仅在账号显式保存了人工填入的 `captchaParam` 时才提交 claim，否则不发注定失败的请求（避免 `claim_busy` 503 与失败记录）；`enabled=false` 时忽略 status | `server/platforms/raccoon/adapter.py` `_try_daily_claim` |
| DaBinBinah/xiaohuanxiong-bridge | 2026-12-10 | 半自动：`dailyClaimOf` 读 setting_info，`claimable` 返回 `captcha` 结局 + 领取提示，30 分钟后再查 | `src/usage.mjs` `performCheckIn` |
| xxhhlk/magpie-raccoon-auth | 2026-12-09 | 半自动：明确声明「插件不代领——它从不替人完成验证码」；claimable 记 `captcha`，账单核对到账才记 done；并记录了 v2 bills 逐页游标读、v1 bills 对 oauth 态 403 等细节 | `index.mjs:1372` 起、`README.md:14` |

### 尚未跟进（仍为旧 setting_info 模型，12-09 后已失效）

| 仓库 | 最后更新 | 说明 |
|---|---|---|
| L0NE-6/Raccoon-Daily | 2026-11-24 | 微信扫码/网页授权 + refresh 轮换落盘的原始实现，协议部分仍可参考 |
| zixiang0520/raccoon-checkin-web | 2026-11-30 | 多账号面板，仍走 setting_info 触发 |
| Ckarefulon/dsh-providers-hub-enhance | 2026-11-15 | setting_info 每日签到补丁，改版前结论 |
| clzwqoii/aipunch | 2026-11-13 | 有效期档位判据来源，改版前 |
| a1141171521/dsh-multi-agent-gateway | 2026-12-05 | RACCOON-API.md 端点表，改版前的桌面协议 |
| Ayanguser/SigninHub | 2026-12-10 | 手机端多平台签到聚合，未见 raccoon 的 daily-claim 实现 |

## 可借鉴的具体做法（按价值排序）

1. **WKWebView 官方 SDK 链路（mickeu，已验证 16/18）**：在真实 WebKit 上下文里
   加载 `https://o.alicdn.com/captcha-frontend/aliyunCaptcha/AliyunCaptcha.js`，
   用官方参数（SceneId `1pkmy0x3`、prefix `hk1r5l`）初始化，prepare 拿 token 后
   程序化点击隐藏按钮触发验证，无感放行时回调即带 `captcha_param`，随即 claim；
   35 秒无回调按失败回落人工。非持久化数据存储 + 注入 `raccoon_token` cookie。
   这是目前唯一有全自动实测的路径，值得在我们本机复刻验证（macOS 原生 WebKit，
   不用 Playwright Chromium）。
2. **prepare 探到槽位后 3 秒重读流水（justin0406）**：存在「无验证码放行但落库
   晚几秒」的情形。我们的 NEED_CLAIM 通知可加一拍复查，减少误报人工领取。
3. **验证码失败不逐号/逐次硬撞（mickeu Go 层、zcvic）**：一旦确认当天要人工验证，
   当天不再重复发注定失败的 claim 请求。我们是单账号，影响小，但思路可保留：
   WebView 尝试失败后当天只提醒、不重试自动领取。
4. **人工 captchaParam 逃生口（zcvic）**：允许把人工产出的参数存入账号配置，
   在有效期内由脚本提交。我们的 token 有效期短、且网页领取已是一次点击，
   收益不大，不采用。
5. **旧 grant 端点恒假成功要避开（justin0406）**：desktop/mobile grant 返回 200
   但 `granted:false`，不要再重试。我们已走新模型，无此问题。

## 风险与坑

- **风控**：多家仓库都提到撞验证码失败会增加账号失败记录；mickeu 的策略是
  「先试一个号，失败全天转人工」。频繁的 prepare/claim 失败请求本身可能招致限流。
- **无感放行不是保证**：阿里云按环境风险打分，WKWebView 成功率并非 100%
  （mickeu 实测 16/18，且失败账号需要重试或人工）。自动路线必须保留人工兜底，
  且以账单到账为准，不只看 claim 接口返回。
- **token 轮换互废**：L0NE-6 等旧仓库的 refresh 经验仍适用——桌面端与网页端
  共用同一 refresh_token 时会互相作废；我们只用本地 state 文件一套凭证。
- **账单窗口**：v1 bills 混消耗记录且易被挤出窗口；一律用 v2 income 并按
  `created_at` 判今日（xxhhlk 的游标逐页读法在量大时更稳）。

## 未解决问题

- mickeu 的 16/18 是其账号池在该宿主 App 内的数据；单账号、家庭 IP 下的
  无感成功率未知，需要本机实测（明天 claimable 时用 WKWebView 复刻跑一次）。
- justin0406 说的「prepare 后几秒自动到账」与我们 12-12 的实测（prepare 后靠
  手动滑块才到账）不一致，可能与该账号当时的客户端在线状态有关，未能独立证实。
- iOS 宿主的 WBClaimRunner 是 ObjC/UIKit 实现；macOS 上等价实现需要 AppKit
  WKWebView 小程序或 Swift 脚本，尚未验证。

### 本机 WKWebView 复刻的首次实测（2026-12-12 13:32–13:33，已写入代码）

- 已用 Swift + 系统 WKWebView 复刻 mickeu 的链路（`wkclaim.swift`，编译为
  `wkclaim` 二进制；非持久化数据存储、注入 `raccoon_token` cookie、页面内跑
  prepare → initAliyunCaptcha（SceneId `1pkmy0x3`）→ claim）。
- 两次运行结果不一致：第一次 35 秒验证码回调未触发（`captcha-timeout`）；
  第二次回调触发、提交后服务端返回 `1000201 captcha_invalid`。
- 但两次测试时当天积分**已被手动领过**，prepare 仍签发 token、服务端对
  已领状态下的验证码判定可能不具代表性。真正可领日的结论要等次日首跑：
  `daily` 已接入「每天先试一次 WKWebView（`RACCOON_WKCLAIM=0` 可关）→
  账单复核 CLAIMED / 失败回落通知」，路径已用桩数据验证。
- 结论：全自动是否可行仍待次日实证，不预设成功；即便次日成功，也必须保留
  人工兜底与账单复核。

## 检索记录（2026-12-12）

- GitHub 仓库搜索：`xiaohuanxiong`、`raccoon checkin`（按 updated 排序）
- 逐仓浅克隆后在本地 grep `daily-claim` / `captcha_param` / `daily_point_claim` / `claim_token`
- 官网前端 bundle（`xiaohuanxiong.com/work` 的 Next.js chunks）确认
  `prepareDailyClaim` / `claimDailyPoints` 与 SceneId 来源、错误码表 1000201–1000207
