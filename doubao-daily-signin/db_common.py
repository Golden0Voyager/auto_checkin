#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""豆包「天天领额度」· 协议与登录态公共层（macOS）。

设计要点
--------
1. 不需要抓包、不需要调试端口：登录态直接从豆包客户端（内嵌 Chromium）的
   Cookies 库里读，密钥在系统钥匙串 Doubao Browser Safe Storage。
2. 解密链路：PBKDF2-SHA1(口令, saltysalt, 1003 轮, 16 字节) → AES-128-CBC，
   IV 为 16 个空格；解出的明文**前 32 字节是应用层附加头，必须剥掉**。
   社区笔记（hiclaw168-163/auto-signin-kit）在 macOS 上判定「未破解」，
   卡的就是这一步。
3. 接口行为参考（2026-11-11 核实）：
     - https://github.com/aombom/doubao-qx           （无 LICENSE）
     - https://github.com/meliissy/doubao-daily-checkin （MIT）
   只参考公开协议事实，代码为独立实现，未复制其源码。

依赖：优先用 cryptography，其次 PyCryptodome，最后回落到系统 openssl CLI。
"""
import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request

# 豆包签到域名绝不能走代理（2026-11-27 用户实测：开系统代理就无法签到）。
# macOS 上 urllib 默认 opener 会读「系统代理」（getproxies_macosx_sysconf），
# 即使 launchd 环境里没有任何 *_proxy 环境变量也照样中招。
# 显式空 ProxyHandler 的 opener = 永远直连，post_json / get_json 统一走它。
_NO_PROXY_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))
from datetime import datetime, timedelta, timezone
from pathlib import Path

BASE = "https://www.doubao.com"
DETAIL_URL = BASE + "/alice/ug/campaign/v3/detail/"
CHECKIN_URL = BASE + "/alice/ug/campaign/landing/checkin"
REPORT_URL = BASE + "/alice/ug/campaign/landing/report"
CLAIM_URL = BASE + "/alice/ug/campaign/item/reward/claim/"
IDENTITY_URL = "https://accounts.doubao.com/passport/account/info/v2/"

AID = "497858"                       # 豆包网页版 aid
GROUP_CODE = "pc_incentive_task_mvp_v3"   # 活动组编码，同时作为签到 scene
SIGNIN_TASK_CODE = "daily_signin"
MILESTONE_KIND = "points_milestone"

# 任务状态：1 未达成 / 2 已达成可领取 / 3 已完成（含已领取）
STATUS_LOCKED = 1
STATUS_CLAIMABLE = 2
STATUS_DONE = 3
STATUS_TEXT = {0: "未知", 1: "未达成", 2: "可领取", 3: "已完成"}

CODE_OK = 0
CODE_TRANSIENT = -1          # 网络异常 / 空响应 / 非 JSON，归一化码
CODE_NO_SESSION = 2          # 会话无效（未登录或 Cookie 已过期）
CODE_LOGIN_EXPIRED = 710012001
AUTH_CODES = (CODE_NO_SESSION, CODE_LOGIN_EXPIRED)

# 服务端以 710010702 拒绝签到。2026-12-12 复核（对照 yuw868349-commits/doubao-checkin
# 与前端行为）：真实前端签到前先上报一次 click（/landing/report），缺了它
# checkin 可能直接被拒；且该码本身是平台侧灰度/风控的临时拒绝，不是永久下线——
# 同一请求在入口恢复后可成功（社区实测）。因此归类 SIGNIN_CLOSED：登录态正常、
# 等下趟重试，不当 ERROR 刷屏、也不当无活动静默放弃。
CODE_NO_ACTIVITY = 710010702
CODE_SIGNIN_CLOSED = CODE_NO_ACTIVITY

# 中国无夏令时，固定 UTC+8，避免机器时区影响「今天」的判定。
CST = timezone(timedelta(hours=8))

USER_AGENT = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
              "AppleWebKit/537.36 (KHTML, like Gecko) "
              "Chrome/147.0.7727.149 Safari/537.36")

BASE_HEADERS = {
    "Content-Type": "application/json",
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": "zh-CN,zh;q=0.9",
    "User-Agent": USER_AGENT,
    "Origin": BASE,
    "Referer": BASE + "/pc/agent-explore",
}

CLIENT_DIR = Path.home() / "Library" / "Application Support" / "Doubao"
KEYCHAIN_SERVICES = (
    "Doubao Browser Safe Storage",
    "Doubao Safe Storage",
    "Chromium Safe Storage",
)
PBKDF2_SALT = b"saltysalt"
PBKDF2_ITERATIONS = 1003
AES_KEY_LEN = 16            # AES-128
AES_IV = b" " * 16          # Chromium/macOS 约定的 16 个空格
APP_PREFIX_LEN = 32         # 豆包在明文前附加的 32 字节头
MAX_COOKIE_HEADER = 6000    # 防止请求头过长被网关拦

# 登录态关键 cookie，按重要性排序（顺序决定拼接优先级）
PRIORITY_COOKIES = (
    "sessionid", "sessionid_ss", "sid_guard", "sid_tt", "uid_tt", "uid_tt_ss",
    "passport_csrf_token", "passport_csrf_token_default", "d_ticket",
    "ttwid", "s_v_web_id", "odin_tt", "multi_sids", "msToken", "s_v_web_id_ss",
)
COOKIE_HOSTS = ("doubao.com", "bytedance.com", "byteimg.com")

HERE = Path(__file__).resolve().parent
STATE_FILE = Path(os.environ.get("DB_STATE_FILE") or (HERE / ".db_state.json"))


# ────────────────────────────── 时间 ──────────────────────────────
def now_cst():
    return datetime.now(CST)


def stamp():
    return now_cst().strftime("%Y-%m-%d %H:%M:%S")


def today_cst():
    return now_cst().strftime("%Y-%m-%d")


# ────────────────────────────── 脱敏 ──────────────────────────────
def redact(text, limit=None):
    """脱敏后才允许进日志：抹掉 cookie 值、十六进制会话串、手机号、邮箱。

    signin.log 与 launchd 日志都是明文文件，凭据片段绝不能落盘。
    """
    if not isinstance(text, str):
        text = str(text)
    text = re.sub(r"(?i)\b(sessionid|sid_tt|sid_guard|uid_tt|sid_ucp|d_ticket)=[^;\s\"']+",
                  r"\1=<redacted>", text)
    text = re.sub(r"(?i)\b(cookie|set-cookie)\s*[:=]\s*[^\n\"']+", r"\1=<redacted>", text)
    # 纯十六进制长串（sessionid 形态）
    text = re.sub(r"\b[0-9a-f]{24,}\b", "<hex>", text)
    text = re.sub(r"(?<!\d)\d{11}(?!\d)", "<phone>", text)
    text = re.sub(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}", "<email>", text)
    if limit:
        text = text[:limit]
    return text


# ────────────────────────────── 钥匙串与解密 ──────────────────────────────
class KeychainError(RuntimeError):
    """读不到钥匙串里的 Safe Storage 口令。"""


def client_running():
    """豆包客户端是否在跑。

    客户端运行时，最新会话可能只存在内存里，磁盘 Cookie 会滞后。
    登录态判定失败时用它给出更准确的提示，而不是让用户白重登。
    """
    for name in ("Doubao", "豆包"):
        try:
            proc = subprocess.run(["pgrep", "-x", name], capture_output=True, timeout=5)
        except (OSError, subprocess.SubprocessError):
            return None
        if proc.returncode == 0 and proc.stdout.strip():
            return True
    return False


def keychain_available(services=KEYCHAIN_SERVICES):
    """只查条目是否存在，不读取口令——避免每次 doctor 都弹钥匙串授权框。"""
    for svc in services:
        try:
            out = subprocess.run(
                ["security", "find-generic-password", "-s", svc],
                capture_output=True, timeout=10,
            )
        except (OSError, subprocess.SubprocessError):
            continue
        if out.returncode == 0:
            return svc
    return None


def keychain_secret(services=KEYCHAIN_SERVICES):
    """返回 (服务名, 口令字节)。读不到抛 KeychainError。

    第一次调用系统会弹「允许访问钥匙串」，选「始终允许」即可。
    """
    for svc in services:
        try:
            out = subprocess.run(
                ["security", "find-generic-password", "-s", svc, "-w"],
                capture_output=True, timeout=15,
            )
        except (OSError, subprocess.SubprocessError):
            continue
        secret = out.stdout.strip()
        if out.returncode == 0 and secret:
            return svc, secret
    raise KeychainError("读不到豆包 Safe Storage 口令（钥匙串未授权或条目不存在）")


def derive_key(password):
    """Chromium/macOS 的派生方式；服务端改了参数这里会解不出可读明文。"""
    return hashlib.pbkdf2_hmac("sha1", password, PBKDF2_SALT, PBKDF2_ITERATIONS, AES_KEY_LEN)


def _aes_cbc_decrypt_raw(data, key, iv):
    """AES-128-CBC 解密（不去填充）。三级降级：cryptography → PyCryptodome → openssl。"""
    try:
        from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
        dec = Cipher(algorithms.AES(key), modes.CBC(iv)).decryptor()
        return dec.update(data) + dec.finalize()
    except ImportError:
        pass
    try:
        from Crypto.Cipher import AES  # type: ignore
        return AES.new(key, AES.MODE_CBC, iv).decrypt(data)
    except ImportError:
        pass
    openssl = shutil.which("openssl") or "/usr/bin/openssl"
    proc = subprocess.run(
        [openssl, "enc", "-aes-128-cbc", "-d", "-nopad",
         "-K", key.hex(), "-iv", iv.hex()],
        input=data, capture_output=True, timeout=20,
    )
    if proc.returncode != 0:
        raise RuntimeError("openssl 解密失败: %s"
                           % proc.stderr.decode("utf-8", "ignore").strip()[:120])
    return proc.stdout


def strip_pkcs7(data):
    """校验并剥离 PKCS#7 填充；填充非法返回 None（说明密钥不对）。"""
    if not data:
        return None
    pad = data[-1]
    if 1 <= pad <= 16 and data[-pad:] == bytes([pad]) * pad:
        return data[:-pad]
    return None


