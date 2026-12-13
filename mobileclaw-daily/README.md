# MobileClaw（移动云）每日 Token 福利（macOS）

每天自动领取移动云 MobileClaw 桌面端的每日 Token 福利（活动 1003），
领取后回读状态与 Token 余额核对到账。

> [!NOTE]
> **2026-12-13 已暂停**：凭据是约 2 小时有效的短时 access token，无法自动获取，
> 每天人工重抄不如直接手动领取。launchd 任务已 bootout + disabled，代码与凭据文件保留。
> 恢复：`launchctl enable gui/$(id -u)/mobileclaw-daily-signin` 后重新
> `bash install-launchd.sh`（或直接手动 `bash run-signin.sh`）。

## 凭据（只需配一次）

本机 MobileClaw 的登录态不在明文文件里，脚本从凭据文件读（权限 0600）：

```bash
# 同目录 .mobileclaw_state.json
{"credential": "<Bearer Token 或 Cookie 整串>"}
```

取凭据方法：打开 MobileClaw 客户端并登录 → 按 `Cmd+Option+I` 打开开发者工具 →
Network 面板 → 刷新页面或点任意接口请求 → 复制请求头里的
`Authorization: Bearer ...`（或 `Cookie: ...` 整串）填入上面文件。
也可以直接把整串发给助手代为写入（文件不进 git、不打印）。

凭据过期时脚本返回 `NEED_RELOGIN`，重新复制一次即可。

## 排程与日志

- launchd：每天 **10:12** 主跑、**21:55** 兜底，登录时补跑（`bash install-launchd.sh`）
- 日志：`~/Library/Logs/MobileClawDailySignin/out.log`（单行 JSON）、`err.log`
- 卸载：`bash uninstall-launchd.sh`

## 手动命令

```bash
python3 mobileclaw_signin.py --doctor    # 只读体检：状态 + 余额（不领取）
python3 mobileclaw_signin.py --dry-run   # 同上
python3 mobileclaw_signin.py             # 正常领取（已领则只回查）
```

## 结果码

| result | 含义 |
|---|---|
| `CLAIMED` | 已领取并回读确认 |
| `ALREADY` | 今日已领取 |
| `CLAIM_PENDING` | 已提交未翻转，等下趟复查 |
| `NEED_REALNAME` | 未实名/实名审核中（C404003/C403001/C401003） |
| `NEED_RELOGIN` | 凭据失效，需重新复制 Authorization/Cookie |
| `UNKNOWN` / `ERROR` | 状态不认识或网络异常，看 err.log |

## 协议来源

公开实现 L0NE-6/MobileClaw-Daily 核实的接口事实：
基址 `zhenze-huhehaote.cmecloud.cn`，`status {activityCodes:["1003"]}` →
`claim {activityCode:"1003"}` → 状态/余额回读。本目录为独立标准库实现。
