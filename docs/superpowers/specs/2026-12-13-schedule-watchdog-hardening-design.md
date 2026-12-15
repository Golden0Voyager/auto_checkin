# 2026-12-13 调度兜底加固 + 重注册尝试（设计）

## 背景与意图

`Golden0Voyager/auto_checkin` 建仓于 2026-12-12 08:09Z，至今 31h 内 `schedule` 事件数 **为 0**；
同一个 GitHub 账号下的 `anyrouter-check-in`、`auto-github`、`auto-horizon` 当天 schedule 均正常落地，
说明不是账号级或全局故障，而是**本仓库的 cron 没有被 GitHub 调度器注册**（临时探针 workflow 也不触发）。

现状：本机 launchd 看门狗 `auto-checkin-watchdog` 已安装，09:45 / 13:30 / 21:45 三槽补 dispatch。
但 2026-12-13 13:45 那轮日志为 `dispatched:false, error:gh dispatch failed`（单次尝试、无重试、无告警），
且 21:45 之后到次日 09:45 之间没有兜底（RQ 最后一槽是 23:15）。

目标：**在 GitHub 恢复调度之前，签到不依赖运气**；同时用低成本手段再试一次让 schedule 注册上。

## 目标

1. 看门狗失败可重试、可告警，深夜也有兜底槽。
2. 做一次标准的「重注册」尝试（disable/enable + 触碰 workflow 文件），并明确验证方式。
3. 全部改动只碰兜底链路，不碰签到业务代码与 cron 时刻。

## 非目标

- 不开 GitHub 支持工单（用户本轮未选）。
- 不建 fine-grained PAT、不做跨仓云端 dispatch（方案 B，用户本轮未选）。
- 不改两个 workflow 的 cron 时刻与站点清单。
- 不重命名 workflow 文件（会断 workflow ID 历史，留作 24h 后的下一招）。

## 方案选择

| 方案 | 取舍 | 结论 |
|---|---|---|
| A. 加厚本机 watchdog | 零新凭据、10 分钟；仍依赖 Mac 开机与代理 | **本轮采用** |
| B. 云端反向 dispatch（借健康仓库 + PAT） | 不依赖本机；需新建并长期维护 PAT | 不采用 |
| C. 一次性重注册（disable/enable + 触碰文件） | 成本极低，成功不保证 | **本轮采用** |
| D. GitHub 支持工单 | 只能等，无 SLA | 不采用 |

## A. 看门狗改动（`scripts/watchdog-dispatch.sh`）

- `dispatch_with_retry()`：单次 dispatch 失败后最多 3 次，退避 20s / 60s；
  每次重试前重新查 `covered`，避免 schedule 恰好恢复时重复 dispatch。
- 结果汇总：本轮结束时若仍有 workflow 未覆盖 → Bark 告警（标题「签到兜底需人工」，
  内容含北京时间、哪个 workflow 未覆盖、最后一次 dispatch 返回码）。**只在未覆盖时推**，正常覆盖静默。
- 深夜强提醒：23:00 之后仍未覆盖时，Bark 标题加「末班」前缀，便于一眼区分。
- 保持 `exit 0`（launchd 不做失败重试，重试由脚本自己负责）。
- Bark URL 来源：优先 `WATCHDOG_BARK_URL` 环境变量；否则用 `python3` 从
  `dailycheckin/config.json` 读 `BARK_URL` 到变量 —— **只进变量，不 echo、不写日志**（凭据红线）。

## A. 槽位（`scripts/install-watchdog-launchd.sh`）

09:45 / 13:30 / 21:45 / **23:40**（新增末班，覆盖 RQ 23:15 槽之后）。
`RunAtLoad` 保留（登录补跑）；launchd 睡眠错过的 `StartCalendarInterval` 会在唤醒后补跑一次。

## C. 重注册步骤

按工作区规范走分支 + PR，不在 main 直接开发：

1. worktree `.worktrees/fix-schedule-reregister`，分支 `fix/schedule-reregister`。
2. 提交 A 的脚本改动 + 给两个 workflow 文件各加一行注释（强制 GitHub 重新解析该 workflow）。
3. PR 合并到 main（这次 push 本身也是一次默认分支写入）。
4. 合并后执行 `gh workflow disable/enable daily-checkin.yml` 与 `rq-checkin.yml`。
5. 验证：看下一个 cron 槽（16:24Z / 10:24Z / 12:15Z 等）是否出现 `event=schedule` 的 run；
   同时看门狗日志会自然变成 `covered:true` 而不再 dispatch。24h 仍为 0 → 升级到「换文件名」重注册。

## 约束

- 凭据：不读、不打印、不提交任何 Secret / config.json 内容。
- 运行期副作用：disable/enable 期间 schedule 本来就未注册，无额外损失。
- 兜底链路必须幂等：`covered` 判断基于「北京时间今天已有 success run」，重复触发不重复 dispatch。

## 留给实现者的判断

- Bark 告警的具体文案与 group 名（建议沿用 `dailycheckin` group）。
- 重试次数/退避是否够（可先按 3 次，观察日志再调）。
- 是否给 watchdog 加 `--dry-run` 便于本地验证（建议加，默认关闭）。