def decrypt_cookie_value(blob, key):
    """解出一条 Chromium cookie 的明文，并剥掉豆包附加的 32 字节头。

    返回 str 或 None（None 表示解不开，调用方应跳过该条而不是猜）。
    """
    if not blob:
        return None
    if blob[:3] not in (b"v10", b"v11"):
        # 未加密（部分 Chromium 版本对非敏感 cookie 明文存 value 列）
        return blob.decode("utf-8", "ignore")
    raw = strip_pkcs7(_aes_cbc_decrypt_raw(blob[3:], key, AES_IV))
    if raw is None:
        return None
    if len(raw) > APP_PREFIX_LEN:
        raw = raw[APP_PREFIX_LEN:]
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return None


# ────────────────────────────── Cookie 库 ──────────────────────────────
def profile_dirs(base=None):
    """列出所有 profile 目录（含 Default / Profile N）。"""
    base = Path(base or CLIENT_DIR)
    if not base.is_dir():
        return []
    out = []
    for entry in sorted(base.iterdir()):
        if not entry.is_dir():
            continue
        if entry.name == "Default" or entry.name.startswith("Profile"):
            out.append(entry)
    # Default 优先，其余按名称排序，保证结果稳定
    out.sort(key=lambda p: (p.name != "Default", p.name))
    return out


