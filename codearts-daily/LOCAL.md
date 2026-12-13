# 本机包装说明（codearts-daily）

上游代码来自 **L0NE-6/CodeArts-Daily**（MIT，见 `LICENSE` / `NOTICE.md`），
协议与登录实现保持原样；本目录只加本机运行包装：

| 文件 | 作用 |
|---|---|
| `codearts_login.py` | 上游登录工具：PKCE + DPoP 浏览器授权，输出凭据 JSON |
| `codearts_daily.py` | 上游领取脚本：读活动 → claim → confirm → delivery 回读，自动续期 |
| `run-signin.sh` | launchd 入口：从 `.codearts_env` 读凭据行（0600），用 `.venv` python 执行 |
| `install-launchd.sh` / `uninstall-launchd.sh` | 定时任务安装/卸载（10:17 / 21:35 + 登录补跑） |
| `.venv/` | `uv` 建的虚拟环境（requests + cryptography），不进 git |

## 首次登录（只需一次，交互操作）

```bash
cd ~/Code/auto_checkin/codearts-daily
.venv/bin/python codearts_login.py
```

浏览器会打开华为云登录页，登录后自动回调。脚本最后打印一段单行 JSON 凭据，
把它复制到剪贴板，在终端写入凭据文件（不要粘贴到聊天窗口）：

```bash
pbpaste > ~/Code/auto_checkin/codearts-daily/.codearts_env && chmod 600 ~/Code/auto_checkin/codearts-daily/.codearts_env
```

之后脚本会在到期前自动续期（新凭据落盘到 `codearts_credentials.json`，
与 env 里那份合并使用），无需重复登录。续期链路终态失效时日志会报
「终态：凭据已失效」，届时重跑上面的登录流程。

## 定时任务

```bash
bash install-launchd.sh     # 每天 10:17 / 21:35 + 登录补跑
bash uninstall-launchd.sh
```

日志：`~/Library/Logs/CodeArtsDailySignin/out.log`（上游脚本的人类可读报告）、
`err.log`。手动试跑：`bash run-signin.sh`；只读预览：给 `codearts_daily.py`
传 `--preview`。上游完整文档见同目录 `README.md`。

## 为什么不用旧的 AK/SK 脚本

`dailycheckin/codearts_checkin.py` 走「浏览器登录换临时 STS AK/SK」，
凭据短周期过期（上次 11 月授权，22.9 天后已过期需重登）。上游 OAuth 凭据带
refresh_token + DPoP 私钥，可自动续期，适合长期无人值守。

## 2026-12-12 首测记录

- 登录凭据已写入 `.codearts_env`（含 refresh_token + DPoP，accessToken 当日到期、脚本自动续期并回写 `codearts_credentials.json`）。
- 当日状态：每日签到（50 积分）已领取（status=CLAIMED）；但 delivery 不返回
  `userBenefitId`，上游的 confirm 路径报 `campaignId 参数无效`，且本地限流
  10 分钟内拒重跑。次日未领取状态的首趟（10:17）为真实领取验证；
  若仍报 campaignId 无效，再按届时 delivery 原始字段排查 payload。

## 2026-12-13 修复：confirm 载荷

- 现象：刷新令牌终态失效（STS5.1806）→ 已重新登录；新凭据下领取卡显示 CLAIMED，
  但确认请求返回 `campaignId : 参数无效`。
- 根因：旧实现 confirm 发 `{userBenefitId}`；当前服务端只认 `{campaignId}`
  （参考实现 dsh-checkin-all 同口径，且 confirm 失败被视为非致命）。
- 修复：`confirm_one` 改发 `{"campaignId": id}`；`confirm_campaign` 改为尽力而为，
  失败记录到台账 `confirmError`，不中断本轮，最终以 delivery 回读为准。
- 验证：实测确认成功（活动 34 → CONFIRMED，额度入账），21 个单测通过，
  当日实跑输出「今日福利已确认到账」。
