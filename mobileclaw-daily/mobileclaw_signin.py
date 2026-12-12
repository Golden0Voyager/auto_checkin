#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
MobileClaw（移动云）每日 Token 福利签到。

协议（活动 1003，经公开实现 L0NE-6/MobileClaw-Daily 核实）：
  POST /desktop/manager/token-welfare/status  {activityCodes: ["1003"]}  查状态
  POST /desktop/manager/token-welfare/claim   {activityCode: "1003"}    领取
  GET  /credits/v2/exp-credit                                       余额回读
基址默认 https://zhenze-huhehaote.cmecloud.cn（MOBILECLAW_BASE_URL 可覆盖）。

凭据：Bearer Token 或 Cookie 整串，放在同目录 .mobileclaw_state.json（0600）：
  {"credential": "<Bearer xxx 或 name=value; ... 整串>"}
或环境变量 MOBILECLAW_TOKEN（二选一，state 文件优先）。
本机 MobileClaw 的登录态不在明文存储里（Cookie 库为空），需登录客户端后
从开发者工具 Network 里复制 Authorization 或 Cookie 整串写入该文件。

用法：
  python3 mobileclaw_signin.py            # 签到（launchd 入口，单行 JSON）
  python3 mobileclaw_signin.py --dry-run  # 只查状态与余额，不领取
  python3 mobileclaw_signin.py --doctor   # 只读体检（凭据存在性 + 状态/余额）
