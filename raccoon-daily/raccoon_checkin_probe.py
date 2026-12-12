#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
商汤小浣熊「每日签到」对照实验工具（零第三方依赖，Python 3.8+）

用途：验证社区三方结论在你自己账号上到底成立不成立，重点是：
  1. GET /api/web/office/v3/setting_info 是否真的触发当日发放（旧模型）；
  2. 它能否把每日 300 积分的有效期从「当日 24:00」延长到 7 天；
  3. 你的凭证属于哪种寿命（2~3 小时 / >=7 天 / 30 天），refresh 是否可用；
  4. 按天幂等是否成立。

2026-12-09 改版（已在官网弹窗与前端 bundle 核实）：
  每日积分由「setting_info 副作用自动发放」改为「当天显式领取」：
    POST /api/web/points/v2/daily-claim/prepare  -> claim_token
    POST /api/web/points/v2/daily-claim          -> {claim_token, captcha_param}
  captcha_param 来自阿里云验证码 2.0（FeiLin 滑块），服务端硬校验，无验证码返回
  1000201 captcha_invalid。因此本工具不做验证码破解：daily 检测到 claimable 时
  发系统通知并给出领取页地址，由人拖一次滑块；后续排程用账单核对是否真的到账。
  未进入灰度的账号仍走旧的 setting_info 触发路径（legacy）。

设计原则：
  - 默认只读。只有显式执行 checkin / compare / idempotent / rewards 才会发写请求。
  - refresh_token 只打 /api/web/auth/v1/refresh 这一个确定端点，绝不拿它做候选扫描。
  - 刷新成功后立刻原子落盘（保留 .bak），并回写内存中的凭证。
  - 同一天不要反复触发；一次性 3000 奖励单独开关，领了不可逆。

凭证（环境变量）：
  RACCOON_TOKEN           access_token（必填，单账号模式）
  RACCOON_REFRESH_TOKEN   可选；401/200003 时用来续期
  RACCOON_TOKENS          多账号模式，换行或分号分隔，每条：
                          备注|access_token|refresh_token
  RACCOON_MAIN_SITE_URL   可选，默认 https://xiaohuanxiong.com
  RACCOON_CLIENT_VERSION  可选，默认 v1.0.35
  RACCOON_RECHECK_DELAY_MS 触发后重查账单的等待毫秒，默认 3000

无需安装小浣熊桌面客户端。三种取凭证方式，任选其一：
  login              本机回环自动回调（推荐，浏览器登录即可）
  login --qr         微信扫码 / 微信内打开链接
  login --paste      旧版网页授权，粘贴 office-raccoon:// 回调地址

用法：
  python3 raccoon_checkin_probe.py login                    # 取凭证并原子落盘
  python3 raccoon_checkin_probe.py token                    # 只读看本机客户端登录态
  python3 raccoon_checkin_probe.py token --show             # 顺带打印 export 命令
  python3 raccoon_checkin_probe.py selftest                 # 离线自测，无需网络
  python3 raccoon_checkin_probe.py probe                   # 只读体检，零风险
  python3 raccoon_checkin_probe.py checkin                 # 单账号前后对照，触发一次
                                                          # 今日已延效时会自动拦下（--force 可越过）
  python3 raccoon_checkin_probe.py compare                 # 双账号组间对照（最严谨）
  python3 raccoon_checkin_probe.py idempotent              # 当天再触发一次，验证幂等
  python3 raccoon_checkin_probe.py daily                   # launchd 入口：单行 JSON，不生成报告
  python3 raccoon_checkin_probe.py experiment              # 无人值守：等建行->判基线->触发->出报告
  python3 raccoon_checkin_probe.py rewards --yes           # 补领桌面/手机各 3000
  experiment 只在「今日有发放行且已延效」时跳过触发；今日无发放行时反而会主动触发，
  因为那正是最干净的建行/延效实验时机，不再依赖 00:00 的狭窄窗口。报告落在脚本同目录
  （可用 RACCOON_EXPERIMENT_REPORT_DIR 改路径、RACCOON_EXPERIMENT_WAIT_SECONDS 改等待）。
  python3 raccoon_checkin_probe.py probe --json            # 机器可读输出
