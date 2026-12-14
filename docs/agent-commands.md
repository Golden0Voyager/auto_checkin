# Agent 口令表：部署与签到命令

给自动化 agent 的操作手册：照抄命令即可完成部署（装定时任务）、手动签到、看结果、卸载。
所有命令默认在 `~/Code/auto_checkin` 下执行；**不要打印任何凭据文件内容**。

## 通用约定

- 本机任务统一模式：`bash install-launchd.sh` 安装 → `bash run-signin.sh` 手动跑一次 → 看日志确认 → 卸载用 `bash uninstall-launchd.sh`。
- 签到输出是单行 JSON：`result`（CLAIMED/ALREADY/NEED_*/ERROR 等）+ `needs_attention`。`needs_attention=false` 即正常。
- 日志统一在 `~/Library/Logs/<任务名>/out.log`（错误在 `err.log`）。
- 排程速览：trae 07:30/21:30、workbuddy-ai 10:08/21:30、minimax 10:05、raccoon 10:05/14:05/22:05、doubao 10:10/21:20、autoclaw 10:07/21:45、mobileclaw 10:12/21:55、codearts 10:17/21:35、workbuddy 国内版每日 7 趟。

## 本机任务口令

每个子项目三行命令（安装 / 签到一次 / 看日志），卸载统一把 `install` 换 `uninstall`：

| 子项目 | 安装 | 手动签到 | 日志 |
|---|---|---|---|
| trae-daily-signin | `bash install-launchd.sh` | `bash run-signin.sh` | `~/Library/Logs/TraeDailySignin/out.log` |
| minimax-daily-signin | `bash install-launchd.sh` | `bash run-signin.sh` | `~/Library/Logs/MiniMaxDailySignin/out.log` |
| doubao-daily-signin | `bash install-launchd.sh` | `bash run-signin.sh` | `~/Library/Logs/DoubaoDailySignin/out.log` |
| autoclaw-daily | `bash install-launchd.sh` | `bash run-signin.sh` | `~/Library/Logs/AutoClawDailySignin/out.log` |
| mobileclaw-daily | `bash install-launchd.sh` | `bash run-signin.sh` | `~/Library/Logs/MobileClawDailySignin/out.log` |
| codearts-daily | `bash install-launchd.sh` | `bash run-signin.sh` | `~/Library/Logs/CodeArtsDailySignin/out.log` |
| workbuddy-auto-signin（国内版） | `bash install-launchd.sh` | `bash run-signin.sh` | `~/Library/Logs/WorkBuddyAutoSignin/out.log` |
| workbuddy-auto-signin（AI 版） | `bash install-ai-launchd.sh` | `bash run-signin-ai.sh` | `~/Library/Logs/WorkBuddyAISignin/out.log` |

命令均在各自子目录执行，例如：

```bash
cd ~/Code/auto_checkin/autoclaw-daily
bash install-launchd.sh && bash run-signin.sh
tail -n 3 ~/Library/Logs/AutoClawDailySignin/out.log
```

特殊子项目：

| 子项目 | 说明 | 命令 |
|---|---|---|
| raccoon-daily | 半自动（验证码需人工）；已装 launchd，无安装脚本 | 签到：`bash run-signin.sh`；看状态：`python3 raccoon_checkin_probe.py probe`；日志 `~/Library/Logs/RaccoonDailySignin/out.log` |
| ima-daily-signin | **日常已上云，本机只作恢复备用；不要安装 launchd（双通道会互废轮换令牌）** | 恢复凭证：`python3 ima_auth.py`；手动查：`python3 ima_signin.py --dry-run` |
| qoder-daily | **已暂停（活动下线），不要安装** | 恢复时：`bash install-qoder-launchd.sh`；日志 `~/Library/Logs/QoderDailyCredits/out.log` |
| codearts-daily | 需先完成 OAuth 登录（见其 `LOCAL.md`） | 登录：`.venv/bin/python codearts_login.py`；签到：`bash run-signin.sh` |
| mobileclaw-daily | 需先在 `.mobileclaw_state.json` 放凭据（见其 README） | 签到：`bash run-signin.sh`；只读体检：`python3 mobileclaw_signin.py --doctor` |

## 云端任务口令（GitHub Actions）

```bash
cd ~/Code/auto_checkin
git push   # 改完代码推总仓库即更新云端，无需任何镜像步骤

# 手动触发一次并看结果
gh workflow run daily-checkin-v2.yml -R Golden0Voyager/auto_checkin --ref main
gh workflow run rq-checkin-v2.yml -R Golden0Voyager/auto_checkin --ref main
gh run list -R Golden0Voyager/auto_checkin -L 5

# 本地调试跑一遍多平台签到（需 dailycheckin/config.json 已就位，不要打印其内容）
cd ~/Code/auto_checkin/dailycheckin && .venv/bin/python -m dailycheckin.main
```

## 状态速查（只读）

```bash
# 某个本机任务今天跑没跑、退出码
launchctl print gui/$(id -u)/<label> | grep -E "state =|runs =|last exit code"
stat -f "%Sm" -t "%Y-%m-%d %H:%M" ~/Library/Logs/<任务名>/out.log
tail -n 4 ~/Library/Logs/<任务名>/out.log
wc -c ~/Library/Logs/<任务名>/err.log   # 0 字节 = 无报错
```

label 对照：`trae-daily-signin`、`minimax-daily-signin`、`doubao-daily-signin`、
`autoclaw-daily-signin`、`mobileclaw-daily-signin`、`codearts-daily-signin`、
`workbuddy-auto-signin`、`workbuddy-ai-signin`、`raccoon-daily-signin`。

## 注意事项（agent 必读）

- 凭据文件（`config.json`、`credentials.json`、`*.env`、`*_state.json` 等）**只许程序读取，禁止 cat/打印**；更新凭据走剪贴板直写（`pbpaste > 文件`），不要把值粘进聊天或命令回显。
- `raccoon-daily` 的滑块验证码无法自动完成：脚本会发系统通知，通知用户去网页拖一次即可，不要尝试破解或反复触发。
- `ima-daily-signin` 不要装本机定时任务（云端是唯一日常入口，双通道会互废 refresh_token）。
- `qoder-daily` 已暂停：不要安装、不要手动跑领取脚本测试。
- 签到结果以**回读到账**为准：只看单行 JSON 的 `result` 和日志尾部，不要只看退出码。
