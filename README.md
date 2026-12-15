# auto_checkin

个人自用的多平台每日签到自动化合集：每天自动领取各家 AI 平台的免费额度，回到账本核对才算数。

几乎每家 AI 工具都在按天送额度（积分、Credits、Token 福利），手动点一遍要花十几分钟，还容易断签。把这件事交给脚本之后，真正的难点不是「怎么点」，而是「平台不发通知、CI 全绿的情况下，怎么知道额度今天到底有没有到账」——本仓库每个子项目都按这个思路写的：领取后回读服务端状态/账单确认，不轻信接口回执。

运行方式有两套：本机 macOS **launchd** 定时任务，和 **GitHub Actions** 云端定时任务（不需要电脑开机）。

## 项目一览

| 子项目 | 平台 | 运行方式 | 排程（北京时间） | 状态 |
|---|---|---|---|---|
| [`dailycheckin/`](dailycheckin/) | 多平台聚合插件（阿里云盘、Bilibili、什么值得买、有道、魔搭、Meoo、ima、灵犀、扣子、面壁 ModelBest、东方财富妙想） | GitHub Actions | 00:24 / 09:24 / 14:24 / 18:24 | ✅ 运行中 |
| [`workbuddy-auto-signin/`](workbuddy-auto-signin/) | WorkBuddy 国内版 | 本机 launchd | 每日 7 趟 | ✅ 运行中 |
| 同上（AI 版） | WorkBuddy 国际版（workbuddy.ai） | 本机 launchd | 10:08 / 21:30 | ✅ 运行中 |
| [`rq-checkin/`](rq-checkin/) | RQrun | GitHub Actions（经 dailycheckin workflow） | 08:15 / 12:15 / 20:15 / 23:15 | ✅ 运行中 |
| [`trae-daily-signin/`](trae-daily-signin/) | TRAE CN | 本机 launchd | 07:30 / 21:30 | ✅ 运行中 |
| [`minimax-daily-signin/`](minimax-daily-signin/) | MiniMax Code | 本机 launchd | 10:05 | ✅ 运行中 |
| [`raccoon-daily/`](raccoon-daily/) | 商汤小浣熊 | 本机 launchd | 10:05 / 14:05 / 22:05 | ⚠️ 半自动（滑块验证码需人工，脚本负责检测、提醒与到账复核） |
| [`doubao-daily-signin/`](doubao-daily-signin/) | 豆包电脑版 | 本机 launchd | 10:10 / 21:20 | ✅ 运行中 |
| [`autoclaw-daily/`](autoclaw-daily/) | 智谱 AutoClaw | 本机 launchd | 10:07 / 21:45 | ✅ 运行中 |
| [`mobileclaw-daily/`](mobileclaw-daily/) | 移动云 MobileClaw | 本机 launchd | 10:12 / 21:55 | ✅ 运行中 |
| [`codearts-daily/`](codearts-daily/) | 华为云 CodeArts | 本机 launchd | 10:17 / 21:35 | ✅ 运行中 |
| [`ima-daily-signin/`](ima-daily-signin/) | 腾讯 ima | 本机备用工具（日常已上云） | — | 🔧 凭证恢复用 |
| [`qoder-daily/`](qoder-daily/) | Qoder CN / 国际版 | 本机 launchd（已停用） | — | ⏸️ 活动下线，代码保留 |
| [`artist-daily/`](artist-daily/) | 当代艺术日报（非签到） | — | 每日生成 | 📝 输出归档（本地产物，不入库） |

> `artist-daily/` 只跟踪 `ledger/` 下的四个台账（生成器唯一的选题状态，用于避免重复推荐）。
> `outputs/` 里的日报和图片都是本地产物，已整体加入 `.gitignore`；换机器 clone 不会带过来，
> 需要时从原机器拷贝，或从 git 历史里取。

## 两套运行体系

### 本机（macOS launchd）

每个子项目都是自包含的单文件夹：主脚本 + `run-signin.sh` 入口 + 安装/卸载脚本。
安装即注册系统定时任务（含登录补跑），日志统一落在 `~/Library/Logs/<任务名>/`，
输出单行 JSON 结果（`CLAIMED` / `ALREADY` / `NEED_*` / `ERROR` + `needs_attention`）。

```bash
cd ~/Code/auto_checkin/<子项目>
bash install-launchd.sh   # 注册定时任务
bash run-signin.sh        # 立即跑一次看输出
bash uninstall-launchd.sh # 卸载
```

### 云端（GitHub Actions）

根目录两个 workflow 直接运行 `dailycheckin/` 子目录的代码（`working-directory: dailycheckin`）：

- `.github/workflows/daily-checkin-v2.yml` — 多平台签到，每天四趟（00:24/09:24/14:24/18:24 BJT）
- `.github/workflows/rq-checkin-v2.yml` — RQrun 签到，每天四趟（08:15/12:15/20:15/23:15 BJT）