"""

import argparse
import base64
import hmac
import http.server
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
import webbrowser
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple

ORIGIN = os.environ.get("RACCOON_MAIN_SITE_URL", "https://xiaohuanxiong.com").rstrip("/")
P_BALANCE = "/api/web/points/v1/balance"
P_BILLS = "/api/web/points/v2/bills?paging.limit=100&type=income"
P_SETTING = "/api/web/office/v3/setting_info"
P_DAILY_CLAIM_PREPARE = "/api/web/points/v2/daily-claim/prepare"
P_DAILY_CLAIM = "/api/web/points/v2/daily-claim"
CLAIM_PAGE_URL = ORIGIN + "/work/points"
P_REFRESH = "/api/web/auth/v1/refresh"
P_DESKTOP_GRANT = "/api/web/desktop/v1/login/points/grant"
P_MOBILE_GRANT = "/api/web/mobile/v1/login/points/grant"
P_QR_LOGIN = "/api/web/auth/v1/login_with_qrcode_code"
P_CODE_EXCHANGE = "/api/web/auth/v1/login_with_authorization_code"

# 登录链路的客户端标识（协议来源见文件末尾「协议来源」）
LOGIN_HEADERS = {
    "Accept": "application/json",
    "Content-Type": "application/json",
    "X-Client-Name": "raccoon-work",
    "X-Client-Platform": "desktop-windows",
    "X-Client-Version": "v1.1.5",
    "X-Raccoon-Language": "zh",
}
LOGIN_TIMEOUT_SECONDS = 300
POLL_INTERVAL_SECONDS = 2.0

CLIENT_HEADERS = {
    "X-Client-Platform": "desktop-windows",
    "X-Client-Version": os.environ.get("RACCOON_CLIENT_VERSION", "v1.0.35"),
    "X-Raccoon-Language": "zh",
    "User-Agent": os.environ.get("RACCOON_UA", "node"),
    "Accept": "application/json",
}

STATE_PATH = os.environ.get(
    "RACCOON_PROBE_STATE",
    os.path.join(os.path.dirname(os.path.abspath(__file__)), ".raccoon_probe_state.json"),
)
# 通知节流状态：只记日期与次数，不含任何凭证
NOTICE_STATE_PATH = os.path.join(
    os.path.dirname(os.path.abspath(STATE_PATH)), ".raccoon_claim_notice.json")

# 桌面客户端登录态（只读，绝不改写）。macOS 与 Windows/Linux 常见布局都覆盖。
AUTH_FILE_CANDIDATES = [
    os.path.expanduser("~/.office-raccoon/agent/config/auth.json"),
    os.path.expanduser("~/.box-agent/config/auth.json"),
    os.path.expanduser("~/Library/Application Support/office-raccoon/agent/config/auth.json"),
    os.path.expanduser("~/Library/Application Support/office-raccoon/config/auth.json"),
]

# 社区实测只有两档：约 86399s（当日清零）/ 604799s（延效 7 天）。48h 居中即可。
EXTENDED_MIN_SECONDS = 48 * 3600
AUTH_ERROR_CODES = {200001, 200002, 200003}


# --------------------------------------------------------------------------
# 基础工具
# --------------------------------------------------------------------------
def log(msg: str) -> None:
    print(msg, flush=True)


def mask(text: str, keep: int = 6) -> str:
    if not text:
        return "(空)"
    if len(text) <= keep + 4:
        return "*" * len(text)
    return text[:keep] + "..." + text[-4:]


def beijing_today() -> str:
    return (datetime.now(timezone.utc) + timedelta(hours=8)).strftime("%Y-%m-%d")


def beijing_hour() -> int:
    return (datetime.now(timezone.utc) + timedelta(hours=8)).hour


def parse_dt(value: Any) -> Optional[datetime]:
    if not value:
        return None
    s = str(value).strip().replace("Z", "+00:00")
    try:
        dt = datetime.fromisoformat(s)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone(timedelta(hours=8)))
    return dt


def jwt_exp(token: str) -> Optional[int]:
    try:
        parts = token.split(".")
        if len(parts) != 3:
            return None
        payload = parts[1] + "=" * (-len(parts[1]) % 4)
        data = json.loads(base64.urlsafe_b64decode(payload).decode("utf-8"))
        return int(data["exp"]) if "exp" in data else None
    except Exception:
        return None


def describe_expiry(token: str) -> str:
    exp = jwt_exp(token)
    if exp is None:
        return "非 JWT 或无法解码，无法从本地判断寿命"
    hours = (exp - int(time.time())) / 3600.0
    expiry = datetime.fromtimestamp(exp, timezone(timedelta(hours=8)))
    return "剩余 %.1f 小时，签发总时长线索见 JWT exp=%s（北京时间 %s）" % (
        hours,
        exp,
        expiry.strftime("%Y-%m-%d %H:%M:%S"),
    )


def load_state() -> Dict[str, str]:
    try:
        with open(STATE_PATH, "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def save_state(state: Dict[str, str]) -> None:
    """刷新响应必须立刻原子落盘：临时文件 -> fsync -> os.replace，并保留 .bak。"""
    directory = os.path.dirname(STATE_PATH) or "."
    os.makedirs(directory, exist_ok=True)
    if os.path.exists(STATE_PATH):
        try:
            shutil.copy2(STATE_PATH, STATE_PATH + ".bak")
        except OSError:
            pass
    fd, tmp = tempfile.mkstemp(prefix=".raccoon_probe_", dir=directory)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(state, f, ensure_ascii=False, indent=2, sort_keys=True)
            f.flush()
            os.fsync(f.fileno())
        os.chmod(tmp, 0o600)
        os.replace(tmp, STATE_PATH)
    except Exception:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise


class Credential(object):
    def __init__(self, label: str, token: str, refresh: str = ""):
        self.label = label
        self.token = token
        self.refresh = refresh
        self.refreshed = False
        self.refresh_note = ""

    def summary(self) -> str:
        return "%s token=%s refresh=%s" % (
            self.label,
            mask(self.token),
            mask(self.refresh),
        )


def load_local_auth() -> Tuple[str, Dict[str, str]]:
    """只读探测桌面客户端 auth.json，返回 (路径, 字段字典)。"""
    for path in AUTH_FILE_CANDIDATES:
        if not os.path.isfile(path):
            continue
        try:
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
        except (OSError, ValueError):
            continue
        if isinstance(data, dict):
            return path, data
    return "", {}


def auth_fields(data: Dict[str, str]) -> Tuple[str, str]:
    def pick(*keys: str) -> str:
        for key in keys:
            value = data.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip().replace("Bearer ", "")
        return ""
    return pick("access_token", "accessToken", "token"), pick("refresh_token", "refreshToken")


def read_credentials(require_multi: bool = False) -> List[Credential]:
    state = load_state()
    env_token = os.environ.get("RACCOON_TOKEN", "").strip()
    env_refresh = os.environ.get("RACCOON_REFRESH_TOKEN", "").strip()
    token = (state.get("access_token") or env_token or "").strip()
    refresh = (state.get("refresh_token") or env_refresh or "").strip()
    if not token:
        _, local = load_local_auth()
        local_token, local_refresh = auth_fields(local)
        token, refresh = local_token, local_refresh
    if token:
        return [Credential("账号1", token, refresh)]

    raw = os.environ.get("RACCOON_TOKENS", "").strip()
    if raw:
        out = []
        for i, line in enumerate(raw.replace(";", "\n").splitlines()):
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            parts = [p.strip() for p in line.split("|")]
            if len(parts) == 1:
                out.append(Credential("账号%d" % (i + 1), parts[0]))
            elif len(parts) == 2:
                out.append(Credential(parts[0] or "账号%d" % (i + 1), parts[1]))
            else:
                out.append(Credential(parts[0] or "账号%d" % (i + 1), parts[1], parts[2]))
        if out:
            return out
    if require_multi:
        raise SystemExit("缺少凭证：请设置 RACCOON_TOKEN 或 RACCOON_TOKENS（多账号）")
    return []


def require_one() -> Credential:
    creds = read_credentials()
    if not creds:
        raise SystemExit(
            "缺少凭证。请先设置环境变量：\n"
            '  export RACCOON_TOKEN="你的 access_token"\n'
            '  export RACCOON_REFRESH_TOKEN="可选，用于自动续期"\n'
            "也可以先跑 selftest（离线）或 probe --json 了解输出结构。"
        )
    return creds[0]


# --------------------------------------------------------------------------
# HTTP：单一 refresh 端点 + 原子落盘 + 401 只重试一次
# --------------------------------------------------------------------------
class ApiError(Exception):
    def __init__(self, message: str, status: int = 0, code: Optional[int] = None):
        super(ApiError, self).__init__(message)
        self.status = status
        self.code = code

    @property
    def is_auth(self) -> bool:
        return self.status in (401, 403) or (
            self.code in AUTH_ERROR_CODES if self.code is not None else False
        )


def http_json(
    method: str,
    path: str,
    credential: Credential,
    body: Optional[Dict[str, Any]] = None,
    client_headers: bool = True,
    extra_headers: Optional[Dict[str, str]] = None,
    timeout: int = 20,
    auth: bool = True,
) -> Tuple[int, Dict[str, Any], str]:
    url = path if path.startswith("http") else ORIGIN + path
    headers = {"Content-Type": "application/json"}
    if auth:
        headers["Authorization"] = "Bearer " + credential.token
    if client_headers:
        headers.update(CLIENT_HEADERS)
    if extra_headers:
        headers.update(extra_headers)
    data = None
    if body is not None:
        data = json.dumps(body).encode("utf-8")
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            status, text = resp.status, resp.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        status, text = e.code, e.read().decode("utf-8", "replace")
    except urllib.error.URLError as e:
        raise ApiError("网络错误：%s" % e.reason)
    try:
        payload = json.loads(text)
    except ValueError:
        # 非 JSON 响应保留原文前 160 字，方便定位网关/风控页
        raise ApiError("响应不是 JSON（HTTP %d）：%s" % (status, text[:160]), status)
    if not isinstance(payload, dict):
        payload = {}
    code = payload.get("code") if "code" in payload else None
    if code is not None and code != 0:
        raise ApiError(
            "业务码 %s：%s" % (code, payload.get("message") or payload.get("msg") or ""),
            status,
            code if isinstance(code, int) else None,
        )
    if status >= 400:
        raise ApiError("HTTP %d：%s" % (status, text[:160]), status)
    return status, payload, text


def refresh_once(credential: Credential) -> None:
    """轮换型 refreshToken 铁律：只打这一个确定端点，成功立刻原子落盘。"""
    if not credential.refresh:
        raise ApiError("登录态失效且没有 refresh_token，请重新登录", 401)
    # refresh 端点只认 body 里的 refresh_token，不带过期的 Bearer（社区实现一致）
    status, payload, _ = http_json(
        "POST", P_REFRESH, credential, body={"refresh_token": credential.refresh},
        client_headers=False, timeout=20, auth=False,
    )
    data = payload.get("data") or {}
    new_access = (data.get("access_token") or "").strip()
    if not new_access:
        raise ApiError("refresh 响应里没有 access_token", status)
    new_refresh = (data.get("refresh_token") or credential.refresh).strip()
    changed = new_access != credential.token or new_refresh != credential.refresh
    credential.token = new_access
    credential.refresh = new_refresh
    credential.refreshed = True
    credential.refresh_note = (
        "refresh 返回了新凭证（已原子落盘）" if changed
        else "refresh 原样换回同一凭证：本机该登录方式很可能没有可用续期"
    )
    save_state({"access_token": new_access, "refresh_token": new_refresh})
    log("   [凭证] %s" % credential.refresh_note)


def call(credential: Credential, method: str, path: str, **kwargs: Any) -> Dict[str, Any]:
    try:
        return http_json(method, path, credential, **kwargs)[1]
    except ApiError as e:
        if not e.is_auth or credential.refreshed:
            raise
        log("   [凭证] 命中鉴权失败（%s），尝试续期一次" % e)
        refresh_once(credential)
        return http_json(method, path, credential, **kwargs)[1]


# --------------------------------------------------------------------------
# 读数与判定（纯函数，便于离线自测）
# --------------------------------------------------------------------------
def data_of(payload: Dict[str, Any]) -> Dict[str, Any]:
    data = payload.get("data")
    return data if isinstance(data, dict) else {}


def available_points(payload: Dict[str, Any]) -> Optional[float]:
    data = data_of(payload)
    for key in ("available_points", "available", "balance", "points"):
        if key in data and isinstance(data[key], (int, float)):
            return float(data[key])
    return None


def items_of(payload: Dict[str, Any]) -> List[Dict[str, Any]]:
    data = data_of(payload)
    for key in ("items", "list", "records", "bills"):
        if isinstance(data.get(key), list):
            return [x for x in data[key] if isinstance(x, dict)]
    return []


def latest_daily_grant(payload: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    grants = [x for x in items_of(payload) if x.get("biz_type") == "daily_grant"]
    if not grants:
        return None
    def sort_key(x: Dict[str, Any]) -> str:
        return str(x.get("created_at") or x.get("grant_at") or "")
    return max(grants, key=sort_key)


def classify(
    before_balance: Optional[float],
    after_balance: Optional[float],
    latest: Optional[Dict[str, Any]],
    today: str,
) -> Dict[str, Any]:
    """把三处分歧收敛成可判定的结论。"""
    grant_at = parse_dt(latest.get("grant_at")) if latest else None
    expire_at = parse_dt(latest.get("expire_at")) if latest else None
    created_date = str(latest.get("created_at") or "")[:10] if latest else ""
    span = (expire_at - grant_at).total_seconds() if grant_at and expire_at else None
    delta = (
        after_balance - before_balance
        if before_balance is not None and after_balance is not None
        else None
    )
    granted_today = bool(latest) and created_date == today
    latest_extended = bool(span is not None and span >= EXTENDED_MIN_SECONDS)
    return {
        "today": today,
        "balance_before": before_balance,
        "balance_after": after_balance,
        "balance_delta": delta,
        "granted_today": granted_today,
        "created_date": created_date,
        "created_at": str(latest.get("created_at")) if latest else None,
        "valid_span_seconds": span,
        "latest_extended": latest_extended,
        # 只描述「今天这笔」是否已延效；最新一条可能是昨天的，不能混为一谈
        "extended_to_7d": bool(granted_today and latest_extended),
        "expire_at": str(latest.get("expire_at")) if latest else None,
        "points": latest.get("points") if latest else None,
        "verdict": (
            "今日无发放行" if not latest
            else "今日无发放行（最新一笔为 %s）" % created_date if not granted_today
            else "已延长至 7 天" if latest_extended
            else "仍当日清零" if span is not None
            else "账单缺少 grant_at/expire_at，无法判定"
        ),
    }


def assess_baseline(classification: Dict[str, Any]) -> Tuple[str, str]:
    """判断今天适不适合做「setting_info 是否延效」的前后对照。

    必须先判 granted_today —— 最新一条账单可能是昨天的，只看档位会把
    「今天还没有发放行」误判成「今天已延效」（2026-11-06 实际踩过）。

    polluted：今天有发放行且已延效 -> 归因失效，必须换自然日。
    ideal   ：今天有发放行但仍当日清零 -> 最理想的前后对照起点。
    missing ：今天尚无发放行 -> 主动触发，看它是否负责建行与延效。
    """
    if not classification.get("granted_today"):
        return "missing", "今日尚无 daily_grant 发放行；主动触发可验证 setting_info 是否负责建行与延效"
    if classification.get("extended_to_7d"):
        return "polluted", "今日这笔已延长至 7 天，触发动作的延效贡献已无法归因"
    return "ideal", "今日已发放但仍是当日清零档，这是最理想的前后对照基线"


# --------------------------------------------------------------------------
# 2026-12-09 显式领取模型：状态判定、系统通知与节流
# --------------------------------------------------------------------------
def claim_of(setting: Dict[str, Any]) -> Dict[str, Any]:
    """解析 setting_info.data.daily_point_claim。

    灰度账号会带 {enabled, status, points, business_date_timestamp}；
    未灰度账号没有这个字段，返回 present=False，由调用方回落到旧逻辑。
    """
    raw = setting.get("daily_point_claim")
    if not isinstance(raw, dict):
        return {
            "present": False,
            "enabled": False,
            "status": "",
            "points": None,
            "business_date": None,
        }
    ts = raw.get("business_date_timestamp")
    business_date = None
    if isinstance(ts, (int, float)) and ts > 0:
        business_date = datetime.fromtimestamp(
            ts / 1000.0, timezone(timedelta(hours=8))).strftime("%Y-%m-%d")
    return {
        "present": True,
        "enabled": raw.get("enabled") is True,
        "status": str(raw.get("status") or ""),
        "points": raw.get("points"),
        "business_date": business_date,
    }


def decide_claim(claim: Dict[str, Any], granted_today: bool) -> str:
    """把「领取状态」与「账单是否已到账」收敛成一个动作。

    legacy     ：未进入显式领取灰度，走旧的 setting_info 触发逻辑
    already    ：账单已有今日发放行，无需动作
    need_claim ：服务端明确可领但账单没有 -> 通知 + 人工过验证码
    pending    ：服务端说已领取/处理中，账单尚未出 -> 下次排程复查
    unknown    ：enabled 但状态不认识 -> 交给人看
    """
    if not claim.get("present") or not claim.get("enabled"):
        return "legacy"
    if granted_today:
        return "already"
    status = claim.get("status") or ""
    if status == "claimable":
        return "need_claim"
    if status in ("claimed", "claiming", "processing", "success"):
        return "pending"
    return "unknown"


def notify_macos(title: str, message: str) -> bool:
    """发一条系统通知；非 macOS 或通知权限被拒时静默失败，不影响主流程。"""
    if sys.platform != "darwin":
        return False
    script = (
        "on run argv\n"
        "display notification (item 2 of argv) with title (item 1 of argv)\n"
        "end run"
    )
    try:
        subprocess.run(
            ["osascript", "-e", script, title, message],
            check=False, capture_output=True, timeout=10,
        )
        return True
    except (OSError, subprocess.SubprocessError):
        return False


def load_notice_state() -> Dict[str, Any]:
    try:
        with open(NOTICE_STATE_PATH, "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def save_notice_state(state: Dict[str, Any]) -> None:
    directory = os.path.dirname(NOTICE_STATE_PATH) or "."
    try:
        os.makedirs(directory, exist_ok=True)
        fd, tmp = tempfile.mkstemp(prefix=".raccoon_notice_", dir=directory)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(state, f, ensure_ascii=False, indent=2, sort_keys=True)
        os.chmod(tmp, 0o600)
        os.replace(tmp, NOTICE_STATE_PATH)
    except OSError:
        pass


def notice_due(state: Dict[str, Any], today: str, hour: int) -> Tuple[bool, Dict[str, Any]]:
    """每天最多提醒两次：首次发现可领取 + 21 点后的临期提醒。"""
    count = int(state.get("count") or 0)
    if state.get("date") != today:
        return True, {"date": today, "count": 1}
    if count < 2 and hour >= 21:
        return True, {"date": today, "count": count + 1}
    return False, state


# --------------------------------------------------------------------------
# WKWebView 全自动尝试（社区实现 mickeu/raccoon-gateway 的本机复刻）
# --------------------------------------------------------------------------
def wkclaim_paths() -> Tuple[str, str]:
    here = os.path.dirname(os.path.abspath(__file__))
    return os.path.join(here, "wkclaim"), os.path.join(here, "wkclaim.swift")


def wk_attempted_today(today: str) -> bool:
    return load_notice_state().get("wk_attempt_date") == today


def mark_wk_attempted(today: str) -> None:
    state = load_notice_state()
    state["wk_attempt_date"] = today
    save_notice_state(state)


def wkclaim_try(timeout_seconds: int = 130) -> Dict[str, Any]:
    """在系统 WKWebView 里跑官方 SDK 领取链路，成败都由上层用账本复核。

    每天只尝试一次（见 wk_attempted_today）：反复提交失败验证码可能给账号
    添失败记录。无感放行失败时回落到通知人工领取。可用 RACCOON_WKCLAIM=0 关闭。
    """
    if os.environ.get("RACCOON_WKCLAIM") == "0":
        return {"state": "disabled", "points": 0, "msg": "RACCOON_WKCLAIM=0"}
    binary, source = wkclaim_paths()
    if not os.path.exists(binary):
        if not os.path.exists(source) or not shutil.which("swiftc"):
            return {"state": "no-binary", "points": 0, "msg": "wkclaim 二进制与源码均不可用"}
        try:
            subprocess.run(
                ["swiftc", "-O", source, "-o", binary,
                 "-framework", "WebKit", "-framework", "AppKit"],
                check=True, capture_output=True, timeout=240)
        except (OSError, subprocess.SubprocessError) as e:
            return {"state": "build-failed", "points": 0, "msg": str(e)[:120]}
    env = dict(os.environ)
    env["RACCOON_STATE"] = STATE_PATH
    try:
        proc = subprocess.run(
            [binary, str(timeout_seconds)], env=env,
            capture_output=True, text=True, timeout=timeout_seconds + 30)
    except (OSError, subprocess.SubprocessError) as e:
        return {"state": "failed", "points": 0, "msg": str(e)[:120]}
    for line in reversed((proc.stdout or "").splitlines()):
        line = line.strip()
        if line.startswith("{"):
            try:
                data = json.loads(line)
                return {
                    "state": str(data.get("state") or "failed"),
                    "points": data.get("points") or 0,
                    "msg": str(data.get("msg") or "")[:160],
                }
            except ValueError:
                continue
    return {"state": "failed", "points": 0, "msg": (proc.stderr or "")[:120]}


def snapshot(credential: Credential) -> Dict[str, Any]:
    balance = call(credential, "GET", P_BALANCE)
    bills = call(credential, "GET", P_BILLS)
    return {
        "balance": available_points(balance),
        "bills": bills,
        "raw_balance": data_of(balance),
    }


def observe(credential: Credential, label: str) -> Dict[str, Any]:
    snap = snapshot(credential)
    latest = latest_daily_grant(snap["bills"])
    return {
        "label": label,
        "classification": classify(snap["balance"], snap["balance"], latest, beijing_today()),
        "bill_count": len(items_of(snap["bills"])),
    }


# --------------------------------------------------------------------------
# 实验命令
# --------------------------------------------------------------------------
def cmd_probe(as_json: bool) -> int:
    cred = require_one()
    log("只读体检（不发任何写请求）：%s" % cred.summary())
    log("  凭证寿命：%s" % describe_expiry(cred.token))
    snap = snapshot(cred)
    latest = latest_daily_grant(snap["bills"])
    claim = claim_of(data_of(call(cred, "GET", P_SETTING)))
    result = {
        "account": cred.label,
        "beijing_today": beijing_today(),
        "balance": snap["balance"],
        "balance_fields": snap["raw_balance"],
        "bill_count": len(items_of(snap["bills"])),
        "latest_daily_grant": latest,
        "daily_point_claim": claim,
        "classification": classify(snap["balance"], snap["balance"], latest, beijing_today()),
        "jwt": describe_expiry(cred.token),
        "refreshed": cred.refreshed,
        "refresh_note": cred.refresh_note,
    }
    if as_json:
        log(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        log("  北京日期：%s" % result["beijing_today"])
        log("  当前余额：%s" % result["balance"])
        log("  账单条数（income）：%d" % result["bill_count"])
        log("  最新 daily_grant：%s" % json.dumps(latest, ensure_ascii=False) if latest else "  最新 daily_grant：无")
        c = result["classification"]
        log("  今日是否已发放：%s" % c["granted_today"])
        log("  最新一笔档位：%s（%s 秒，created_at=%s）" % (
            "延效 7 天" if c["latest_extended"] else "当日清零",
            c["valid_span_seconds"], c["created_at"]))
        if claim["enabled"]:
            log("  每日积分领取：status=%s，points=%s，业务日=%s" % (
                claim["status"], claim["points"], claim["business_date"]))
            log("  说明：2026-12-09 起为当天显式领取（阿里云滑块验证），")
            log("        setting_info 不再发放；需要人工到 %s 领取。" % CLAIM_PAGE_URL)
            return 0
        level, note = assess_baseline(c)
        log("\n  基线判定 [%s]：%s" % (level, note))
        if level == "polluted":
            log("  今天不要跑 checkin 做延效判定（结果无意义）；可跑 idempotent 验幂等，")
            log("  或等下一个自然日、当日 300 积分尚未延效时再跑 experiment。")
        elif level == "ideal":
            log("  现在正是跑 experiment / checkin 的时机：留下基线，触发一次，再比较档位变化。")
        else:
            log("  今天还没有发放行 —— 这是最干净的触发实验时机，直接跑 experiment：")
            log("  看 setting_info 是否会建出今日新行、以及新行是 86399s 还是 604799s。")
    return 0


def run_before_after(credential: Credential, do_trigger: bool) -> Dict[str, Any]:
    before = snapshot(credential)
    trigger = None
    if do_trigger:
        trigger = data_of(call(credential, "GET", P_SETTING))
        delay = int(os.environ.get("RACCOON_RECHECK_DELAY_MS", "3000"))
        if delay > 0:
            time.sleep(delay / 1000.0)
    after = snapshot(credential)
    latest = latest_daily_grant(after["bills"])
    result = {
        "account": credential.label,
        "triggered": do_trigger,
        "setting_info_response": trigger,
        "classification": classify(before["balance"], after["balance"], latest, beijing_today()),
        "refreshed": credential.refreshed,
        "refresh_note": credential.refresh_note,
    }
    return result


def print_result(result: Dict[str, Any]) -> None:
    c = result["classification"]
    log("\n  [%s] %s" % (result["account"], "触发 setting_info" if result["triggered"] else "未触发（对照组）"))
    log("    余额：%s -> %s（差 %s）" % (
        c["balance_before"], c["balance_after"], c["balance_delta"]))
    log("    今日发放入账：%s" % c["granted_today"])
    log("    有效期档位：%s（%s 秒，expire_at=%s）" % (
        c["verdict"], c["valid_span_seconds"], c["expire_at"]))
    if result.get("refresh_note"):
        log("    续期：%s" % result["refresh_note"])


def cmd_checkin(as_json: bool, force: bool) -> int:
    cred = require_one()
    log("单账号前后对照：%s" % cred.summary())
    log("  提醒：服务端按天幂等，一天只有一次干净的对照机会；跑完不要立刻重跑。")
    baseline_snap = snapshot(cred)
    baseline = classify(
        baseline_snap["balance"], baseline_snap["balance"],
        latest_daily_grant(baseline_snap["bills"]), beijing_today())
    level, note = assess_baseline(baseline)
    log("  基线段位：%s（%s）" % (baseline["verdict"], note))
    claim = claim_of(data_of(call(cred, "GET", P_SETTING)))
    if claim["enabled"]:
        log("\n  已停止触发：每日积分从 2026-12-09 起改为「当天显式领取」，")
        log("  setting_info 的 GET 不再负责发放，前后对照已失效（status=%s）。" % claim["status"])
        log("  用 daily 检测状态；可领时会提醒，到 %s 拖一下验证码即可。" % CLAIM_PAGE_URL)
        return 0
    if level == "polluted" and not force:
        log("\n  已停止触发：今天的 300 积分已延效 7 天，服务端已认定你今天登录过，")
        log("  再做前后对照无法证明 setting_info 的延效贡献，硬跑只会得到假阴性。")
        log("    - 想验幂等：python3 raccoon_checkin_probe.py idempotent")
        log("    - 想验延效：等下一自然日 00:00 后、任何网页/客户端登录之前，先 probe 再 checkin")
        log("    - 仍要强制触发：加 --force（仅适合验幂等，别拿结果判延效）")
        return 0
    result = run_before_after(cred, True)
    result["baseline"] = baseline
    result["baseline_level"] = level
    if as_json:
        log(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        print_result(result)
        log("    档位变化：%s -> %s" % (
            baseline["verdict"], result["classification"]["verdict"]))
        log("\n  判读：余额差>0 或今日新增 daily_grant => 触发发放成立；")
        log("        valid_span>=172800 且基线是「仍当日清零」=> setting_info 能延效 7 天；")
        log("        档位没变 => 支持「只有真登录才更新 last_login_at」。")
    return 0


def cmd_compare(as_json: bool) -> int:
    creds = read_credentials(require_multi=True)
    if len(creds) < 2:
        raise SystemExit(
            "组间对照需要至少 2 个账号：用 RACCOON_TOKENS 配置，格式 "
            '"备注|access_token|refresh_token"，每条一行。\n'
            "A 组不触发、B 组触发，同日比较两者 expire_at 档位，可排除「00:00 自动发放」的干扰。"
        )
    log("组间对照：%d 个账号，第 1 个不触发，其余触发" % len(creds))
    log("  前提：两个账号今天都还没有延效（先各自 probe 确认），否则「延效」这一项无法归因。")
    results = []
    for i, cred in enumerate(creds):
        log("\n  处理 %s ..." % cred.summary())
        try:
            results.append(run_before_after(cred, do_trigger=(i > 0)))
        except ApiError as e:
            results.append({"account": cred.label, "error": str(e), "triggered": i > 0})
    if as_json:
        log(json.dumps(results, ensure_ascii=False, indent=2))
    else:
        for r in results:
            if "error" in r:
                log("\n  [%s] 失败：%s" % (r["account"], r["error"]))
            else:
                print_result(r)
        ok = [r for r in results if "classification" in r]
        if len(ok) >= 2:
            control = ok[0]["classification"]
            treated = ok[1]["classification"]
            log("\n  对照结论：")
            log("    对照组 extended=%s / 实验组 extended=%s" % (
                control["extended_to_7d"], treated["extended_to_7d"]))
            if treated["extended_to_7d"] and not control["extended_to_7d"]:
                log("    => setting_info 确实能延效（AIPunch 的结论适用于你的账号）")
            elif not treated["extended_to_7d"] and not control["extended_to_7d"]:
                log("    => 两边都没延效，支持「只有真登录才更新 last_login_at」")
            else:
                log("    => 结果不干净（可能今天已登录过），换个自然日重做")
    return 0


def cmd_idempotent(as_json: bool) -> int:
    cred = require_one()
    claim = claim_of(data_of(call(cred, "GET", P_SETTING)))
    if claim["enabled"]:
        log("每日积分已是显式领取模型（status=%s）：setting_info 触发幂等测试已失效。" % claim["status"])
        log("请用 daily 检测 + 网页领取：%s" % CLAIM_PAGE_URL)
        return 0
    log("幂等验证：当天第 2 次触发 setting_info（%s）" % cred.summary())
    before = snapshot(cred)
    data_of(call(cred, "GET", P_SETTING))
    time.sleep(int(os.environ.get("RACCOON_RECHECK_DELAY_MS", "3000")) / 1000.0)
    after = snapshot(cred)
    c = classify(before["balance"], after["balance"], latest_daily_grant(after["bills"]), beijing_today())
    result = {"account": cred.label, "classification": c,
              "idempotent": c["balance_delta"] in (0, 0.0, None)}
    if as_json:
        log(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        log("  余额差：%s（0 表示按天幂等成立）" % c["balance_delta"])
        log("  账单条数未增加也说明没有重复发放；若余额下降，可能是期间有消耗，以账单为准。")
    return 0


def experiment_report_path(today: str, suffix: str) -> str:
    directory = os.environ.get(
        "RACCOON_EXPERIMENT_REPORT_DIR",
        os.path.dirname(os.path.abspath(__file__)))
    os.makedirs(directory, exist_ok=True)
    return os.path.join(directory, "raccoon_experiment_%s.%s" % (today, suffix))


def render_experiment(
    today: str, cred: Credential, level: str, note: str,
    base: Dict[str, Any], after: Dict[str, Any], triggered: bool, conclusion: str,
) -> str:
    def fmt(value: Any) -> str:
        return "—" if value is None else str(value)
    def yes(value: Any) -> str:
        return "是" if value else "否"
    stamp = datetime.now(timezone(timedelta(hours=8))).strftime("%Y-%m-%d %H:%M:%S")
    return "\n".join([
        "# 小浣熊每日积分对照实验 · %s" % today,
        "",
        "执行时间：%s（北京时间）　账号：%s　凭证：%s" % (stamp, cred.label, mask(cred.token)),
        "",
        "## 结果",
        "",
        "| 观察项 | 基线 | 结束 |",
        "| --- | --- | --- |",
        "| 余额 | %s | %s |" % (fmt(base["balance_before"]), fmt(after["balance_after"])),
        "| 今日发放入账 | %s | %s |" % (yes(base["granted_today"]), yes(after["granted_today"])),
        "| 有效期档位 | %s | %s |" % (base["verdict"], after["verdict"]),
        "| valid_span（秒） | %s | %s |" % (
            fmt(base["valid_span_seconds"]), fmt(after["valid_span_seconds"])),
        "| expire_at | %s | %s |" % (fmt(base["expire_at"]), fmt(after["expire_at"])),
        "| 发放行 created_at | %s | %s |" % (
            fmt(base["created_at"]), fmt(after["created_at"])),
        "",
        "- 本次是否触发 `setting_info`：**%s**" % yes(triggered),
        "- 基线判定：`%s` — %s" % (level, note),
        "",
        "## 结论",
        "",
        conclusion,
        "",
        "## 口径与边界",
        "",
        "- 判据来自 `/points/v2/bills?type=income` 中 `daily_grant` 的 `expire_at − grant_at`："
        "86399s 为当日清零，604799s 为延效 7 天；「今日」按北京时间 UTC+8 切日。",
        "- 本次**未执行** `rewards`（一次性 3000 奖励需用户单独确认），未修改凭证文件，"
        "未重新登录，未调用 refresh。",
        "- 账单建行可能有同步延迟；若结论为「档位未变」，建议 10 分钟后跑一次 `probe` 复查。",
        "",
    ]) + "\n"


def cmd_experiment(as_json: bool) -> int:
    """无人值守：判基线 -> 只在「今日已延效」时跳过 -> 其余情况触发一次 -> 出报告。

    不再依赖 00:00 的狭窄窗口：今日无发放行（missing）本身就是最干净的触发实验时机，
    直接触发 setting_info，看它是否建出今日新行以及新行的档位。
    """
    cred = require_one()
    today = beijing_today()
    wait = float(os.environ.get("RACCOON_EXPERIMENT_WAIT_SECONDS", "60"))
    log("无人值守对照实验：%s" % cred.summary())
    snap = snapshot(cred)
    base = classify(snap["balance"], snap["balance"],
                    latest_daily_grant(snap["bills"]), today)
    level, note = assess_baseline(base)
    claim = claim_of(data_of(call(cred, "GET", P_SETTING)))
    if claim["enabled"]:
        log("  每日积分已是显式领取模型（status=%s）：setting_info 触发实验已失效。" % claim["status"])
        log("  请改用 daily 检测 + 网页领取：%s" % CLAIM_PAGE_URL)
        return 0
    deadline = time.time() + wait
    while level == "missing" and time.time() < deadline:
        remain = deadline - time.time()
        log("  今日尚无发放行，%.0f 秒后重查（剩余 %.0f 秒）..." % (
            min(30.0, remain), remain))
        time.sleep(max(0.0, min(30.0, remain)))
        snap = snapshot(cred)
        base = classify(snap["balance"], snap["balance"],
                        latest_daily_grant(snap["bills"]), today)
        level, note = assess_baseline(base)

    triggered = False
    after = base
    if level in ("ideal", "missing"):
        result = run_before_after(cred, True)
        after = result["classification"]
        triggered = True
        if level == "missing":
            if after["granted_today"] and after["extended_to_7d"]:
                conclusion = (
                    "**`setting_info` 触发后，今日出现了延效 7 天的新发放行** —— "
                    "它同时完成当日发放与延效；每天带凭证调用一次即可留住 300 积分，无需真登录。")
            elif after["granted_today"]:
                conclusion = (
                    "**触发后今日出现新发放行，但仍是当日清零档** —— "
                    "`setting_info` 只负责发放，延效 7 天仍需真登录"
                    "（支持 dsh-raccoon-checkin 的结论）。")
            else:
                conclusion = (
                    "**触发后今日仍无发放行** —— `setting_info` 不负责建行/发放，"
                    "需另找触发源；也可能是账单同步延迟，建议 10 分钟后 `probe` 复查。")
        elif after["extended_to_7d"] and not base["extended_to_7d"]:
            conclusion = (
                "**`setting_info` 把当日清零档改成了延效 7 天档** —— AIPunch 的结论成立。"
                "意味着每天带凭证触发一次该端点，就能把当日 300 积分留住 7 天，无需真登录。")
        elif not after["extended_to_7d"]:
            conclusion = (
                "**档位未变，仍是当日清零** —— 支持「只有真登录才更新 `last_login_at`」"
                "（dsh-raccoon-checkin 的结论）。也可能是账单同步延迟，"
                "建议 10 分钟后跑 `probe` 复查后再定论。")
        else:
            conclusion = "触发前后都已是延效档，本次无法归因，请换自然日重做。"
    else:
        conclusion = (
            "**今日 300 积分在实验开始前已延效 7 天**，服务端已认定当天登录过；"
            "为避免假阴性，本次**未触发** `setting_info`。"
            "换自然日、当日积分尚未延效时重跑即可。"
            "\n\n可核对 `created_at`：若它落在本次脚本运行时刻附近（而不是 00:00:00），"
            "说明「带凭证发只读 GET」本身就被服务端算作登录动作——这本身就是结论，"
            "意味着每天带 token 跑一次 `probe` 就能留住当日积分。")

    md = render_experiment(today, cred, level, note, base, after, triggered, conclusion)
    md_path = experiment_report_path(today, "md")
    json_path = experiment_report_path(today, "json")
    with open(md_path, "w", encoding="utf-8") as f:
        f.write(md)
    payload = {
        "date": today, "account": cred.label, "baseline_level": level,
        "baseline_note": note, "triggered": triggered,
        "baseline": base, "after": after, "conclusion": conclusion,
        "report_md": md_path, "report_json": json_path,
    }
    with open(json_path, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2, sort_keys=True)
    if as_json:
        log(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        log("\n" + md)
    log("报告：%s" % md_path)
    log("数据：%s" % json_path)
    return 0


def cmd_daily() -> int:
    """launchd 每日入口：只输出一行 JSON，不生成报告文件，绝不打印凭证明文。

    2026-12-09 起平台把每日积分改成「当天显式领取 + 阿里云滑块验证」，
    setting_info 的 GET 副作用不再发放。本入口分两条路径：
      - 显式领取灰度账号：claimable -> 系统通知 -> 人工过验证码；
        后续排程用账单核对是否真的到账（NEED_CLAIM / CLAIM_PENDING / ALREADY）。
      - 未灰度账号：保留旧 setting_info 触发 + 前后对照（CLAIMED / NO_GRANT）。
    结果码统一带 needs_attention 供只读巡检判读；ERROR 返回 1，其余返回 0。
    """
    today = beijing_today()
    detail: Dict[str, Any] = {}
    try:
        cred = require_one()
        exp = jwt_exp(cred.token)
        days_left = (exp - int(time.time())) / 86400.0 if exp else None
        snap = snapshot(cred)
        base = classify(snap["balance"], snap["balance"],
                        latest_daily_grant(snap["bills"]), today)
        setting = data_of(call(cred, "GET", P_SETTING))
        claim = claim_of(setting)
        mode = decide_claim(claim, base["granted_today"])
        level, note = assess_baseline(base)
        triggered = False
        after = base
        if mode == "legacy" and level in ("missing", "ideal"):
            call(cred, "GET", P_SETTING)
            triggered = True
            delay = int(os.environ.get("RACCOON_RECHECK_DELAY_MS", "3000"))
            if delay > 0:
                time.sleep(delay / 1000.0)
            later = snapshot(cred)
            after = classify(base["balance_before"], later["balance"],
                             latest_daily_grant(later["bills"]), today)
        detail = {
            "baseline_level": level,
            "mode": mode,
            "claim_enabled": claim["enabled"],
            "claim_status": claim["status"],
            "triggered": triggered,
            "balance": after["balance_after"],
            "granted_today": after["granted_today"],
            "valid_span_seconds": after["valid_span_seconds"],
            "expire_at": after["expire_at"],
            "token_days_left": round(days_left, 1) if days_left is not None else None,
        }
        if days_left is not None and days_left < 7:
            result = "NEED_RELOGIN"
            report = "凭证剩余 %.1f 天，到期需在本机跑 login 重新授权" % days_left
            needs_attention = True
        elif mode == "need_claim":
            wk_state = ""
            if not wk_attempted_today(today):
                mark_wk_attempted(today)
                wk = wkclaim_try()
                wk_state = str(wk.get("state") or "")
                detail["wkclaim_state"] = wk_state
                detail["wkclaim_msg"] = wk.get("msg") or ""
                if wk_state == "granted":
                    later = snapshot(cred)
                    after = classify(base["balance_before"], later["balance"],
                                     latest_daily_grant(later["bills"]), today)
                    detail["balance"] = after["balance_after"]
                    detail["granted_today"] = after["granted_today"]
                    detail["valid_span_seconds"] = after["valid_span_seconds"]
                    detail["expire_at"] = after["expire_at"]
            if detail.get("granted_today"):
                result = "CLAIMED"
                report = "已自动领取并核对到账：+300 积分，有效期延至 %s" % after["expire_at"]
                needs_attention = False
            else:
                due, new_notice = notice_due(load_notice_state(), today, beijing_hour())
                notified = False
                if due:
                    notified = notify_macos(
                        "小浣熊 · 今日 300 积分待领取",
                        "请在 24:00 前打开积分页领取（需要拖一下安全验证滑块）")
                    merged = dict(load_notice_state())
                    merged.update(new_notice)
                    save_notice_state(merged)
                detail["notified"] = notified
                result = "NEED_CLAIM"
                report = ("每日积分已改为当天手动领取（含安全验证），今日 %s 分待领；"
                          "请在 24:00 前打开 %s 领取%s" % (
                              claim.get("points") or 300,
                              CLAIM_PAGE_URL,
                              "（已发送系统通知）" if notified else ""))
                needs_attention = True
        elif mode == "pending":
            result = "CLAIM_PENDING"
            report = "服务端显示今日积分已领取，账单尚未同步；下次排程自动复查"
            needs_attention = False
        elif mode == "already":
            result = "ALREADY"
            report = "今日 300 积分已到账，无需领取"
            needs_attention = False
        elif mode == "unknown":
            result = "CLAIM_UNKNOWN"
            report = "每日积分领取状态未知（status=%r），请打开 %s 人工确认" % (
                claim.get("status"), CLAIM_PAGE_URL)
            needs_attention = True
        elif level == "polluted":
            result = "ALREADY"
            report = "今日 300 积分已发放并延效 7 天，无需触发"
            needs_attention = False
        elif after["granted_today"] and after["extended_to_7d"]:
            result = "CLAIMED"
            report = "已触发并核对到账：+300 积分，有效期延至 %s" % after["expire_at"]
            needs_attention = False
        elif after["granted_today"]:
            result = "CLAIMED_NO_EXTEND"
            report = "今日已发放但仍当日清零档，需人工核实（或账单延迟）"
            needs_attention = True
        else:
            result = "NO_GRANT"
            report = "触发后今日仍无发放行，可能是账单同步延迟，稍后复查"
            needs_attention = True
    except (Exception, SystemExit) as e:  # launchd 入口必须兜住所有异常
        result = "ERROR"
        # 压缩成单行：launchd 日志按行判读，多行帮助文本会破坏格式
        report = " ".join((str(e) or "缺少凭证或执行异常").split())[:200]
        needs_attention = True
        print("raccoon-daily error: %s" % report, file=sys.stderr)
    payload = {
        "result": result,
        "report": report,
        "needs_attention": needs_attention,
        "date": today,
    }
    payload.update(detail)
    log(json.dumps(payload, ensure_ascii=False, separators=(",", ":")))
    return 1 if result == "ERROR" else 0


def cmd_rewards(yes: bool) -> int:
    if not yes:
        raise SystemExit(
            "这会真的领取桌面端 + 手机端各 3000 积分（一次性、不可撤销）。\n"
            "确认请加 --yes。建议先在 probe 里看账单是否已有这两笔。"
        )
    cred = require_one()
    log("补领一次性登录奖励：%s" % cred.summary())
    out = {}
    for name, path, platform, version in (
        ("desktop", P_DESKTOP_GRANT, "desktop-windows", CLIENT_HEADERS["X-Client-Version"]),
        ("mobile", P_MOBILE_GRANT, "app-android", "v1.0.3"),
    ):
        try:
            payload = call(
                cred, "POST", path, body={},
                extra_headers={"X-Client-Platform": platform, "X-Client-Version": version},
            )
            out[name] = data_of(payload)
            log("  %s: %s" % (name, json.dumps(out[name], ensure_ascii=False)))
        except ApiError as e:
            out[name] = {"error": str(e)}
            log("  %s 失败：%s" % (name, e))
    log("\n  granted:false 表示这条已领过或账号不参与，重试不会变。")
    return 0


# --------------------------------------------------------------------------
# 取凭证：不依赖桌面客户端，三条登录链路（协议来源见文件末尾）
# --------------------------------------------------------------------------
def public_json(method: str, path: str, body: Dict[str, Any]) -> Dict[str, Any]:
    """登录链路请求：不带 Bearer，只带客户端标识头。"""
    dummy = Credential("login", "")
    return http_json(
        method, path, dummy, body=body, client_headers=False,
        extra_headers=LOGIN_HEADERS, auth=False,
    )[1]


def first_text(*values: Any) -> str:
    for value in values:
        if isinstance(value, str) and value.strip():
            return value.strip().replace("Bearer ", "")
    return ""


def exchange_authorization_code(code: str) -> Tuple[str, str]:
    try:
        payload = public_json("POST", P_CODE_EXCHANGE, {"authorization_code": code})
    except ApiError as e:
        if e.code == 200035:
            raise ApiError("授权码已失效或重复使用，请重新发起登录")
        raise
    data = data_of(payload)
    token = first_text(data.get("access_token"), data.get("accessToken"))
    if not token:
        raise ApiError("换取登录态成功但响应缺少 access_token")
    return token, first_text(data.get("refresh_token"), data.get("refreshToken"))


def state_matches(expected: str, actual: str) -> bool:
    """先比长度再恒定时间比较，避免长度不等时抛异常。"""
    return len(expected) == len(actual) and hmac.compare_digest(expected, actual)


class _CallbackHandler(http.server.BaseHTTPRequestHandler):
    def do_GET(self) -> None:  # noqa: N802
        self.server.callback_query = urllib.parse.parse_qs(  # type: ignore[attr-defined]
            urllib.parse.urlsplit(self.path).query)
        self.server.callback_event.set()  # type: ignore[attr-defined]
        body = (
            "<html><meta charset='utf-8'><body style='font-family:sans-serif'>"
            "<h3>登录完成</h3><p>可以关闭这个页面，回到终端继续。</p>"
            "</body></html>"
        ).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args: Any) -> None:
        pass


def login_loopback() -> Tuple[str, str]:
    """RFC 8252 本机回环：只绑 127.0.0.1，端口交给系统分配。"""
    state = os.urandom(32).hex()
    server = http.server.HTTPServer(("127.0.0.1", 0), _CallbackHandler)
    server.callback_event = threading.Event()  # type: ignore[attr-defined]
    server.callback_query = {}  # type: ignore[attr-defined]
    port = server.server_address[1]
    params = {
        "login_source": "desktop",
        "appname": "商汤小浣熊客户端",
        "desktop_callback": "loopback",
        "state": state,
        "redirect": "http://127.0.0.1:%d/auth/callback" % port,
    }
    url = ORIGIN + "/authorize?" + urllib.parse.urlencode(params)
    thread = threading.Thread(
        target=server.serve_forever, kwargs={"poll_interval": 0.2}, daemon=True)
    thread.start()
    log("\n  浏览器会自动打开登录页。若没弹出，手动复制这个地址：")
    log("  " + url)
    log("  等待回调（最多 5 分钟），本机仅监听 127.0.0.1:%d ..." % port)
    try:
        webbrowser.open(url)
    except Exception:
        pass
    try:
        if not server.callback_event.wait(LOGIN_TIMEOUT_SECONDS):  # type: ignore[attr-defined]
            raise ApiError("等待登录回调超时，请重新运行 login")
        query = server.callback_query  # type: ignore[attr-defined]
        code = first_text(*(query.get("code") or []))
        back_state = first_text(*(query.get("state") or []))
        if not code:
            raise ApiError(
                "回调里没有 code —— 常见原因是漏了 desktop_callback=loopback，"
                "可改用 login --paste 走旧版网页授权"
            )
        if not state_matches(state, back_state):
            raise ApiError("回调 state 不匹配，已拒绝（防 CSRF），请重新发起登录")
        return exchange_authorization_code(code)
    finally:
        server.shutdown()
        server.server_close()


def login_paste() -> Tuple[str, str]:
    """旧版网页授权：浏览器跳自定义协议，用户复制地址栏完整 URL 粘回来。"""
    state = uuid.uuid4().hex
    params = {
        "login_source": "desktop",
        "appname": "办公小浣熊客户端",
        "state": state,
    }
    url = ORIGIN + "/code/authorize?" + urllib.parse.urlencode(params)
    log("\n  请在浏览器打开下面地址并登录：")
    log("  " + url)
    try:
        webbrowser.open(url)
    except Exception:
        pass
    log("  登录后会跳到 office-raccoon://auth/callback?... 浏览器打不开协议时，")
    log("  直接复制地址栏里的完整地址粘回来即可。")
    try:
        raw = input("\n  请粘贴完整回调地址：").strip()
    except EOFError:
        raise ApiError("没有读到回调地址；非交互终端请改用 login（回环模式）")
    parsed = urllib.parse.urlsplit(raw)
    if (parsed.scheme != "office-raccoon" or (parsed.hostname or "").lower() != "auth"
            or parsed.path != "/callback"):
        raise ApiError("回调地址格式不对，应为 office-raccoon://auth/callback?code=...&state=...")
    query = urllib.parse.parse_qs(parsed.query)
    code = first_text(*(query.get("code") or []))
    back_state = first_text(*(query.get("state") or []))
    if not code:
        raise ApiError("回调地址里没有 code")
    if not state_matches(state, back_state):
        raise ApiError("回调 state 不匹配，已拒绝，请重新发起登录")
    return exchange_authorization_code(code)


def login_qr() -> Tuple[str, str]:
    """微信扫码：轮询二维码状态。没有 qrcode 库时可直接把链接发到微信里点开。"""
    qr_code = uuid.uuid4().hex
    url = ORIGIN + "/login/mp?" + urllib.parse.urlencode(
        {"code": qr_code, "appname": "商汤小浣熊官网"})
    log("\n  用微信扫一扫，或把下面链接发到微信里点开（等价，无需二维码工具）：")
    try:
        import qrcode
        qr = qrcode.QRCode(border=1)
        qr.add_data(url)
        qr.make(fit=True)
        qr.print_ascii(invert=True)
    except Exception:
        log("  （未安装 qrcode，跳过终端二维码；pip3 install qrcode 可显示）")
    log("  " + url)
    deadline = time.time() + LOGIN_TIMEOUT_SECONDS
    confirmed = False
    while time.time() < deadline:
        try:
            data = data_of(public_json("POST", P_QR_LOGIN, {"qrcode_code": qr_code}))
        except ApiError:
            data = {}
        status = str(data.get("status") or "")
        token = first_text(data.get("access_token"))
        if status == "success" and token:
            return token, first_text(data.get("refresh_token"))
        if status == "canceled":
            qr_code = uuid.uuid4().hex
            url = ORIGIN + "/login/mp?" + urllib.parse.urlencode(
                {"code": qr_code, "appname": "商汤小浣熊官网"})
            confirmed = False
            log("  二维码已过期，请重新打开：" + url)
        elif status == "logging" and not confirmed:
            confirmed = True
            log("  已扫码，请在微信里确认")
        time.sleep(POLL_INTERVAL_SECONDS)
    raise ApiError("登录超时（5 分钟），请重新运行 login --qr")


def persist_login(token: str, refresh: str, show: bool) -> None:
    # 立刻原子落盘，后续命令自动读取，无需再 export
    save_state({"access_token": token, "refresh_token": refresh})
    log("\n  登录成功，凭证已原子落盘：%s（权限 0600，备份 .bak）" % STATE_PATH)
    log("  access_token : %s" % mask(token))
    log("  refresh_token: %s" % mask(refresh))
    log("  凭证寿命：%s" % describe_expiry(token))
    cred = Credential("账号1", token, refresh)
    try:
        balance = available_points(call(cred, "GET", P_BALANCE))
        log("  校验通过：当前余额 %s（用只读 balance 校验，不会触发当天发放）" % balance)
    except ApiError as e:
        log("  校验余额失败：%s（凭证已保存，可稍后跑 probe 复查）" % e)
    if show:
        log("\n  如需在其他终端复用，可粘贴：")
        log('  export RACCOON_TOKEN="%s"' % token)
        if refresh:
            log('  export RACCOON_REFRESH_TOKEN="%s"' % refresh)
    log("\n  下一步：python3 raccoon_checkin_probe.py probe")


def cmd_login(qr: bool, paste: bool, show: bool) -> int:
    if qr and paste:
        raise SystemExit("--qr 与 --paste 只能选一个")
    log("取凭证（无需安装小浣熊桌面客户端）：%s" % (
        "微信扫码" if qr else "粘贴回调" if paste else "浏览器回环自动回调"))
    if qr:
        token, refresh = login_qr()
    elif paste:
        token, refresh = login_paste()
    else:
        try:
            token, refresh = login_loopback()
        except ApiError as e:
            log("\n  回环模式失败：%s" % e)
            log("  自动降级到旧版网页授权（需要你粘贴一次回调地址）...")
            token, refresh = login_paste()
    persist_login(token, refresh, show)
    return 0


def cmd_token(show: bool) -> int:
    path, data = load_local_auth()
    if not path:
        log("未在常见路径找到桌面客户端 auth.json（本机可能没装/没登录过客户端）。")
        log("  已探测：")
        for p in AUTH_FILE_CANDIDATES:
            log("    " + p)
        log("  这不影响测试 —— 本脚本自带登录，不需要安装桌面客户端：")
        log("    python3 raccoon_checkin_probe.py login           # 浏览器回环自动回调，推荐")
        log("    python3 raccoon_checkin_probe.py login --qr      # 微信扫码")
        log("    python3 raccoon_checkin_probe.py login --paste   # 粘贴回调地址")
        log("  也可以在浏览器登录后从 DevTools 里取 Bearer token，直接 export RACCOON_TOKEN。")
        return 1
    token, refresh = auth_fields(data)
    log("找到登录态文件：%s" % path)
    log("  access_token : %s" % mask(token))
    log("  refresh_token: %s" % mask(refresh))
    log("  字段列表：%s" % ", ".join(sorted(data.keys())))
    if token:
        log("  凭证寿命：%s" % describe_expiry(token))
    if not token:
        log("  该文件里没有可识别的 access_token 字段，请把结构贴给我再适配。")
        return 1
    if show:
        log("\n可直接粘贴到终端：")
        log('  export RACCOON_TOKEN="%s"' % token)
        if refresh:
            log('  export RACCOON_REFRESH_TOKEN="%s"' % refresh)
        log("  python3 raccoon_checkin_probe.py probe")
    else:
        log("\n  加 --show 可打印 export 命令（明文，仅在你自己的终端执行）。")
    return 0


def cmd_selftest() -> int:
    log("离线自测（不发任何网络请求）")
    # 固定为 2026-11-06：这样 c4 里的 11-05 才是真正的「昨天」，
    # 复现线上那次「拿昨天延效档误判今天」的场景。
    today = "2026-11-06"
    def bill(created: str, grant: str, expire: str, points: int = 300) -> Dict[str, Any]:
        return {"biz_type": "daily_grant", "created_at": created,
                "grant_at": grant, "expire_at": expire, "points": points}
    day = bill(
        today + "T00:00:00+08:00", today + "T00:00:00+08:00", today + "T23:59:59+08:00")
    week = bill(
        today + "T00:01:00+08:00", today + "T00:00:00+08:00", "2026-11-12T23:59:59+08:00")
    c1 = classify(1000.0, 1300.0, week, today)
    assert c1["granted_today"] is True, c1
    assert c1["extended_to_7d"] is True, c1
    assert c1["balance_delta"] == 300.0, c1
    assert c1["created_at"] == week["created_at"], c1
    c2 = classify(1000.0, 1000.0, day, today)
    assert c2["extended_to_7d"] is False, c2
    assert c2["verdict"] == "仍当日清零", c2
    c3 = classify(1000.0, 1000.0, None, today)
    assert c3["granted_today"] is False, c3
    assert c3["valid_span_seconds"] is None, c3
    assert assess_baseline(c1)[0] == "polluted", "已延效必须判为污染"
    assert assess_baseline(c2)[0] == "ideal", "已发放未延效是最理想基线"
    assert assess_baseline(c3)[0] == "missing"
    # 2026-11-06 线上踩过的回归：最新一条是「昨天」的 7 天档，今天尚无发放行。
    # 绝不能拿昨天的档位把今天判成 polluted，否则等待与触发都会被错误跳过。
    yesterday_extended = {
        "biz_type": "daily_grant",
        "created_at": "2026-11-05T13:06:45+08:00",
        "grant_at": "2026-11-05T00:00:00+08:00",
        "expire_at": "2026-11-11T23:59:59+08:00",
        "points": 300,
    }
    c4 = classify(1000.0, 1000.0, yesterday_extended, today)
    assert c4["granted_today"] is False, c4
    assert c4["latest_extended"] is True, c4
    assert c4["extended_to_7d"] is False, c4
    assert assess_baseline(c4)[0] == "missing", c4
    assert "今日无发放行" in c4["verdict"], c4
    envelope = {"code": 0, "data": {"items": [day, {"biz_type": "reward_grant"}, week]}}
    assert len(items_of(envelope)) == 3
    assert latest_daily_grant(envelope)["expire_at"] == week["expire_at"]
    assert available_points({"code": 0, "data": {"available_points": 1234}}) == 1234.0
    assert beijing_today() == (datetime.now(timezone.utc) + timedelta(hours=8)).strftime("%Y-%m-%d")
    # 2026-12-09 显式领取模型：状态 -> 动作，以及通知节流
    c_claim = claim_of({"daily_point_claim": {
        "enabled": True, "status": "claimable", "points": 300,
        "business_date_timestamp": 1797004800000}})
    assert c_claim["present"] and c_claim["enabled"], c_claim
    assert c_claim["business_date"] == "2026-12-12", c_claim
    assert decide_claim(c_claim, False) == "need_claim"
    assert decide_claim(c_claim, True) == "already"
    assert decide_claim(claim_of({"daily_point_claim": {
        "enabled": True, "status": "claimed"}}), False) == "pending"
    assert decide_claim(claim_of({"daily_point_claim": {
        "enabled": True, "status": "weird"}}), False) == "unknown"
    assert decide_claim(claim_of({}), False) == "legacy"
    assert claim_of({})["present"] is False
    notice = {}
    due, notice = notice_due(notice, today, 10)
    assert due and notice["count"] == 1, notice
    due, notice = notice_due(notice, today, 14)
    assert not due, notice
    due, notice = notice_due(notice, today, 22)
    assert due and notice["count"] == 2, notice
    due, notice = notice_due(notice, today, 23)
    assert not due, notice
    due, notice = notice_due(notice, "2026-11-07", 10)
    assert due and notice["count"] == 1, notice
    # WKWebView 自动尝试：每天只试一次；用临时通知状态文件验证，不碰真实文件
    import tempfile as _tf
    _old_notice_path = globals()["NOTICE_STATE_PATH"]
    _tmpdir = _tf.mkdtemp()
    globals()["NOTICE_STATE_PATH"] = os.path.join(_tmpdir, ".notice.json")
    try:
        assert not wk_attempted_today(today)
        mark_wk_attempted(today)
        assert wk_attempted_today(today)
        assert not wk_attempted_today("2026-11-07")
    finally:
        globals()["NOTICE_STATE_PATH"] = _old_notice_path
    log("  11/11 判定用例通过：发放入账、延效档位、当日清零、空账单、")
    log("  基线污染/理想/无行三态 + 昨日延效档回归、v2 income 解析、余额提取、UTC+8 切日")
    log("  12/09 领取模型用例通过：claimable/claimed/unknown/legacy 四态 + 每日两次通知节流")
    log("  注意：本自测不覆盖真实接口，凭证与网络请用 probe 验证。")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="小浣熊每日签到对照实验工具")
    parser.add_argument("command", choices=[
        "login", "token", "selftest", "probe", "checkin", "compare",
        "idempotent", "experiment", "daily", "rewards"])
    parser.add_argument("--json", action="store_true", help="机器可读输出")
    parser.add_argument("--yes", action="store_true", help="确认执行不可逆的一次性奖励领取")
    parser.add_argument("--show", action="store_true", help="打印明文 export 行")
    parser.add_argument("--qr", action="store_true", help="login 用微信扫码方式")
    parser.add_argument("--paste", action="store_true", help="login 用粘贴回调地址方式")
    parser.add_argument("--force", action="store_true", help="checkin 忽略「今日已延效」的污染护栏")
    args = parser.parse_args()
    try:
        if args.command == "login":
            return cmd_login(args.qr, args.paste, args.show)
        if args.command == "token":
            return cmd_token(args.show)
        if args.command == "selftest":
            return cmd_selftest()
        if args.command == "probe":
            return cmd_probe(args.json)
        if args.command == "checkin":
            return cmd_checkin(args.json, args.force)
        if args.command == "compare":
            return cmd_compare(args.json)
        if args.command == "idempotent":
            return cmd_idempotent(args.json)
        if args.command == "experiment":
            return cmd_experiment(args.json)
        if args.command == "daily":
            return cmd_daily()
        if args.command == "rewards":
            return cmd_rewards(args.yes)
    except ApiError as e:
        log("接口失败：%s" % e)
        log("提示：401/200003 需要有效凭证；不要用 POST 去探测端点是否存在。")
        return 2
    except KeyboardInterrupt:
        log("\n已中断")
        return 130
    return 0


# --------------------------------------------------------------------------
# 协议来源与许可证
# --------------------------------------------------------------------------
# 本文件是独立的标准库实现，未复制下列项目的代码；只引用其公开的协议事实，
# 并在此保留来源与许可证说明：
#   - L0NE-6/Raccoon-Daily (MIT)：微信扫码登录、旧版网页授权、refresh 轮换落盘
#   - a1141171521/dsh-multi-agent-gateway / docs/RACCOON-API.md：
#     回环授权码登录、端点表、错误码、客户端标识头结论
#   - Ckarefulon/dsh-raccoon-checkin (MIT)：setting_info 触发、v2 income 账单
#   - clzwqoii/aipunch (MIT)：expire_at - grant_at 有效期档位判据
# 仅用于自己账号的只读核对与对照实验，请遵守商汤小浣熊服务条款。
# --------------------------------------------------------------------------

if __name__ == "__main__":
    sys.exit(main())
