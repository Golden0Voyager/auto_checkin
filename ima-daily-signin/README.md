# ima 每日登录福利 · 自动签到

> [!IMPORTANT]
> **2026-11-13 起，日常签到已收敛到 `~/Code/auto_checkin/dailycheckin` 的 `IMA` 插件（GitHub Actions 三趟 cron）**，
> 本机 `ima-daily-signin` launchd 任务已卸载。原因是两边共用同一份**轮换型** `refresh_token`、
> 一天合计 5 次 refresh，一旦服务端开始轮换会互相把对方作废；而云端插件无法原子回写轮换结果。
> 本项目代码、凭证和 `install-launchd.sh` 全部保留，用作**凭证恢复、离线自检与云端故障时的备用入口**，
> 但不要再默认装回本机做双通道。

自动领取腾讯 ima 客户端「设置 → 用量统计 → 每日登录福利」的每日 50 算力，
以及每周连续签满 7 天的满签奖励。风格与 `~/Code/auto_checkin/` 下
`minimax-daily-signin` / `workbuddy-auto-signin` 保持一致。

| 项目 | 规则 |
|---|---|
| 每日 | 50 算力，**领取后 7 天有效**，过期作废 |
| 满签 | 周一~周日连续签满，周日额外随机算力（社区实测过 80，一周合计 430） |
| 用途 | 仅抵扣 ima Copilot 内置模型，不能提现、不能给自定义 API Key 模型用 |
| 断签 | 灰掉的格子补不回来，脚本不会做补偿请求 |

## 文件

| 文件 | 作用 |
|---|---|
| `ima_common.py` | 协议常量、bkn 签名、HTTP 容错与脱敏、凭证/状态原子读写、有效期提取 |
| `ima_signin.py` | 签到主脚本：裁决、复核、有限重试、`--doctor` / `--probe-local` / `--dry-run` / `--json` |
| `ima_auth.py` | 微信扫码取凭证 / 失效恢复（只需扫一次） |
| `run-signin.sh` | launchd 入口，运行时解析 Python 路径 |
| `install-launchd.sh` / `uninstall-launchd.sh` | macOS 定时任务安装与卸载（**默认不启用**，仅备用） |
| `tests/test_offline.py` | 纯离线单测，不联网、不碰真实凭证 |

> 原先放在 `.github/workflows/` 的 `checkin.yml` / `recover.yml` 已于 2026-11-13 移到
> `~/Code/auto_checkin/.backups/ima-workflow-templates-20261113/`：本目录不是独立 git 仓库、
> 又被 `~/Code/.gitignore` 的 `/*/` 规则忽略，那两个文件从未被 GitHub 执行过，留着只会误导。
> 真正生效的云端实现是 `dailycheckin/ima/main.py`。

## 备用流程（本机手动 / 凭证恢复）

```bash
cd ~/Code/auto_checkin/ima-daily-signin

# 1) 自检：确认凭证状态 / 本机客户端是否留有登录态
python3 ima_signin.py --doctor
python3 ima_signin.py --probe-local

# 2) 扫码授权一次：生成 login_qr.jpg，用微信扫并确认
python3 ima_auth.py

# 3) 【默认不需要】仅当云端故障要临时接管时，才装回本机定时任务
bash install-launchd.sh
```

> 第 3 步必须在真实终端（Terminal.app / iTerm）里执行。从受限的自动化会话调用
> `launchctl bootstrap gui/<uid>` 会返回 `5: Input/output error`——已用极简 `/bin/echo`
> plist 做对照实验，确认与本项目配置无关，是 macOS 的 GUI 登录会话权限限制。
> 一次性安装器已归档到 `~/WorkBuddy/2026-11-11-11-55-14/archive/install-ima-signin.command`。
> **装回前先确认云端 `IMA` 键已从 `DAILYCHECKIN_CONFIG` 移除**，否则又变成双通道并发刷新。

2026-11-11 在这台 Mac 上实测：`com.tencent.imamac/Default/Cookies` 为空、
`Local State` 无 `os_crypt` 密钥，即本机没有可直接提取的登录态，
所以走一次微信扫码是必需的。换机器时先跑 `--probe-local` 再决定。

## 手动命令

```bash
python3 ima_signin.py --doctor        # 离线自检：凭证 + 权限 + 连续失败 + 有效期预警
python3 ima_signin.py --probe-local  # 只读探测客户端登录态，不解密、不输出令牌
python3 ima_signin.py --dry-run      # 只查状态，不领取
python3 ima_signin.py                # 正常签到
python3 ima_signin.py --json         # 一行 JSON（launchd / Actions）
python3 ima_auth.py --force          # 强制重新扫码
python3 ima_auth.py --to me@qq.com   # 二维码同时发邮箱（需 IMA_SMTP_* 环境变量）
python3 -m unittest discover -s tests -v   # 离线单测
```

输出示例：