"""
import argparse
import json
import os
import re
import sys
import urllib.error
import urllib.request

BASE_URL = os.environ.get("MOBILECLAW_BASE_URL", "https://zhenze-huhehaote.cmecloud.cn").rstrip("/")
STATUS_PATH = "/desktop/manager/token-welfare/status"
CLAIM_PATH = "/desktop/manager/token-welfare/claim"
CREDITS_PATH = "/desktop/manager/credits/v2/exp-credit"
ACTIVITY_CODE = "1003"
USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) MobileClaw/1.9.9 "
    "Chrome/136.0.7103.177 Electron/36.9.5 Safari/537.36"
)
STATE_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                          ".mobileclaw_state.json")
INELIGIBLE_CODES = {
    "C404003": "当前用户未注册，请先在移动云完成注册",
    "C403001": "当前用户未完成实名认证",
    "C401003": "实名认证审核中，审核通过后才能领取",
}


class ApiError(Exception):
    def __init__(self, message, status=0, code=None):
        super().__init__(message)
        self.status = status
        self.code = code


def load_credential():
    """state 文件优先，其次环境变量。返回凭据原文（不打印）。"""
    try:
        with open(STATE_PATH, "r", encoding="utf-8") as f:
            data = json.load(f)
        cred = str(data.get("credential") or "").strip()
        if cred:
            return cred
    except (OSError, ValueError):
        pass
    return os.environ.get("MOBILECLAW_TOKEN", "").strip()


def auth_headers(credential):
    headers = {
        "Accept": "application/json",
        "Content-Type": "application/json",
        "User-Agent": USER_AGENT,
        "service-version": "2.6.1",
        "Origin": BASE_URL,
        "Referer": BASE_URL + "/",
    }
    value = credential.strip()
    if value.lower().startswith("cookie:"):
        value = value[7:].strip()
    if "=" in value and not value.lower().startswith("bearer "):
        headers["Cookie"] = value
    elif value.lower().startswith("bearer "):
        headers["Authorization"] = value
    else:
        headers["Authorization"] = "Bearer " + value
    return headers


def http_json(method, path, credential, body=None, timeout=20):
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(BASE_URL + path, data=data,
                                 headers=auth_headers(credential), method=method)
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
            if key == "code" and isinstance(payload.get("data"), dict):
                continue
    return ""


def _walk_dicts(node, out=None):
    if out is None:
        out = []
    if isinstance(node, dict):
        out.append(node)
        for v in node.values():
            _walk_dicts(v, out)
    elif isinstance(node, list):
        for v in node:
            _walk_dicts(v, out)
    return out


def _norm_key(k):
    return re.sub(r"[^a-z0-9]", "", str(k).lower())


def _truthy(v):
    if isinstance(v, bool):
        return v
    if isinstance(v, (int, float)):
        return bool(v)
    t = str(v).strip().lower()
    if t in ("true", "1", "yes", "y"):
        return True
    if t in ("false", "0", "no", "n"):
        return False
    return None


def status_state(payload):
    """→ claimed | claimable | unknown（纯函数，便于离线单测）。"""
    claimed_keys = {"claimed", "isclaimed", "received", "isreceived",
                    "hasclaimed", "claimedtoday", "isclaimedtoday", "receivedtoday"}
    claimable_keys = {"claimable", "isclaimable", "canclaim", "available",
                      "isavailable", "canreceive"}
    saw_claimable = False
    texts = []
    for item in _walk_dicts(payload):
        for key, value in item.items():
            nk = _norm_key(key)
            if nk in claimed_keys:
                if _truthy(value) is True:
                    return "claimed"
                if _truthy(value) is False:
                    saw_claimable = True
            elif nk in claimable_keys:
                if _truthy(value) is True:
                    saw_claimable = True
            elif nk in ("claimstatus", "status", "state", "receivestatus",
                        "welfarestatus", "activitystatus") and value is not None \
                    and not isinstance(value, bool):
                texts.append(value)
    if saw_claimable:
        return "claimable"
    for value in texts:
        if isinstance(value, (int, float)):
            n = int(value)
            if n in (1, 2, 3):
                return "claimed"
            if n == 0:
                return "claimable"
            continue
        t = re.sub(r"[\s_-]+", "", str(value).lower())
        if any(m in t for m in ("claimable", "available", "unclaimed",
                                "notclaimed", "notreceived", "pending",
                                "可领取", "待领取", "未领取")):
            return "claimable"
        if any(m in t for m in ("alreadyclaimed", "claimed", "received",
                                "finished", "done", "已领取", "已领")):
            return "claimed"
    return "unknown"


def parse_credits(payload):
    priority = ("remaintokens", "tokenbalance", "balance", "credits", "amount")
    found = {}
    for item in _walk_dicts(payload):
        for key, value in item.items():
            nk = _norm_key(key)
            if nk in priority and isinstance(value, (int, float)) \
                    and not isinstance(value, bool):
                found.setdefault(nk, float(value))
    for key in priority:
        if key in found:
            return found[key]
    return None


def looks_already_claimed(payload):
    if isinstance(payload, dict):
        msg = str(payload.get("message") or payload.get("msg") or "")
    else:
        msg = ""
    t = msg.lower()
    return any(m in t for m in ("already", "duplicate", "repeated",
                                "已领取", "已领", "领取过", "重复领取"))


def call_checked(method, path, credential, body=None):
    status, payload = http_json(method, path, credential, body)
    code = biz_code(payload)
    if code in INELIGIBLE_CODES:
        raise ApiError(INELIGIBLE_CODES[code], status, code)
    if status in (401, 403):
        raise ApiError("凭据失效（HTTP %d）" % status, status, code)
    if status >= 400 or (code and code not in ("0", "200")):
        msg = ""
        if isinstance(payload, dict):
            msg = str(payload.get("message") or payload.get("msg") or "")
        raise ApiError("业务码 %s：%s" % (code, msg), status, code)
    return payload


def run(dry_run=False):
    credential = load_credential()
    if not credential:
        return {"result": "NEED_RELOGIN",
                "report": "缺少凭据：请登录 MobileClaw 后把 Authorization/Cookie 写入 .mobileclaw_state.json",
                "needs_attention": True}
    before = call_checked("POST", STATUS_PATH, credential,
                          {"activityCodes": [ACTIVITY_CODE]})
    state = status_state(before)
    credits = None
    try:
        credits = parse_credits(
            call_checked("GET", CREDITS_PATH, credential))
    except ApiError:
        pass
    detail = {"before_state": state, "credits": credits}
    if state == "claimed":
        return {"result": "ALREADY", "report": "今日 Token 福利已领取",
                "needs_attention": False, **detail}
    if state == "unknown":
        return {"result": "UNKNOWN", "report": "活动状态不认识，原始状态需人工核对",
                "needs_attention": True, **detail}
    if dry_run:
        return {"result": "DRY_RUN", "report": "今日可领取（dry-run 未执行）",
                "needs_attention": False, **detail}
    try:
        claim_payload = call_checked("POST", CLAIM_PATH, credential,
                                     {"activityCode": ACTIVITY_CODE})
    except ApiError as e:
        if looks_already_claimed({"message": str(e)}):
            return {"result": "ALREADY", "report": "今日 Token 福利已领取",
                    "needs_attention": False, **detail}
        raise
    after = call_checked("POST", STATUS_PATH, credential,
                         {"activityCodes": [ACTIVITY_CODE]})
    after_state = status_state(after)
    try:
        credits = parse_credits(call_checked("GET", CREDITS_PATH, credential))
        detail["credits"] = credits
    except ApiError:
        pass
    detail["after_state"] = after_state
    if after_state == "claimed" or looks_already_claimed(claim_payload):
        return {"result": "CLAIMED",
                "report": "Token 福利领取成功，余额 %s，已回读确认" % credits,
                "needs_attention": False, **detail}
    return {"result": "CLAIM_PENDING",
            "report": "领取已提交但状态未翻转（%s），等下趟复查" % after_state,
            "needs_attention": True, **detail}


def main():
    ap = argparse.ArgumentParser(description="MobileClaw 每日 Token 福利")
    ap.add_argument("--dry-run", action="store_true", help="只查状态与余额，不领取")
    ap.add_argument("--doctor", action="store_true", help="只读体检（同 dry-run）")
    args = ap.parse_args()
    try:
        out = run(dry_run=args.dry_run or args.doctor)
    except ApiError as e:
        if e.code in INELIGIBLE_CODES:
            out = {"result": "NEED_REALNAME", "report": str(e),
                   "needs_attention": True}
        else:
            out = {"result": "NEED_RELOGIN" if e.status in (401, 403) else "ERROR",
                   "report": str(e)[:200], "needs_attention": True}
        print("mobileclaw-daily error: %s" % out["report"], file=sys.stderr)
    except Exception as e:
        out = {"result": "ERROR", "report": str(e)[:200], "needs_attention": True}
        print("mobileclaw-daily error: %s" % out["report"], file=sys.stderr)
    print(json.dumps(out, ensure_ascii=False, separators=(",", ":")))
    return 1 if out["result"] == "ERROR" else 0


if __name__ == "__main__":
    sys.exit(main())
