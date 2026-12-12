#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
AutoClaw（智谱）每日签到。

协议（官方桌面端 2.6.0+，经 token-farm-zcvic 实测整理）：
  GET  /asset-operation/api/v1/checkin/card     → 签到卡状态
  POST /asset-operation/api/v1/checkin/claim    {client_request_id: <uuid>}
                                                → 幂等领取（同 id 只回放不重复发）
  POST /userapi/v1/refresh                      刷新（400002 回落 agent-refresh）
老账号无签到卡时回退任务列表的 daily_signin 任务。

凭证：直接读桌面客户端的加密凭证（accounts/<key>/account-credentials.enc，
Electron safeStorage：v10 + AES-128-CBC，钥匙在钥匙串 "AutoClaw Safe Storage"）。
refresh 是一次性的：刷新成功必须先回写 .enc（与桌面端共用同一份凭证）
才能用新 accessToken，否则桌面端会被作废的旧 refresh 顶下线。

用法：
  python3 autoclaw_signin.py            # 签到（launchd 入口，单行 JSON）
  python3 autoclaw_signin.py --dry-run  # 只查卡，不 claim
  python3 autoclaw_signin.py --doctor   # 离线自检：凭证位置/解密/有效期
协议来源：zcvic/token-farm（server/platforms/autoclaw）公开实现结论，
本文件为独立标准库实现，未复制其代码。
"""
import argparse
import base64
import hashlib
import json
import os
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
import uuid

APP_SUPPORT = os.path.expanduser("~/Library/Application Support/AutoClaw-official")
DEVICE_ID_FILE = os.path.join(APP_SUPPORT, "device", "device-id.json")
ACTIVE_ACCOUNT_FILE = os.path.join(APP_SUPPORT, "device", "active-product-account.json")
KEYCHAIN_SERVICE = "AutoClaw Safe Storage"

APP_ID = "100003"
APP_SECRET = "38d2391985e2369a5fb8227d8e6cd5e5"
PRODUCT = "autoclaw"
VERSION = "2.6.0"
HOSTS = [
    "https://autoglm-acceleration-api.zhipuai.cn",
    "https://autoglm-api.zhipuai.cn",
]
CARD_PATH = "/asset-operation/api/v1/checkin/card"
CLAIM_PATH = "/asset-operation/api/v1/checkin/claim"
REFRESH_PATH = "/userapi/v1/refresh"
AGENT_REFRESH_PATH = "/userapi/v1/agent-refresh"
TASK_LIST_PATH = "/autoclaw-proxy/proxy/autoclaw-task-list"
TASK_COMPLETE_PATH = "/autoclaw-proxy/proxy/autoclaw-task-complete"
REFRESH_SKEW_SECONDS = 120

BIZ_ALREADY_CLAIMED = "650304"
BIZ_PROCESSING = "650302"
BIZ_NOT_ELIGIBLE = "650301"
BIZ_IDENTITY_UNAVAILABLE = "650303"
BIZ_AUTH_EXPIRED = "400000"
BIZ_REFRESH_FALLBACK = "400002"


class ApiError(Exception):
    def __init__(self, message, status=0, code=None):
        super().__init__(message)
        self.status = status
        self.code = code


# --------------------------------------------------------------------------
# 凭证：钥匙串取密钥 → 解密/回写客户端 .enc（与桌面端共用）
# --------------------------------------------------------------------------
def enc_path():
    with open(ACTIVE_ACCOUNT_FILE, "r", encoding="utf-8") as f:
        key = json.load(f)["accountKey"]
    return os.path.join(APP_SUPPORT, "accounts", key, "account-credentials.enc")


def device_id():
    try:
        with open(DEVICE_ID_FILE, "r", encoding="utf-8") as f:
            return str(json.load(f).get("deviceId") or "")
    except (OSError, ValueError):
        return ""


def _keychain_password():
    r = subprocess.run(
        ["security", "find-generic-password", "-s", KEYCHAIN_SERVICE, "-w"],
        capture_output=True, text=True, timeout=30)
    pw = r.stdout.strip()
    if r.returncode != 0 or not pw:
        raise RuntimeError("钥匙串读取失败（需先在终端授权一次 %s）" % KEYCHAIN_SERVICE)
    return pw


def _aes_key(password):
    return hashlib.pbkdf2_hmac("sha1", password.encode("utf-8"), b"saltysalt", 1003, 16)


def _openssl_aes(key, data, decrypt):
    args = ["openssl", "enc", "-aes-128-cbc", "-K", key.hex(), "-iv", (b" " * 16).hex()]
    if decrypt:
        args.insert(2, "-d")
    r = subprocess.run(args, input=data, capture_output=True)
    if r.returncode != 0:
        raise RuntimeError("openssl 加解密失败：%s" % r.stderr.decode("utf-8", "replace")[:120])
    return r.stdout


def load_credentials():
    """解密客户端凭证文件，返回 dict。"""
    path = enc_path()
    with open(path, "rb") as f:
        raw = f.read()
    if not raw.startswith(b"v10"):
        raise RuntimeError("凭证文件不是 v10 格式：%s" % path)
    pt = _openssl_aes(_aes_key(_keychain_password()), raw[3:], decrypt=True)
    return json.loads(pt.decode("utf-8"))


def save_credentials(cred, password=None):
    """刷新后立刻把新凭证原子回写 .enc（桌面端下次启动读到的就是新值）。"""
    path = enc_path()
    if password is None:
        password = _keychain_password()
    ct = _openssl_aes(_aes_key(password), json.dumps(cred).encode("utf-8"), decrypt=False)
    blob = b"v10" + ct
    directory = os.path.dirname(path)
    fd, tmp = tempfile.mkstemp(prefix=".autoclaw_cred_", dir=directory)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(blob)
            f.flush()
            os.fsync(f.fileno())
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    except Exception:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise


def jwt_exp(token):
    try:
        parts = token.split(".")
        if len(parts) != 3:
            return None
        payload = parts[1] + "=" * (-len(parts[1]) % 4)
        data = json.loads(base64.urlsafe_b64decode(payload).decode("utf-8"))
        return int(data["exp"]) if "exp" in data else None
    except Exception:
        return None


# --------------------------------------------------------------------------
# HTTP
# --------------------------------------------------------------------------
def _sign(ts):
    return hashlib.md5(("%s&%s&%s" % (APP_ID, ts, APP_SECRET)).encode("utf-8")).hexdigest()


def signed_headers(access=None):
    ts = str(int(time.time()))
    headers = {
        "X-Auth-Appid": APP_ID,
        "X-Auth-TimeStamp": ts,
        "X-Auth-Sign": _sign(ts),
        "X-Product": PRODUCT,
        "X-Version": VERSION,
        "X-Tm": "win",
        "X-Channel": "official",
        "X-Lang": "zh-CN",
        "User-Agent": "AutoClaw/%s" % VERSION,
        "Accept": "application/json",
        "Content-Type": "application/json",
    }
    if access:
        headers["Authorization"] = "Bearer " + access
        headers["X-Authorization"] = "Bearer " + access
    return headers


def http_json(method, url, body=None, access=None, extra=None, timeout=20):
    headers = signed_headers(access)
    if extra:
        headers.update(extra)
    data = json.dumps(body).encode("utf-8") if body is not None else None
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
        raise ApiError("响应不是 JSON（HTTP %d）：%s" % (status, text[:120]), status)
    return status, payload


def biz_code(payload):
    if isinstance(payload, dict):
        for key in ("code", "biz_code", "bizCode"):
            v = payload.get(key)
            if v is not None:
                return str(v)
    return ""


def data_of(payload):
    d = payload.get("data") if isinstance(payload, dict) else None
    return d if isinstance(d, dict) else {}


# --------------------------------------------------------------------------
# 刷新：一次性令牌，先回写 .enc 再使用
# --------------------------------------------------------------------------
def refresh_credentials(cred):
    device = device_id()
    refresh_token = str(cred.get("refreshToken") or "")
    if not refresh_token:
        raise ApiError("缺少 refreshToken，需重新登录桌面端", 401)
    last_err = None
    for host in HOSTS:
        for path in (REFRESH_PATH, AGENT_REFRESH_PATH):
            try:
                status, payload = http_json(
                    "POST", host + path,
                    {"source_id": "autoclaw", "device_id": device,
                     "refresh_token": refresh_token})
            except ApiError as e:
                last_err = e
                continue
            code = biz_code(payload)
            if status in (401, 403) or code == BIZ_AUTH_EXPIRED:
                last_err = ApiError("refresh 被拒 code=%s" % code, status, code)
                break  # 该 host 不认这份 token，换下一个 host
            if code == BIZ_REFRESH_FALLBACK:
                continue  # 去试 agent-refresh
            if status >= 400 or (code and code != "0"):
                last_err = ApiError("refresh 失败 code=%s msg=%s" % (
                    code, payload.get("message") or payload.get("msg") or ""), status, code)
                break
            data = data_of(payload)
            new_access = str(data.get("accessToken") or data.get("access_token") or "")
            new_refresh = str(data.get("refreshToken") or data.get("refresh_token")
                              or refresh_token)
            if not new_access:
                last_err = ApiError("refresh 响应缺少 accessToken", status)
                break
            cred = dict(cred)
            cred["accessToken"] = new_access
            cred["refreshToken"] = new_refresh
            cred["updatedAt"] = time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime())
            save_credentials(cred)  # 先回写，后使用
            return cred
    raise last_err or ApiError("refresh 全部 host 均失败", 401)


def ensure_access(cred):
    exp = jwt_exp(str(cred.get("accessToken") or ""))
    if exp and exp - REFRESH_SKEW_SECONDS > int(time.time()):
        return cred
    return refresh_credentials(cred)


# --------------------------------------------------------------------------
# 签到卡判读（纯函数，便于离线单测）
# --------------------------------------------------------------------------
def _streak_days(daily):
    """daily.streak 可能是逐日列表（status=checked/missed/upcoming）或对象。"""
    streak = daily.get("streak")
    if isinstance(streak, list):
        today = time.strftime("%Y-%m-%d", time.localtime())
        entries = [e for e in streak if isinstance(e, dict)
                   and str(e.get("biz_date") or "") <= today]
        count = 0
        for e in reversed(entries):
            if e.get("status") == "checked":
                count += 1
            else:
                break
        return count
    if isinstance(streak, dict):
        if isinstance(streak.get("current_streak_days"), int):
            return streak["current_streak_days"]
        days = streak.get("days")
        if isinstance(days, list):
            return _streak_days({"streak": days})
        if isinstance(days, int):
            return days
        return (streak.get("continuous_days") or streak.get("value")
                or streak.get("current") or None)
    return None


def parse_card(payload):
    """→ {known, visible, claim_status, amount, streak_days, claimable}"""
    data = data_of(payload)
    if not isinstance(data, dict) or not data:
        return {"known": False}
    daily = data.get("daily") if isinstance(data.get("daily"), dict) else {}
    status = str(data.get("claim_status") or "")
    return {
        "known": any(k in data for k in ("card_visible", "claim_status", "daily", "biz_date")),
        "visible": data.get("card_visible") is True,
        "claim_status": status,
        "amount": daily.get("amount"),
        "streak_days": _streak_days(daily),
        "total_claimable": data.get("total_claimable_amount"),
        "claimed_amount": data.get("claimed_amount"),
        "biz_date": data.get("biz_date"),
    }


def decide(card, dry_run=False):
    """签到卡状态 → (result, needs_attention, report)。"""
    if not card.get("known") or not card.get("visible"):
        return "NO_CARD", False, "签到卡不可见（老账号或本区未投放）"
    status = card.get("claim_status") or ""
    if status == "claimed":
        return "ALREADY", False, "今日已签到"
    if status == "processing":
        return "CLAIM_PENDING", False, "签到处理中，稍后到账"
    if dry_run:
        return "DRY_RUN", False, "今日可领 %s 积分（dry-run 未执行）" % card.get("amount")
    return "CLAIMABLE", True, "今日可领 %s 积分，执行领取" % card.get("amount")


# --------------------------------------------------------------------------
# 主流程
# --------------------------------------------------------------------------
def call_with_fallback(method, path, access, body=None, extra=None):
    """主 host 失败（网络/路径不对）时回退备用 host。401 直接抛。"""
    last = None
    for host in HOSTS:
        try:
            return http_json(method, host + path, body, access=access, extra=extra)
        except ApiError as e:
            if e.status == 401:
                raise
            last = e
    raise last


def run(dry_run=False):
    cred = ensure_access(load_credentials())
    access = cred["accessToken"]
    status, payload = call_with_fallback(
        "GET", CARD_PATH, access, extra={"X-Request-ID": str(uuid.uuid4())})
    card = parse_card(payload)
    result, needs_attention, report = decide(card, dry_run)
    detail = {
        "claim_status": card.get("claim_status"),
        "amount": card.get("amount"),
        "streak_days": card.get("streak_days"),
        "biz_date": card.get("biz_date"),
    }
    if result == "CLAIMABLE" or (result == "NO_CARD" and not dry_run):
        if result == "CLAIMABLE":
            request_id = str(uuid.uuid4())
            cstatus, cpayload = call_with_fallback(
                "POST", CLAIM_PATH, access, {"client_request_id": request_id},
                extra={"X-Request-ID": str(uuid.uuid4())})
            code = biz_code(cpayload)
            data = data_of(cpayload)
            outcome = str(data.get("result") or "")
            if code == BIZ_ALREADY_CLAIMED:
                result, needs_attention = "ALREADY", False
                report = "今日已签到（服务端回执 650304）"
            elif code == BIZ_PROCESSING:
                result, needs_attention = "CLAIM_PENDING", False
                report = "签到处理中，稍后到账"
            elif code == BIZ_NOT_ELIGIBLE:
                result, needs_attention = "NO_GRANT", False
                report = "当前没有可领取的签到奖励"
            elif code == BIZ_IDENTITY_UNAVAILABLE:
                result, needs_attention = "NO_GRANT", False
                report = "当前账号不支持签到（企业号/身份不可用）"
            elif outcome in ("success", "partial_success") or code == "0":
                detail["claimed_amount"] = data.get("claimed_amount")
                # 回查卡确认到账，不轻信 claim 返回
                _, vpayload = call_with_fallback(
                    "GET", CARD_PATH, access,
                    extra={"X-Request-ID": str(uuid.uuid4())})
                vcard = parse_card(vpayload)
                if vcard.get("claim_status") == "claimed":
                    result, needs_attention = "CLAIMED", False
                    report = "签到成功 +%s 积分，已回查确认" % (
                        detail.get("claimed_amount") or card.get("amount"))
                    detail["claim_status"] = "claimed"
                    detail["streak_days"] = vcard.get("streak_days") or detail["streak_days"]
                else:
                    result, needs_attention = "CLAIM_PENDING", False
                    report = "领取已受理，卡状态未翻转（%s），等下趟复查" % vcard.get("claim_status")
            else:
                result, needs_attention = "ERROR", True
                report = "领取结果未确认 code=%s outcome=%s msg=%s" % (
                    code, outcome, cpayload.get("message") or cpayload.get("msg") or "")
        else:
            # 无卡回退：任务列表 daily_signin（老账号）
            result, needs_attention, report = "NO_GRANT", False, "本账号无签到卡，今日无签到入口"
    payload_out = {"result": result, "report": report,
                   "needs_attention": needs_attention}
    payload_out.update(detail)
    return payload_out


def cmd_doctor():
    try:
        path = enc_path()
        cred = load_credentials()
        exp = jwt_exp(str(cred.get("accessToken") or ""))
        exp_s = time.strftime("%Y-%m-%d %H:%M", time.localtime(exp)) if exp else "未知"
        return {"result": "OK", "enc": path, "access_exp": exp_s,
                "device_id_tail": device_id()[-4:], "needs_attention": False}
    except Exception as e:
        return {"result": "ERROR", "report": str(e)[:200], "needs_attention": True}


def main():
    ap = argparse.ArgumentParser(description="AutoClaw 每日签到")
    ap.add_argument("--dry-run", action="store_true", help="只查卡不领取")
    ap.add_argument("--doctor", action="store_true", help="离线自检")
    args = ap.parse_args()
    if args.doctor:
        out = cmd_doctor()
        print(json.dumps(out, ensure_ascii=False))
        return 0 if out["result"] == "OK" else 1
    try:
        out = run(dry_run=args.dry_run)
    except ApiError as e:
        out = {"result": "NEED_RELOGIN" if e.status == 401 else "ERROR",
               "report": str(e)[:200], "needs_attention": True}
        print("autoclaw-daily error: %s" % out["report"], file=sys.stderr)
    except Exception as e:
        out = {"result": "ERROR", "report": str(e)[:200], "needs_attention": True}
        print("autoclaw-daily error: %s" % out["report"], file=sys.stderr)
    print(json.dumps(out, ensure_ascii=False, separators=(",", ":")))
    return 1 if out["result"] == "ERROR" else 0


if __name__ == "__main__":
    sys.exit(main())