```json
{"result": "CLAIMED", "daily_claimed": true, "daily_reward": 50, "verification": "OK", "retries": 0, "checkin_days": 3, "total_reward_points": 150, "consecutive_failures": 0}
{"result": "PARTIAL", "daily_claimed": true, "bonus_claimed": false, "retry_next_run": true, "report": "...满签奖励试领未成功，下轮自动补领"}
{"result": "NEED_AUTH", "report": "凭证已失效...", "needs_attention": true, "hint": "运行 python3 ima_auth.py 重新微信扫码"}
```

`PARTIAL` 表示日签已到账、但满签奖励或复核未确认，退出码非 0 让 Actions 标红，
下个排程自动补领（日签幂等，不会重复到账）。

日志：`~/Library/Logs/ImaDailySignin/out.log`、`err.log`，以及项目内 `signin.log`。
所有服务端文案出栈前先脱敏，日志里不会出现 token、cookie、手机号、邮箱。

## 当前部署形态（2026-11-13 起）

| | 云端 `dailycheckin` IMA 插件（**唯一日常入口**） | 本机项目（备用） |
|---|---|---|
| 位置 | `~/Code/auto_checkin/dailycheckin/dailycheckin/ima/main.py` | 本目录 |
| 排程 | 00:23 / 08:30 / 12:30 BJT 三趟 cron（GitHub 调度有延迟） | 无，launchd 已卸载 |
| 凭据 | Secret `DAILYCHECKIN_CONFIG` 的 `IMA` 键 | 本机 `credentials.json`（权限 600） |
| 免开机 | 是 | 否 |
| 用途 | 每日 50 算力 + 满签奖励 | 微信扫码重新授权、`--doctor` 自检、云端故障时临时接管 |

**为什么收敛成单通道**：两边原本用的是**逐字段完全相同的一份 `refresh_token`**，
本机 2 趟 + 云端 3 趟合计 5 次 refresh/天。轮换型令牌只允许一端独占刷新，
而 Actions 里的配置只读、无法原子回写轮换结果（插件会明确报
`refreshToken 已被服务端轮换` 要求更新 Secret）。一旦服务端开始轮换，
并发刷新会互相把对方那份作废。服务端按天幂等，签到本身不会重复加分，
但这个风险不值得为了 50 算力/天去承担。

云端配置在 `dailycheckin/config.json` 的 `IMA` 键，改完执行
`gh secret set DAILYCHECKIN_CONFIG --repo Golden0Voyager/dailycheckin < config.json`。
凭证失效时仍由本机跑 `python3 ima_auth.py` 微信扫码，再把
`ima_uid` / `uid_type` / `ima_guid` / `refresh_token` 四项填回云端配置的 `IMA` 键。

## 凭证与安全

- `credentials.json` 等同账号钥匙：`.gitignore` 已排除，写入时 `chmod 600`，
  `save_credentials()` 用同目录临时文件 + `os.replace()` 原子落盘，并保留 `.json.bak`。
- `.ima_state.json` 是本地运行状态（同样 600、同样被忽略）：上次成功日、连续失败次数、
  账号指纹、凭证有效期证据、本周累计。文件损坏会自动重置为空，不影响签到；
  Actions 版把它和凭证一起放进 Cache。
- **refresh token 轮换**：本实现会在刷新响应带回新 token 时**立刻原子写回**，
  且只请求一个确定端点，绝不拿长期凭证做候选扫描；Actions 流程也会把新凭证存回 Cache。
  社区 HAR 实测服务端当前**并不轮换**，这段属于防御性兼容（与 `cat_checkin` 结论一致）。
- 二维码 `login_qr.jpg` 有效期约 5 分钟，过期自动换一张，最多 3 张。
- 凭证失效时只报 `NEED_AUTH` 并退出非 0，不会尝试任何绕过登录的操作。

## 已处理的坑

| 坑 | 处理 |
|---|---|
| 满签奖励漏领 | 日签成功后**重新拉取**活动状态；以服务端 `status=3` 为唯一领取信号，不用本地日历锚定周日 |
| 幂等误判 | 只认业务码 `1002`，绝不用服务端文案里的「已签到」做启发式判断 |
| 静默失败 | 今日格状态异常、日签被拒、满签未知拒绝、复核失败，一律退出非 0 并交下轮补领 |
| 到账不明 | 领取后重拉活动信息，比对 `total_reward_points` 是否增加，结果写入 `verification` |
| 限流 403 / 网络抖动 | 仅对归一化码 `-1` 最多重试 2 次；业务拒绝绝不重放请求 |
| 日志泄密 | `redact()` 抹掉 token/cookie 片段、手机号、邮箱后才允许落盘 |
| 凭证悄悄过期 | 从 refresh 响应扫描常见 epoch 字段，`--doctor` 在剩余不足 3 天时预警 |
| 时区跨天 | 时间显示固定 UTC+8，不依赖机器或 CI 容器时区；满签判断完全交给服务端 status |
| 奖励字段 | 读 snake_case 的 `reward_received`（兼容 camelCase） |
| launchd 解释器失效 | plist 只写 `/bin/bash` + 包装脚本；升级 Python 不会导致 78 秒退 |
| plist 覆盖事故 | 写前备份，bootstrap 失败自动回滚，用 `launchctl print` 判活 |
| 任务没被 exec | RunAtLoad 后做健康检查：没有新输出就提示查 `last exit code` |

