# Qoder 每日 Credits（已暂停）

> **2026-12-12 状态：暂停中。** Qoder CN 与国际版的每日 Credits 活动均已下线，
> 本机 `qoder-daily-credits` launchd 任务已 bootout + disable。
> 代码从 `workbuddy-auto-signin` 仓库移出单独存放于本目录，活动恢复时直接装回。

## 文件

| 文件 | 作用 |
|---|---|
| `qoder_signin.py` | Qoder CN 每日 100 Credits 领取（上游 88lin/workbuddy-auto-signin） |
| `qoder-intl-claim.py` | Qoder 国际版领取（机器指纹头绕 409，本机实测） |
| `qoder-token.js` | 用桌面端 Electron 运行时读登录态 |
| `qoder-claim-macos.sh` | CN+Intl 双版封装入口（launchd 实际调用） |
| `qoder-capture-intl-headers.sh` | 抓国际版请求头（调试用） |
| `install-qoder-launchd.sh` / `uninstall-qoder-launchd.sh` | 定时任务安装/卸载（10:10/11:10/23:10 + 登录补跑） |
| `install-qoder-macos.sh` / `uninstall-qoder-macos.sh` | 另一套 macOS 安装路径 |
| `install-qoder-windows.ps1` | Windows 计划任务安装 |
| `tests/` | Qoder 相关单元测试（5 个文件） |

## 恢复运行（活动重新发布时）

```bash
bash ~/Code/auto_checkin/qoder-daily/install-qoder-launchd.sh
```

或沿用已保留的 plist：

```bash
launchctl enable gui/$(id -u)/qoder-daily-credits
launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/qoder-daily-credits.plist
```

日志：`~/Library/Logs/QoderDailyCredits/out.log`（每趟 `[Qoder CN]` / `[Qoder Intl]` 两行）。