def cookie_db_path(profile):
    """兼容新旧两种存放位置：<profile>/Cookies 与 <profile>/Network/Cookies。"""
    for rel in ("Cookies", "Network/Cookies"):
        cand = Path(profile) / rel
        if cand.is_file():
            return cand
    return None


def snapshot_cookie_db(db_path, dest_dir):
    """把 Cookie 库连同 WAL/journal 一起复制出来再读。

    直接打开客户端正在写的库可能读到半截事务，也可能被文件锁拒绝；
    复制 + 只读连接是唯一稳妥的做法。
    """
    dest_dir = Path(dest_dir)
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest = dest_dir / "Cookies"
    shutil.copy2(db_path, dest)
    for suffix in ("-wal", "-shm", "-journal"):
        side = Path(str(db_path) + suffix)
        if side.exists():
            try:
                shutil.copy2(side, Path(str(dest) + suffix))
            except OSError:
                pass
    return dest


def _parse_expires(value):
    """Chromium 的 expires_utc 是「1601 年起的微秒」；0 表示会话 cookie。"""
    try:
        ts = int(value or 0)
    except (TypeError, ValueError):
        return 0
    if ts <= 0:
        return 0
    return int(ts / 1_000_000 - 11644473600)


def read_cookies(db_snapshot, key, now=None):
    """读出一个 Cookie 库里的豆包相关 cookie，返回 {name: value}。

    同名 cookie 可能跨多个 host 存在，取 host 更具体、未过期且更新的那条。
    """
    import sqlite3

    now = time.time() if now is None else now
    con = sqlite3.connect("file:%s?mode=ro" % db_snapshot, uri=True)
    try:
        rows = con.execute(
            "SELECT name, host_key, encrypted_value, value, expires_utc, "
            "       last_access_utc, is_secure "
            "FROM cookies"
        ).fetchall()
    finally:
        con.close()

    best = {}
    for name, host, enc, plain, expires, last_access, _secure in rows:
        if not name:
            continue
        host = (host or "").lstrip(".").lower()
        if not any(host == h or host.endswith("." + h) for h in COOKIE_HOSTS):
            continue
        exp = _parse_expires(expires)
        if exp and exp < now:
            continue
        value = decrypt_cookie_value(enc, key) if enc else (plain or "")
        if not value:
            continue
        rank = (len(host), int(last_access or 0), exp)
        if name not in best or rank > best[name][0]:
            best[name] = (rank, value)
    return {name: value for name, (_rank, value) in best.items()}


