# GitHub schedule 未注册 —— 支持工单草稿（2026-12-14）

> 用途：向 GitHub Support 报「本仓 cron 从未触发」。正文为英文，可直接粘贴到
> <https://support.github.com/contact>。
>
> 提交前把文末 **[待填]** 两处补上 `schedule-probe.yml` 的实测结果。

## 事实摘要（本地核对，UTC）

| 项目 | 值 |
|---|---|
| 仓库 | `Golden0Voyager/auto_checkin`（public） |
| 建仓 | `2026-12-12T08:09:03Z` |
| 首次带 workflow 的 push | `2026-12-12T08:09:36Z` |
| 观测窗口 | 建仓至 `2026-12-14T15:40Z`（约 55 小时） |
| `event=schedule` 的 run 数 | **0**（全历史） |
| 其他 event | `workflow_dispatch` 13 条、`dynamic` 4 条 |
| 应触发的 cron 次数（两次 workflow × 4 槽 × 2 天 + 当日已过槽） | 20+ |
| 同期同账号其他仓 | `anyrouter-check-in` 2 条、`auto-horizon` 2 条，均正常 |

`actions/permissions` 为 `{"enabled":true,"allowed_actions":"all"}`；仓库未归档、未禁用、非 fork。

已尝试且无效：临时探针 workflow、注释触碰、`disable`→`enable`、换文件名（新 workflow ID）。

## 工单正文

```text
Title: Scheduled workflows in one repository never fire (0 schedule runs in 55h)

Repository: Golden0Voyager/auto_checkin (public, created 2026-12-12T08:09:03Z)
Default branch: main

Summary
Since the repository was created, every workflow_dispatch run works normally, but
NOT A SINGLE run triggered by `on.schedule` has occurred in ~55 hours, across two
different workflows and two different workflow IDs (after a rename).

Evidence
1. actions/runs?per_page=100 returns 0 runs with "event": "schedule".
   The only events present are "workflow_dispatch" (13) and "dynamic" (4).
2. Two workflows have 4 cron entries each, all in UTC, all valid 5-field cron:
   - Daily Check-in  (id 452926273, .github/workflows/daily-checkin-v2.yml)
     "24 16 * * *", "24 1 * * *", "24 6 * * *", "24 10 * * *"
   - RQ Check-in     (id 452926274, .github/workflows/rq-checkin-v2.yml)
     "15 0 * * *", "15 4 * * *", "15 12 * * *", "15 15 * * *"
   Between 2026-12-12 and 2026-12-14 more than 20 of these slots have passed with
   zero triggers.
3. Manual dispatch of the same workflows succeeds and the jobs pass, so the YAML,
   the jobs and the runner are fine. Only the cron trigger is missing.
4. Repository settings: actions/permissions = {"enabled": true,
   "allowed_actions": "all"}; the repository is public, not archived, not
   disabled, not a fork. Default branch is main and the workflow files are at the
   top level of .github/workflows/.
5. No relevant incident on githubstatus.com during the window.
6. Other repositories on the same account run scheduled workflows normally on the
   same days (e.g. anyrouter-check-in and auto-horizon both had schedule runs on
   2026-12-14), so this is repository-specific, not account-level.

What we already tried (all ineffective)
a) Adding a throwaway probe workflow with "*/10 * * * *" — no schedule runs.
b) A comment-only edit to the workflow files to force re-parsing.
c) Disabling and re-enabling the workflows via the API (PUT .../enable).
d) Renaming the files (daily-checkin.yml -> daily-checkin-v2.yml, rq-checkin.yml
   -> rq-checkin-v2.yml) so a brand-new workflow ID got registered. Still zero.
e) A dedicated probe workflow committed on 2026-12-14 (~15:5xZ) with cron
   "*/10 * * * *": [待填: 观测至 HH:MMZ，schedule run 数 = N]

Request
Please check whether cron triggers are actually registered for this repository on
your side, and re-register them. If the repository is stuck in some "no scheduled
workflows" state, please clear it.

If you need a minimal reproduction, the probe workflow above is still in the repo
at .github/workflows/schedule-probe.yml and can be left in place as long as
needed.
```

## 提交后

- 探针文件在裁决出来后就删（`git rm .github/workflows/schedule-probe.yml`）。
- 工单里明确说了它「can be left in place as long as needed」，删之前先确认工单已回复不需要它。
