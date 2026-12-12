# AutoClaw（智谱）每日签到（macOS）

每天自动领取智谱 AutoClaw 的每日签到积分（300 积分/天，官方 2.6.0+ 签到卡）。

**不需要导出 token**：直接读取桌面客户端自己的加密凭证
（`accounts/<key>/account-credentials.enc`，钥匙在钥匙串 `AutoClaw Safe Storage`）。
首次运行会弹钥匙串授权，点「始终允许」即可。

## 排程与日志

- launchd：每天 **10:07** 主跑、**21:45** 兜底，登录时补跑一次（`bash install-launchd.sh`）
- 日志：`~/Library/Logs/AutoClawDailySignin/out.log`（单行 JSON）、`err.log`
- 卸载：`bash uninstall-launchd.sh`

## 手动命令

```bash
python3 autoclaw_signin.py --doctor    # 自检：凭证位置、解密、有效期
python3 autoclaw_signin.py --dry-run   # 只查签到卡，不领取
python3 autoclaw_signin.py             # 正常签到（已签则只回查，幂等）
```

## 工作方式

1. 解密客户端 `.enc` 拿到 accessToken/refreshToken（refresh 是一次性的）
2. accessToken 快过期（剩 <120s）才刷新；刷新成功**先原子回写 `.enc`** 再使用，
   与桌面客户端共用同一份凭证，不会把它顶下线
3. `GET /asset-operation/api/v1/checkin/card` 判状态：已领 → `ALREADY`；
   处理中 → `CLAIM_PENDING`；可领 → `POST /checkin/claim`（UUID 幂等键）
4. 领取后重读签到卡确认翻转才记 `CLAIMED`；业务码 650304/650302 按已签/处理中处理

## 结果码

| result | 含义 |
|---|---|
| `CLAIMED` | 已领取并回查到账 |
| `ALREADY` | 今日已签到 |
| `CLAIM_PENDING` | 处理中，等下趟复查 |
| `NO_CARD` / `NO_GRANT` | 无签到卡或本区无每日签到 |
| `NEED_RELOGIN` | refresh 失效，需重新登录 AutoClaw 桌面端 |
| `ERROR` | 网络等异常，看 err.log |

## 协议来源

zcvic/token-farm（`server/platforms/autoclaw`）公开实现的协议结论：
cn 区账号面 `autoglm-acceleration-api.zhipuai.cn`，签名头
`X-Auth-Sign = md5(appid&ts&secret)`，签到卡 `/asset-operation/api/v1/checkin/*`。
本目录为独立标准库实现，未复制其代码。