> 两个 workflow 于 2026-12-14 由 `*-checkin.yml` 改名为 `*-v2.yml`：本仓 GitHub `schedule`
> 一直未注册（探针、触碰、disable/enable 均无效），换文件名即换 workflow ID 重新注册。
> 显示名未变，run 列表与巡检判读不受影响；**不要再随意重命名**。

凭据放在仓库 Secret（`DAILYCHECKIN_CONFIG` / `RQ_COOKIE`），运行时落地为配置文件，
跑完即删除。推本仓库即更新云端，没有镜像步骤。

调度状态监测（`scripts/`，只读，不 dispatch）：

```bash
bash scripts/install-cloud-status-launchd.sh  # 监测：10:05/13:35/15:15/21:05/23:55，只记录+告警
bash scripts/check-cloud-status.sh            # 立即查一次（写 ~/Library/Logs/AutoCheckinWatchdog/cloud-status.log）
```

`~/Library/Logs/AutoCheckinWatchdog/cloud-status.log` 每行是 `{"time":…,"daily":N,"rq":N,"schedule":N}`：
前两个是当天「成功或在途」的运行数，`schedule` 是本仓 GitHub 定时触发次数（0 → ≥1 时推一次 Bark）。

> 本机看门狗（`scripts/install-watchdog-launchd.sh`）已于 **2026-12-15 卸载**：GitHub `schedule`
> 恢复后它只剩空转。脚本保留，随时可重装；卸载期间云端没跑**不会自动补**，只会有上面那套告警。

## 快速开始

环境要求：macOS（本机任务）、Python 3.11+，包管理用 [`uv`](https://github.com/astral-sh/uv)。

1. 克隆后进入你感兴趣的子项目目录；
2. 按该子项目 `README.md` 完成登录/凭据准备（多数复用本机客户端登录态，只需登录一次）；
3. 手动跑一次确认输出正常，再安装定时任务。

每个子项目的登录方式、接口协议、排障方法都写在各自的 `README.md` 里。

## 凭据与安全

- **凭据永不入库**：根 `.gitignore` 排除全部 `credentials.json`、`config.json`、
  token/state 文件、日志、虚拟环境与备份目录；提交前请自查：
  `git diff --cached --name-only | grep -iE 'credentials|config\.json$|token|_state\.json|\.log$'`
  （只应出现脚本名误报，如 `qoder-token.js`）。
- Cookie / Token 等同于账号，不要提交、不要外发、不要贴到 issue。
- 多数平台的登录态有有效期（数天到数月不等），失效时各子项目 README 里有重新获取的步骤；
  脚本只在过期时报错提醒，不会尝试绕过登录或验证码。

## 文档导航

- `docs/` — 跨项目运维文档：两份只读巡检提示词修订版（本机任务巡检、云端 Actions 巡检）、`agent-commands.md`（给自动化 agent 的部署/签到口令表）
- 各子项目 `README.md` — 该平台的协议、配置、排障全记录（优先看这里）

## 从上游同步代码

三个子项目保留与上游的同步关系，用子树合并（subtree）拉取：

```bash
git subtree pull --prefix=dailycheckin https://github.com/Sitoi/dailycheckin.git main
git subtree pull --prefix=workbuddy-auto-signin https://github.com/88lin/workbuddy-auto-signin.git main
git subtree pull --prefix=rq-checkin https://github.com/qianyyu/rq-checkin.git main
```

本地有大量定制（自研插件、国际版移植等），拉取时共享文件可能冲突，需人工合并。

## 上游与致谢

本仓库的代码基于以下开源项目与公开实现（协议细节见各子项目 README）：

- [Sitoi/dailycheckin](https://github.com/Sitoi/dailycheckin) — 多平台签到插件基座
- [88lin/workbuddy-auto-signin](https://github.com/88lin/workbuddy-auto-signin) — WorkBuddy / Qoder 签到
- [qianyyu/rq-checkin](https://github.com/qianyyu/rq-checkin) — RQrun 签到
- [L0NE-6](https://github.com/L0NE-6) 的系列单文件脚本（CodeArts OAuth 续期、MobileClaw 福利等）
- [zcvic/token-farm](https://github.com/zcvic/token-farm) — AutoClaw 签到卡协议结论
- [yuw868349-commits/doubao-checkin](https://github.com/yuw868349-commits/doubao-checkin) — 豆包点击上报前置动作的发现
- [xmyfun/doubao-checkin](https://github.com/xmyfun/doubao-checkin) — 豆包 CDP 客户端点击方案（历史路线）

## 免责声明

本仓库为个人学习与自动化实践，仅供自己账号使用。所有签到接口均来自对官方客户端行为的观察，
平台改版可能随时使其失效；使用自动化手段领取权益可能违反各平台服务条款，风险自负。
不要多账号批量运行，不要将本项目用于任何商业或转售用途。

## 许可证

根目录代码以 MIT 许可证发布（见 `LICENSE`）。子目录中来自上游的代码保留其原许可证
（各子目录内的 `LICENSE` 文件为准）。
