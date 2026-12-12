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

## 云端镜像（保持 Actions 运行）

dailycheckin 与 rq-checkin 的云端定时运行在它们各自的 GitHub 仓库。
本仓库为唯一真源，改动后把对应子目录子树推送到镜像仓库：

```bash
bash scripts/push-mirrors.sh   # dailycheckin 子树 → Golden0Voyager/dailycheckin
```

首次镜像推送会重写镜像仓库的 main 历史（force-with-lease），之后为子树增量。
RQ 的云端执行已合并进 dailycheckin 仓库的 workflow，不再有独立镜像仓库。
workbuddy-auto-signin 无云端运行需求，仅作代码归档。

## 从上游同步代码

三个子项目的上游关系（2026-12-12 核查）：

- `dailycheckin/` 上游为 Sitoi/dailycheckin（GitHub 上已不是 fork 关系，
  2026-07 后基本无更新；本地有 8 个自研插件，上游拉取以子树合并方式进行，
  共享文件冲突时人工处理）。
- `workbuddy-auto-signin/` 上游为 88lin/workbuddy-auto-signin（真 fork，活跃维护）；
  本地 `signin.py` 有大量定制（成长中心/AI 版移植等），子树拉取大概率在
  `signin.py` 冲突，需手工合。
- `rq-checkin/` 无上游（原独立仓库已删除，代码以本仓库为准；云端执行
  实际用 `dailycheckin/rq_checkin.py`，两份拷贝需注意同步）。

子树拉取命令示例：

```bash
git subtree pull --prefix=dailycheckin https://github.com/Sitoi/dailycheckin.git main
git subtree pull --prefix=workbuddy-auto-signin https://github.com/88lin/workbuddy-auto-signin.git main
```