def build_cookie_header(cookies):
    """拼 Cookie 请求头：关键项优先，总量截断到安全长度。"""
    if not cookies:
        return ""
    ordered = [n for n in PRIORITY_COOKIES if n in cookies]
    ordered += [n for n in cookies if n not in ordered]
    parts, total = [], 0
    for name in ordered:
        item = "%s=%s" % (name, cookies[name])
        if total + len(item) + 2 > MAX_COOKIE_HEADER:
            continue
        parts.append(item)
        total += len(item) + 2
    return "; ".join(parts)


def load_profile_cookies(profile, key, tmpdir):
    """读取一个 profile 的 cookie；库不存在或读失败返回空字典，不抛异常。"""
    db = cookie_db_path(profile)
    if not db:
        return {}
    try:
        snap = snapshot_cookie_db(db, Path(tmpdir) / Path(profile).name)
        return read_cookies(snap, key)
    except Exception:  # noqa: BLE001 - 单个 profile 读失败不能打断整条流程
        return {}


def cookie_fingerprint(cookie_header):
    """账号指纹：只取 cookie 头的哈希前 12 位，不含任何原始凭据。"""
    return hashlib.sha256(cookie_header.encode("utf-8")).hexdigest()[:12]


# ────────────────────────────── HTTP ──────────────────────────────
def _query(aid=AID, **extra):
    params = {
        "aid": aid,
        "real_aid": aid,
        "device_platform": "web",
        "doubao_device_platform": "web",
        "language": "zh",
        "pkg_type": "release_version",
    }
    params.update(extra)
    return urllib.parse.urlencode(params)


def api_url(path, aid=AID):
    return "%s?%s" % (path, _query(aid))


def post_json(url, body, cookie_header="", timeout=20):
    """POST 并永远返回 dict。网络/解析失败归一化为 CODE_TRANSIENT。

    绝不把异常抛给调用方：定时任务里一次网络抖动不该让整个流程崩掉。
    """
    data = json.dumps(body, ensure_ascii=False).encode("utf-8")
    headers = dict(BASE_HEADERS)
    if cookie_header:
        headers["Cookie"] = cookie_header
    req = urllib.request.Request(url, data=data, headers=headers, method="POST")
    status, raw = 0, ""
    try:
        with _NO_PROXY_OPENER.open(req, timeout=timeout) as resp:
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
        parsed = json.loads(raw)
    except ValueError:
        return {"code": CODE_TRANSIENT,
                "msg": "HTTP %s 非 JSON 响应: %s" % (status, redact(raw, 160)),
                "http_status": status}
    if not isinstance(parsed, dict):
        return {"code": CODE_TRANSIENT,
                "msg": "响应格式异常: %s" % type(parsed).__name__,
                "http_status": status}
    parsed.setdefault("http_status", status)
    if isinstance(parsed.get("msg"), str) and parsed["msg"]:
        parsed["msg"] = redact(parsed["msg"], 300)
    return parsed


