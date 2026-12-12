#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""ima「每日登录福利」· 协议与凭证公共层。

只依赖 Python 标准库（3.8+），不引入第三方包。

接口行为参考（2026-11-11 核实）：
  - https://github.com/LeapYa/ima-qiandao
  - https://github.com/xxy9468615/cat_checkin （scripts/ima.py）
两者均未附开源许可证；本项目只参考公开协议事实与已知坑，
代码为独立实现，未复制其源码。
"""
import hashlib
import json
import os
import re
import shutil
import tempfile
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

BASE_URL = "https://ima.qq.com"
REFRESH_URL = BASE_URL + "/cgi-bin/auth_login/refresh"
LOGIN_URL = BASE_URL + "/cgi-bin/auth_login/login"
ACTIVITY_INFO_URL = BASE_URL + "/cgi-bin/daily_login_activity/get_activity_info"
CHECK_IN_URL = BASE_URL + "/cgi-bin/daily_login_activity/check_in"
CHECKIN_PAGE = BASE_URL + "/copilot-token-daily-checkin/pc"

# 中国无夏令时，固定 UTC+8，避免 CI 容器/机器时区影响时间显示。
CST = timezone(timedelta(hours=8))

# 对齐 ima 内置浏览器 H5 签到页的请求头形态（社区 HAR 抓包结论）。
# 服务端不严格校验，但缺少 Origin/Referer 时更容易撞上网关拦截页。
BASE_HEADERS = {
    "Accept": "application/json",
    "Content-Type": "application/json",
    "Origin": BASE_URL,
    "Referer": CHECKIN_PAGE,
    "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                  "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0 Safari/537.36",
    "from_browser_ima": "1",
    "extension_version": "5.17.2",
}

CHECKIN_DAILY = 1
CHECKIN_WEEKLY_BONUS = 2

STATUS_CLAIMED = 2
STATUS_AVAILABLE = 3
STATUS_LOCKED = 4
STATUS_TEXT = {0: "未知", 1: "已过期", 2: "已领取", 3: "可领取", 4: "未解锁"}

CODE_OK = 0
CODE_NOT_FULL_WEEK = 1001
CODE_ALREADY_CHECKED_IN = 1002
CODE_TRANSIENT = -1  # 限流 / 网络异常归一化码

REQUIRED_FIELDS = ("ima_uid", "uid_type", "ima_guid", "refresh_token")
HERE = Path(__file__).resolve().parent
CRED_FILE = Path(os.environ.get("IMA_CRED_FILE") or (HERE / "credentials.json"))
STATE_FILE = Path(os.environ.get("IMA_STATE_FILE") or (HERE / ".ima_state.json"))


def now_cst():
    return datetime.now(CST)


def stamp():
    return now_cst().strftime("%Y-%m-%d %H:%M:%S")


def today_cst():
    return now_cst().strftime("%Y-%m-%d")


def _to_int32(value):
    value &= 0xFFFFFFFF
    return value - 0x100000000 if value >= 0x80000000 else value


def bkn(token):
    """页面 JS 的 djb2 变体，输出 x-ima-bkn 头。"""
    result = 5381
    for ch in token:
        result += _to_int32(_to_int32(result) << 5) + ord(ch)
    return _to_int32(result) & 0x7FFFFFFF


def redact(text, limit=None):
    """脱敏后才允许进日志：抹掉 token/cookie 形态、手机号、邮箱。

    服务端 msg 有时回显请求上下文；signin.log 与 launchd 日志都是明文文件，
    不能让凭据片段落盘。
    """
    if not isinstance(text, str):
        text = str(text)
    text = re.sub(
        r"(IMA-[A-Z-]+|(?:refresh_?token|token|code|cookie))\s*[=:]\s*[^\s;,\"']+",
        r"\1=<redacted>", text, flags=re.IGNORECASE)
    text = re.sub(r"(?<!\d)\d{11}(?!\d)", "<phone>", text)
    text = re.sub(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}", "<email>", text)
    if limit:
        text = text[:limit]
    return text


def post_json(url, body, headers, timeout=20):
    """POST 并永远返回 dict，不把异常抛给调用方。

    服务端被连续拒绝后会回 HTTP 403 + 空 body；这类响应必须可接住，
    否则一次「试领失败」就会打断整个签到流程。所有 msg 出栈前先脱敏。
    """
    payload = json.dumps(body).encode("utf-8")
    req = urllib.request.Request(url, data=payload, headers=headers, method="POST")
    status, raw = 0, ""
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            status, raw = resp.status, resp.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as exc:
        status, raw = exc.code, exc.read().decode("utf-8", "replace")
    except urllib.error.URLError as exc:
        return {"code": CODE_TRANSIENT, "msg": "网络错误: %s" % redact(exc.reason, 200)}
    except OSError as exc:
        return {"code": CODE_TRANSIENT, "msg": "请求失败: %s" % redact(exc, 200)}

    if not raw.strip():
        return {"code": CODE_TRANSIENT,
                "msg": "HTTP %s 空响应（可能被限流）" % status,
                "http_status": status}
    try:
        data = json.loads(raw)
    except ValueError:
        return {"code": CODE_TRANSIENT,
                "msg": "HTTP %s 非 JSON 响应: %s" % (status, redact(raw, 160)),
                "http_status": status}
    if not isinstance(data, dict):
        return {"code": CODE_TRANSIENT,
                "msg": "响应格式异常: %s" % type(data).__name__,
                "http_status": status}
    data.setdefault("http_status", status)
    if isinstance(data.get("msg"), str) and data["msg"]:
        data["msg"] = redact(data["msg"], 300)
    return data


def build_cookie(cred, token):
    return "; ".join([
        "IMA-UID=%s" % cred["ima_uid"],
        "IMA-TOKEN=%s" % token,
        "IMA-REFRESH-TOKEN=%s" % cred["refresh_token"],
        "UID-TYPE=%s" % cred["uid_type"],
        "IMA-GUID=%s" % cred["ima_guid"],
        "PLATFORM=H5",
    ])


def auth_headers(cookie, token=None):
    headers = dict(BASE_HEADERS)
    headers["x-ima-cookie"] = cookie
    if token:
        headers["x-ima-bkn"] = str(bkn(token))
    return headers


def _atomic_write_json(path, obj):
    """同目录临时文件 + fsync + os.replace，任何中断都不留半截文件。"""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        shutil.copy2(path, path.with_suffix(".json.bak"))
    fd, tmp = tempfile.mkstemp(prefix=".ima-", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fp:
            json.dump(obj, fp, ensure_ascii=False, indent=2)
            fp.flush()
            os.fsync(fp.fileno())
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)
    return path


def load_credentials(path=None):
    path = Path(path or CRED_FILE)
    if not path.exists():
        raise FileNotFoundError("找不到凭证文件 %s" % path)
    with open(path, "r", encoding="utf-8") as fp:
        cred = json.load(fp)
    missing = [k for k in REQUIRED_FIELDS if not cred.get(k)]
    if missing:
        raise ValueError("凭证缺少字段: %s" % ", ".join(missing))
    return cred


def save_credentials(cred, path=None):
    """原子落盘 + 保留 .bak + 权限 600。

    轮换型 refreshToken 的铁律：刷新响应必须第一时间写回，且不能写一半。
    """
    return _atomic_write_json(Path(path or CRED_FILE), cred)


def fingerprint(cred):
    """账号身份指纹。刻意不含 refresh_token——轮换时不能误判成「换了账号」。"""
    raw = "%s|%s" % (cred.get("ima_uid", ""), cred.get("ima_guid", ""))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:12]


def load_state(path=None):
    """本地运行状态；文件损坏或不存在都返回空字典，绝不影响签到。"""
    path = Path(path or STATE_FILE)
    if not path.exists():
        return {}
    try:
        with open(path, "r", encoding="utf-8") as fp:
            data = json.load(fp)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def save_state(state, path=None):
    return _atomic_write_json(Path(path or STATE_FILE), state)


def extract_refresh_expiry(data):
    """从 refresh 响应里防御性提取凭据过期时间（epoch 秒；无证据返回 0）。

    客户端会展示 refreshTokenExpiredTime，但字段命名未定，扫描常见
    epoch 字段并按秒/毫秒自动判别，取最大的未来值作为硬证据。
    """
    best, now = 0, time.time()
    for key in ("expire_time", "expireTime", "expired_time", "expiredTime",
                "tokenExpiredTime", "refreshTokenExpiredTime", "expire_at", "expireAt"):
        value = data.get(key)
        if isinstance(value, dict):
            value = value.get("refreshToken") or value.get("token") or ""
        try:
            ts = float(str(value).strip())
        except (TypeError, ValueError):
            continue
        if ts > 1e12:  # 毫秒归一化
            ts /= 1000.0
        if ts > now and ts > best:
            best = int(ts)
    return best


def refresh_access_token(cred, path=None):
    """用长期凭证换 2 小时 token。只打这一个确定端点，绝不做候选扫描。

    若响应带回新的 refreshToken，立刻原子写回磁盘（上游实现未做这一步）。
    返回 (token, cred, refresh_expiry)；凭证失效抛 AuthExpired。
    """
    device_cookie = "IMA-GUID=%s; PLATFORM=H5" % cred["ima_guid"]
    body = {
        "userId": cred["ima_uid"],
        "refreshToken": cred["refresh_token"],
        "tokenType": -1,
    }
    data = post_json(REFRESH_URL, body, auth_headers(device_cookie))
    token = data.get("token")
    if data.get("code") != CODE_OK or not token:
        raise AuthExpired("刷新登录失败 code=%s msg=%s" % (data.get("code"), data.get("msg")))

    rotated = data.get("refreshToken") or data.get("refresh_token")
    if rotated and rotated != cred.get("refresh_token"):
        cred = dict(cred)
        cred["refresh_token"] = rotated
        cred["rotated_at"] = stamp()
        save_credentials(cred, path)
    return token, cred, extract_refresh_expiry(data)


class AuthExpiredError(RuntimeError):
    """refresh token 已失效，需要重新微信扫码授权。"""


AuthExpired = AuthExpiredError  # 兼容既有引用


def find_item(info, top):
    for item in info.get("infos") or []:
        if item.get("top") == top:
            return item
    return None


def reward_of(resp):
    if not isinstance(resp, dict):
        return None
    return resp.get("reward_received") or resp.get("rewardReceived")


def week_summary(info):
    marks = {1: "已过期", 2: "已领", 3: "可领", 4: "未解锁"}
    return "  ".join(
        "%s:%s" % (item.get("top") or "?", marks.get(item.get("status"), "?"))
        for item in info.get("infos") or []
    )