## 社区优化对照（2026-11-11）

从 `xxy9468615/cat_checkin` 与 `mortal-shaco/shaco-checkin` 提炼，**只搬思路、不搬代码**：

| 社区做法 | 本项目 | 理由 |
|---|---|---|
| 幂等只认业务码 `1002` | ✅ 采纳 | 文案里的「已签到」可能是真拒绝，误判会静默断签 |
| 今日格状态异常（1/4）判失败 | ✅ 采纳 | 原先只记一行消息仍退出 0，等于静默失败 |
| 满签未知拒绝判失败、交下轮补领 | ✅ 采纳 | 日签已到账且幂等，下轮只补试领，无重复收益 |
| 日签后重拉活动信息 | ✅ 采纳并扩展 | 除解锁满签格外，还用于到账复核 |
| 请求头补 `Origin`/`Referer`/`UA`/`Accept` | ✅ 采纳 | 降低撞网关拦截页概率 |
| 响应文案脱敏后再落日志 | ✅ 采纳 | 明文日志不能出现凭据片段 |
| refresh 响应提取过期时间 + 凭据指纹 | ✅ 采纳（简化为本地单文件） | 提前预警重扫；换账号自动重置状态 |
| 限流错误有限重试 | ✅ 采纳（最多 2 次，仅 `-1`） | 业务拒绝绝不重放 |
| 多账号 / Upstash Redis / 代理 / 框架级熔断 | ❌ 不做 | 单账号本地脚本；launchd 07:10/21:10 双跑本身已是重试层 |

## 已知限制

- 满签奖励由服务端按周一~周日结算，脚本只在接口返回 `status=3` 时试领；条目消失会跳过而不瞎猜。
- 算力 7 天有效，脚本只负责领，不负责花。
- 活动接口若改版（例如「今日」条目改名），脚本会报「活动可能已改版」而不会瞎猜。
- 到期预警依赖服务端是否回传过期字段；没有字段时只能等 `NEED_AUTH` 再扫码。

## 同类项目调研（2026-11-11）

用 GitHub 官方检索（仓库名 + `daily_login_activity` / `x-ima-bkn` / `IMA-REFRESH-TOKEN` 代码级特征词）扫过一遍：

| 项目 | 定位 | 活跃度 | 许可证 |
|---|---|---|---|
| `LeapYa/ima-qiandao` | 专门做 ima 签到，Actions + 微信扫码 | 3★ / 14 forks，11-11 仍在签到 | 无 |
| `xxy9468615/cat_checkin` | 聚合签到框架，`scripts/ima.py` 含 ima 任务 | 15★，11-11 更新 | 无 |
| `mortal-shaco/shaco-checkin` | 青龙面板 JS 聚合脚本，内含 ima 签到 | 6★，11-06 更新 | GPL-3.0 |
| `leo372239-1024/ima-checkin-opensource` | 旧接口方案：Fiddler 抓桌面 cookie + Windows 计划任务 | 0★，08-22 后停更 | MIT |
| `gilubd/ima-qiandao`、`jecobwangy/*`、`15014352135/*` | 同源复制 / 个人部署副本 | 0★ | 无 |
| `icekale/vpush`、`highkay/tencent-ima-copilot-mcp` | ima 扫码登录 / 知识库 MCP，不做签到 | 15★ / 136★ | MIT / 无 |

- `cat_checkin` 的协议文档最完整（HAR 抓包对齐、bkn 逐位验证、多账号 + Redis 状态、退出裁决），
  本项目已借鉴其幂等裁决、满签 status 驱动、领取后复核、请求头补全、日志脱敏、
  有效期证据与「refresh token 实测不轮换」等结论，详见上方「社区优化对照」。
- `ima-checkin-opensource` 用的是改版前的 `activity_center/complete_activity` + 100 算力/当日过期，
  规则与接口都已过时，别照着改。
- 多数同名仓库只是 `LeapYa/ima-qiandao` 的 fork，最近提交全是 `checkin YYYY-MM-DD` 自动日志，没有实质改进。

**结论**：专门做这件事已经很拥挤——1 个主项目 + 14 个 fork + 至少 2 个独立实现。
再开一个公开仓库只会是功能子集，所以本项目保持**本地自用**、并入 `auto_checkin/` 体系，
不单独开源；差异在 macOS launchd 落地、凭证原子写回、以及与你其它签到任务统一运维。

接口行为参考 `LeapYa/ima-qiandao` 与 `xxy9468615/cat_checkin`，两者均未附 LICENSE；
本项目只参考公开协议事实与已知坑，代码独立实现，未复制源码。
使用前请自行判断将账号凭证交给本地脚本的风险。
