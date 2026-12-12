# TRAE CN 每日签到

自动领取 TRAE 国内版每日签到积分（免费 100 / 会员 200，有效期 31 天）。
**不需要安装 Trae 客户端**：走官网网页授权换 `Cloud-IDE-JWT`，之后纯接口签到。

## 为什么不用装客户端

官网 `www.trae.cn/authorization` 支持设备授权：页面登录 → 回调带 `AuthCode` →
`ExchangeToken` 换双令牌。设备身份（P-256 密钥对 + 15 位数字设备号）由本项目现场生成，
服务端信任客户端上报的合法设备号，不要求该设备真的装过客户端。

社区常把 `code=9074` 说成「必须真实设备号」，实测真正卡的是**格式**：
12~20 位十进制数字，且要与登录时登记的设备公钥配对；UUID / 32 位 hex 会被直接拒绝。
`9074` 的真实含义是设备级 + 同 IP 短窗口限流（文案伪装成「当前参与用户太多」）。

## 文件

| 文件 | 作用 |
|---|---|
| `trae_login.py` | 一次性网页授权：`start` 生成链接，`finish '<回调URL>'` 换双令牌 |
| `trae_signin.py` | 每日签到主程序：`--doctor` / `--probe` / `--dry-run`，默认直接签到 |
| `run-signin.sh` | launchd 入口，运行时解析 Python，避开软链导致的 78 秒退 |
| `install-launchd.sh` / `uninstall-launchd.sh` | 注册 / 卸载定时任务 |
| `tests/test_offline.py` | 43 个离线单测，不联网、不读真实凭据 |
| `credentials.json` | 凭据（权限 600，已忽略）：令牌、设备号、设备私钥 |
| `.trae_state.json` | 本地状态：上次成功日期、连续失败次数 |

**零第三方依赖**：日常签到只需标准库；令牌续期的 ECDSA 签名优先用 `cryptography`，
没有时自动回落到系统 `openssl` + 纯标准库 DER 处理（含低 s 归一化）。
这样 launchd 不依赖 Homebrew / venv 里会随升级失效的解释器符号链接。

## 使用

### 首次授权（只需一次）

```bash
python3 trae_login.py start
# 浏览器打开输出的链接 → 抖音扫码 / 手机号登录
# 跳到打不开的 127.0.0.1:17388 页面是预期行为
python3 trae_login.py finish '<地址栏整段链接>'
```

会话 15 分钟有效；超时就重新 `start`。工作区的 `trae-login.command` 双击即可重新生成并打开。

> 失败的 `127.0.0.1` 导航不会写进 Chrome 历史，但会留在
> `~/Library/Application Support/Google/Chrome/Profile 1/Sessions/` 的会话快照里，
> 需要时可从那里找回回调链接。

### 日常

```bash
python3 trae_signin.py --doctor     # 本地凭据自检，不联网
python3 trae_signin.py --probe      # 只读查今日状态与余额
python3 trae_signin.py              # 执行签到，输出一行 JSON
bash install-launchd.sh             # 注册 07:30 / 21:30 + 登录补跑
```

`install-launchd.sh` 必须在**用户自己的终端 / GUI 登录会话**里执行；
从 Agent 沙箱跑 `launchctl bootstrap` 会返回 error 5 / I/O error（与 plist 内容无关）。

## 签到逻辑

```
status → checked_in / did_checked_in 都为 false ?
  否 → ALREADY（账号已签 / 本设备已签，都算正常）
  是 → claim
        code=0    → 用同一 deviceId 回查 status
                     翻转 → CLAIMED（并复核余额）
                     未翻转 → UNCONFIRMED，非零退出，下趟重试
        code=9095 → ALREADY
        code=9074 → 换设备号 + 递增等待（20s/35s），最多 3 次
        其它      → ERROR
```

**回查是关键**：接口 `code=0` 不代表积分真到账，必须用同一设备号确认状态翻转。
另外 `credits` 字段是「今日可领额度」，不是余额；余额走
`/trae/api/v2/pay/user_current_entitlement_list` 的 `usage_summary` 或积分包求和。

## 接口与凭据

| 项 | 值 |
|---|---|
| 签到域名 | `https://api.trae.cn`（**不是**回调里那个 `api.trae.com.cn`，后者只用于换令牌） |
| 状态 | `POST /trae/api/v2/ug/checkin_credits/status` |
| 领取 | `POST /trae/api/v2/ug/checkin_credits/claim` |
| 余额 | `POST /trae/api/v2/pay/user_current_entitlement_list` |
| 续期 | `POST /trae/api/v3/oauth/ExchangeToken`，ECDSA P-256 设备私钥签名 |
| 请求头 | `Authorization: Cloud-IDE-JWT <token>`、真实客户端 UA、`X-User-Region: CN`、`x-device-id` |
| 令牌寿命 | accessToken 约 14 天；refreshToken 不轮换，约半年 |

令牌临期（< 1 小时）或状态接口 401 时自动续期；refreshToken 彻底失效时
返回 `NEED_AUTH`，需要重新跑一次网页授权，**巡检不得代跑**。

## 日志判读

`~/Library/Logs/TraeDailySignin/out.log` 每行一条 JSON：

- 正常：`CLAIMED` / `ALREADY`，`needs_attention=false`
- `UNCONFIRMED`：提交成功但没确认到账，下趟自动重试，不用手工补
- `RATE_LIMITED`：连续 9074，已冷却，等下趟
- `NEED_AUTH`：refreshToken 失效，需重新授权
- `ERROR`：贴 `code` 与 `msg`

`checked_in` 与 `did_checked_in` 是**两道独立闸门**，两者任一为 true 都代表今天不能再领。

## 已知边界

- 凭据是设备绑定的，换设备号后老令牌仍可用但 `did_checked_in` 会重新计算；
  刻意不要多账号共用一个设备号。
- 服务端风控参数（客户端版本号 1.107.1 / 3.3.100、plugin 2.3.83560）会随官网更新失效，
  届时需要从社区项目同步常量；`--doctor` 会先看凭据，`status` 异常会在日志里报具体 code。
- 本项目只签到，不反代模型、不读取对话内容。

## 参考

协议事实来自社区公开项目，代码为独立实现，未复制源码：

- `ggzhzc/workbuddy-trae-checkin`（OAuth 参数、设备身份生成、回查确认）
- `Maquer/trae-signin`（9074 与设备号格式、积分拆分）
- `qilimixingkong/trae-checkin` `docs/TECH_DESIGN.md`（双闸门、ExchangeToken 签名）
- `ella-ai-labs/trae-daily-checkin`（本地客户端解密路线，本项目未采用）