def get_json(url, cookie_header="", timeout=20):
    """GET 版，仅用于账号信息查询。"""
    headers = dict(BASE_HEADERS)
    headers["Accept"] = "application/json, text/plain, */*"
    if cookie_header:
        headers["Cookie"] = cookie_header
    req = urllib.request.Request(url, headers=headers, method="GET")
    try:
        with _NO_PROXY_OPENER.open(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", "replace")
    except (urllib.error.URLError, OSError) as exc:
        return {"code": CODE_TRANSIENT, "msg": redact(exc, 200)}
    try:
        parsed = json.loads(raw)
    except ValueError:
        return {"code": CODE_TRANSIENT, "msg": "非 JSON 响应"}
    return parsed if isinstance(parsed, dict) else {"code": CODE_TRANSIENT}


# ────────────────────────────── 活动数据解析 ──────────────────────────────
def find_signin_task(detail):
    """从活动详情里取「每日签到」任务节点。"""
    for task in detail.get("tasks") or []:
        if not isinstance(task, dict):
            continue
        if (task.get("task_kind") == SIGNIN_TASK_CODE
                or task.get("campaign_code") == SIGNIN_TASK_CODE):
            return task
    return None


def signin_state(detail):
    """返回 (是否今日已签, 连续天数, 累计天数, 最后签到日期)。

    只信服务端字段，不从日期文案推断。
    """
    task = find_signin_task(detail)
    if not task:
        return None
    info = task.get("daily_checkin") or {}
    checked = info.get("checked_in_today")
    if checked is None:
        checked = task.get("task_status") == STATUS_DONE
    return {
        "checked_in_today": bool(checked),
        "continuous_days": info.get("continuous_days"),
        "total_days": info.get("total_days"),
        "last_checkin_date": info.get("last_checkin_date"),
        "reward_status": info.get("reward_status"),
        "task_status": task.get("task_status"),
    }


def total_amount(detail):
    progress = detail.get("progress") or {}
    value = progress.get("total_amount")
    return value if isinstance(value, (int, float)) else None


def milestones(detail):
    out = []
    for item in detail.get("milestones") or []:
        if not isinstance(item, dict):
            continue
        rewards = item.get("reward_summaries") or []
        amount = None
        if rewards and isinstance(rewards[0], dict):
            amount = rewards[0].get("reward_amount")
        out.append({
            "code": item.get("campaign_code"),
            "threshold": item.get("milestone_threshold"),
            "reward": amount,
            "task_status": item.get("task_status"),
            "title": item.get("title") or "",
        })
    out.sort(key=lambda m: (m.get("threshold") or 0))
    return out


def claimable_milestones(detail):
    """只返回服务端明确标为「可领取」（task_status=2）的里程碑。

    reward_mode=2 表示达标自动发放，但社区实测仍可能停留 2 等领取，
    所以只以 status 为准：能领就领，领不了不猜。
    """
    return [m for m in milestones(detail) if m.get("task_status") == STATUS_CLAIMABLE]


def next_milestone(detail):
    """下一个未达成的里程碑及差额，用于报告里给进度感。"""
    total = total_amount(detail) or 0
    for item in milestones(detail):
        if item.get("task_status") == STATUS_LOCKED and item.get("threshold"):
            return {
                "threshold": item["threshold"],
                "reward": item.get("reward"),
                "remain": max(0, item["threshold"] - total),
            }
    return None


def progress_text(detail):
    state = signin_state(detail) or {}
    total = total_amount(detail)
    parts = []
    if state.get("continuous_days") is not None:
        parts.append("连续 %s 天" % state["continuous_days"])
    if total is not None:
        parts.append("累计 %s 点额度" % total)
    nxt = next_milestone(detail)
    if nxt:
        parts.append("距 %s 点还差 %s" % (nxt["threshold"], nxt["remain"]))
    return "，".join(parts)


# ────────────────────────────── 本地状态 ──────────────────────────────
def _atomic_write_json(path, obj):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        try:
            shutil.copy2(path, path.with_suffix(".json.bak"))
        except OSError:
            pass
    fd, tmp = tempfile.mkstemp(prefix=".db-", dir=str(path.parent))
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


def load_state(path=None):
    """状态文件损坏或不存在都返回空字典，绝不影响签到。"""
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
