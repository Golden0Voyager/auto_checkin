# MiniMax Code 每日签到（macOS 自动化）

每天自动完成 MiniMax Code 的签到，领取 400 积分（第 4、7 天为 1000 分）。

## 安装

```bash
bash ~/code/minimax-daily-signin/install-launchd.sh
```

排程：每天 **09:05** 主跑、**21:05** 兜底，登录时补跑一次。
日志：`~/Library/Logs/MiniMaxDailySignin/out.log`、`err.log`

## 卸载

```bash
bash ~/code/minimax-daily-signin/uninstall-launchd.sh
```

## 手动命令

```bash
python3 minimax-signin.py --doctor    # 离线自检：登录态位置 + 令牌有效期
python3 minimax-signin.py --dry-run   # 只查询，不领取
python3 minimax-signin.py             # 正常跑（客户端在运行时会自动跳过）
python3 minimax-signin.py --force     # 忽略「客户端正在运行」检查
```

## 工作方式

1. 读取 `~/.minimax/auth/<env>/<region>/<clientId>/auth.json`（客户端写入的明文 OAuth 令牌）
2. accessToken 过期才刷新；**刷新成功后立刻原子写回**，否则客户端的旧 refreshToken 会被作废
3. 检测到 MiniMax Code 正在运行就跳过本次，避免两边同时刷新令牌
4. `GET signin/status` 判断今日是否已签，未签才 `POST signin/claim`
5. 用 `credit/details` 核对积分是否真的到账

## 已知限制

- **refreshToken 单次使用、用后轮换**。若脚本刷新时客户端恰好在运行并抢先刷新，
  会有一方失效，届时打开一次客户端重新登录即可（日志会报 `NEED_RELOGIN`）。
- 国内版与国际版是两套账号体系；本脚本按 `~/.minimax/auth/` 下的目录自动定位，
  同时装了多个版本时取**最近更新**的那份登录态。
- 只读写 `~/.minimax/auth/` 下的令牌文件，不改动客户端任何其他数据。

## 输出示例

```json
{"result": "ALREADY", "report": "今日已签到（第 1 天，400 积分）", "http": 200, "day_no": 1, "points": 400}
{"result": "CLAIMED", "report": "签到成功：第 2 天 +400 积分（已核对到账）", "http": 200, ...}
{"result": "SKIP_APP_RUNNING", "report": "MiniMax Code 正在运行……为避免抢刷新令牌，本次跳过"}
{"result": "NEED_RELOGIN", "report": "refreshToken 已失效（invalid_grant），需要在客户端重新登录"}
```
