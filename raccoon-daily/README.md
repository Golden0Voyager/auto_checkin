# raccoon-daily · 商汤小浣熊每日积分（半自动）

> 2026-12-09 起，小浣熊把每日 300 积分从「带登录态 GET `setting_info` 自动发放」
> 改成「**当天手动领取 + 阿里云滑块验证**」。旧脚本的触发方式从那天起不再发放，
> 本目录已按新模型改造：**自动检测 → 系统通知 → 人工拖一次滑块 → 脚本回查账单**。
> 不做验证码破解。

## 每天会发生什么

| 时间 | 动作 |
|---|---|
| 10:05 | 检测领取状态；`claimable` 时先用系统 WKWebView 跑一遍官方 SDK 领取链路（每天只试一次），失败再发系统通知 |
| 14:05 | 若已领，用账单核对并记为 `ALREADY`；若仍未领，静默（不重复打扰） |
| 22:05 | 仍未领则再提醒一次（当天第二次、也是最后一次） |

WKWebView 自动尝试是社区实现 mickeu/raccoon-gateway 的本机复刻
（`wkclaim.swift`，在真实 WebKit 里跑官方 AliyunCaptcha SDK，无感放行才回调）。
2026-12-12 本机首测时当天已被手动领过、结论受干扰（一次超时、一次
`captcha_invalid`），真正可领日的验证在次日首跑完成，详情见
`docs/2026-12-12-community-implementations.md`。
关闭自动尝试：环境变量 `RACCOON_WKCLAIM=0`（run-signin.sh 未设置时默认开启）。

收到通知（自动尝试失败）后：打开 <https://xiaohuanxiong.com/work/points> → 点「领取积分」→
把滑块拖到最右边。之后任意一次排程会确认到账。

## 结果码

| result | 含义 | 需要人做什么 |
|---|---|---|
| `ALREADY` | 今日 300 分已到账 | 无 |
| `NEED_CLAIM` | 今日可领但尚未领取 | 去网页领一次 |
| `CLAIM_PENDING` | 服务端说已领，账单未同步 | 无，下次排程复查 |
| `CLAIM_UNKNOWN` | 领取状态不认识 | 打开网页确认 |
| `NEED_RELOGIN` | 凭证剩余 < 7 天 | 本机跑一次 `login` |
| `CLAIMED` / `NO_GRANT` | 旧模型账号（未灰度）的触发结果 | 按旧逻辑处理 |
| `ERROR` | 网络/凭证异常 | 看 `err.log` |

## 常用命令

```bash
python3 raccoon_checkin_probe.py daily      # launchd 入口，单行 JSON
python3 raccoon_checkin_probe.py probe      # 只读体检：余额、账单、领取状态
python3 raccoon_checkin_probe.py selftest   # 离线单测，不联网
```

`checkin` / `experiment` / `idempotent` 是旧模型的对照实验命令；账号进入显式领取
灰度后会自动识别并停止触发，避免产生误导性结论。

## 协议依据（2026-12-12 核实）

- `POST /api/web/points/v2/daily-claim/prepare` → `claim_token`
- `POST /api/web/points/v2/daily-claim`，body `{claim_token, captcha_param}`
- `captcha_param` 来自阿里云验证码 2.0（FeiLin 滑块），缺失/伪造返回 `1000201 captcha_invalid`
- 领取后账单出现 `biz_type=daily_grant`，有效期 7 天

测试：`selftest` 覆盖 claimable/claimed/unknown/legacy 四态与通知节流；
端到端路径（NEED_CLAIM / CLAIM_PENDING / ALREADY）已用桩数据验证。
