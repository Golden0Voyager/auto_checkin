# auto_checkin — 每日签到统一仓库（私有）

本仓库是本机全部自动签到项目的唯一真源，2026-12-12 由原三个独立仓库
（dailycheckin / workbuddy-auto-signin / rq-checkin 的 fork）与各本地子项目合并。

## 目录

| 目录 | 内容 |
|---|---|
| `dailycheckin/` | 云端多平台签到（GitHub Actions），原 fork 含 ModelBest 等插件 |
| `workbuddy-auto-signin/` | WorkBuddy 国内版 + AI 国际版签到 |
| `rq-checkin/` | RQrun 签到 |
| `trae-daily-signin/` `minimax-daily-signin/` `raccoon-daily/` `doubao-daily-signin/` `ima-daily-signin/` | 各平台本机签到 |
| `autoclaw-daily/` `mobileclaw-daily/` `codearts-daily/` `qoder-daily/` | 新接入/暂停项目（Qoder 已暂停） |
| `artist-daily/` | 当代艺术日报输出 |

## 铁律

- **凭据永不入库**：`.gitignore` 已排除全部 credentials/config/token/state 文件
  与日志、`.venv`、`.backups`。提交前自查：
  `git diff --cached --name-only | grep -iE 'credentials|config\.json$|token|_state\.json|\.log$'`
  只应出现脚本名误报（如 `qoder-token.js`）。
- 本仓库被容器仓库 `/Users/hainingyu/Code` 的 `.gitignore`（`/*/`）忽略，
  在此目录内直接操作 git 即可，不影响容器仓库。

## 云端运行（GitHub Actions）

云端定时运行直接由本仓库根目录的 workflows 执行（代码在 `dailycheckin/` 子目录，
workflow 里以 `working-directory: dailycheckin` 运行）：

- `.github/workflows/daily-checkin.yml` — 每天三趟多平台签到
- `.github/workflows/rq-checkin.yml` — RQrun 每天四趟

Secret（`DAILYCHECKIN_CONFIG` / `RQ_COOKIE`）存放在本仓库
（Settings → Secrets → Actions），值与本地 `dailycheckin/config.json` /
`rq-checkin/config.json` 的凭据保持一致。原独立仓库
`Golden0Voyager/dailycheckin` 的同名 workflows 已停用，仅作历史归档。
改完代码推本仓库即更新云端，无需任何镜像步骤。

## 从上游同步代码

三个子项目的上游关系（2026-12-12 核查）：

- `dailycheckin/` 上游为 Sitoi/dailycheckin（GitHub 上已不是 fork 关系，
  2026-07 后基本无更新；本地有 8 个自研插件，上游拉取以子树合并方式进行，
  共享文件冲突时人工处理）。
- `workbuddy-auto-signin/` 上游为 88lin/workbuddy-auto-signin（真 fork，活跃维护）；
  本地 `signin.py` 有大量定制（成长中心/AI 版移植等），子树拉取大概率在
  `signin.py` 冲突，需手工合。
- `rq-checkin/` 上游为 qianyyu/rq-checkin（原为其 fork，2026-11-18 删除 fork 后
  代码合并进 dailycheckin 仓库运行；本地代码与上游逐字节一致）。同步：
  `git subtree pull --prefix=rq-checkin https://github.com/qianyyu/rq-checkin.git main`
  注意本地有两份拷贝（`rq-checkin/rq_checkin.py` 与云端实际执行的
  `dailycheckin/rq_checkin.py`），改一处要同步另一处。

子树拉取命令示例：

```bash
git subtree pull --prefix=dailycheckin https://github.com/Sitoi/dailycheckin.git main
git subtree pull --prefix=workbuddy-auto-signin https://github.com/88lin/workbuddy-auto-signin.git main
```
