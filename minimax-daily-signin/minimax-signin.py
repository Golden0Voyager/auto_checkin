#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""MiniMax Code 每日签到 · macOS 自动领取

原理
----
MiniMax Code 把 OAuth 令牌以**明文 JSON** 存在
    ~/.minimax/auth/<env>/<region>/<clientId>/auth.json
其中 accessToken 只有 1 小时寿命，refreshToken 单次使用、用后轮换。
签到走网页端同一套接口（只需 Bearer，无需签名头）：
    GET  /minimax-cloud/api/v1/signin/status    查 7 天面板
    POST /minimax-cloud/api/v1/signin/claim     领取当日积分
    GET  /minimax-cloud/api/v1/credit/details   核对是否真的到账

安全约束（踩过坑，务必保留）
---------------------------
1. refreshToken 轮换：**只有一个**刷新端点
   `https://account.minimax.cn/oauth2/token`，刷新成功后**必须立刻原子写回**
   auth.json + auth-state.json，否则客户端手里的旧令牌立即失效（用户被迫重登）。
2. 客户端运行时会自己刷新令牌。脚本与其并发刷新会互相作废，
   因此默认检测到 MiniMax Code 在运行就跳过本次（下个触发点再试）。
3. 全程不打印任何令牌。

用法
----
    python3 minimax-signin.py            # 正常跑：跳过检查 → 查询 → 未签则领取
    python3 minimax-signin.py --dry-run  # 只查询，不领取
    python3 minimax-signin.py --force    # 忽略「客户端正在运行」检查
    python3 minimax-signin.py --doctor   # 离线自检：定位登录态、令牌有效期

输出单行 JSON，便于 launchd 日志分析。
"""

import argparse
import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

API_BASE = "https://agent.minimax.cn"
OAUTH_TOKEN_URL = "https://account.minimax.cn/oauth2/token"
CLIENT_ID = "mcode-public"

# 网页端请求的固定参数。缺了服务端会回 {"error":"invalid signature"}。
# user_id 属于账号自身，可用环境变量 MINIMAX_USER_ID 覆盖。
DEFAULT_USER_ID = "449549840791011332"
DEFAULT_UUID = "b3af55e3-4be2-4548-bc1b-9ea722ddd555"
DEFAULT_DEVICE_ID = "53241653"

TIMEOUT = 20
# 令牌剩余寿命低于该值就提前刷新，避免请求途中过期
REFRESH_MARGIN_SECONDS = 180

AUTH_GLOB_ROOT = os.path.expanduser("~/.minimax/auth")


def emit(kind, report, **extra):
    payload = {"result": kind, "report": report,
               "needs_attention": kind in (
                   "NEED_RELOGIN", "AUTH_ERROR", "ERROR", "NETWORK",
                   "NO_AUTH_FILE", "FORBIDDEN")}
    payload.update(extra)
    sys.stdout.write(json.dumps(payload, ensure_ascii=False) + "\n")


def find_auth_file():
    """定位 auth.json：<root>/<env>/<region>/<clientId>/auth.json"""
    if not os.path.isdir(AUTH_GLOB_ROOT):
        return None
    best = None
    for env in sorted(os.listdir(AUTH_GLOB_ROOT)):
        env_dir = os.path.join(AUTH_GLOB_ROOT, env)
        if not os.path.isdir(env_dir):
            continue
        for region in sorted(os.listdir(env_dir)):
            region_dir = os.path.join(env_dir, region)
            if not os.path.isdir(region_dir):
                continue
            for client in sorted(os.listdir(region_dir)):
                path = os.path.join(region_dir, client, "auth.json")
                if os.path.isfile(path):
                    # 有多份时取最近更新的
                    mtime = os.path.getmtime(path)
                    if best is None or mtime > best[0]:
                        best = (mtime, path)
    return best[1] if best else None


def load_record(path):
    with open(path, encoding="utf-8") as handle:
        auth = json.load(handle)
    records = auth.get("records") or {}
    if not records:
        return auth, None, None
    key = next(iter(records))
    return auth, key, records[key]


def save_record(path, auth, key, rec):
    """原子写回，保留 .bak 以便人工回滚。"""
    auth["records"][key] = rec
    backup = path + ".bak"
    try:
        if not os.path.exists(backup):
            with open(backup, "w", encoding="utf-8") as handle:
                json.dump(auth, handle)
            os.chmod(backup, 0o600)
    except OSError:
        pass
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as handle:
        json.dump(auth, handle, separators=(",", ":"))
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)

    state_path = os.path.join(os.path.dirname(path), "auth-state.json")
    if os.path.exists(state_path):
        try:
            with open(state_path, encoding="utf-8") as handle:
                state = json.load(handle)
            state["expiresAtMs"] = rec.get("expiresAtMs")
            state["generation"] = rec.get("generation")
            state["status"] = "authenticated"
            tmp2 = state_path + ".tmp"
            with open(tmp2, "w", encoding="utf-8") as handle:
                json.dump(state, handle, separators=(",", ":"))
            os.chmod(tmp2, 0o600)
            os.replace(tmp2, state_path)
        except (OSError, ValueError):
            pass


def refresh_token(path, auth, key, rec):
    """刷新令牌。端点唯一，不可用于探测，详见文件头注释。"""
    old_rt = rec.get("refreshToken")
    if not old_rt:
        return None, "登录态里没有 refreshToken"
    body = urllib.parse.urlencode({
        "grant_type": "refresh_token",
        "refresh_token": old_rt,
        "client_id": CLIENT_ID,
    }).encode()
    req = urllib.request.Request(OAUTH_TOKEN_URL, data=body, method="POST", headers={
        "Content-Type": "application/x-www-form-urlencoded",
        "Accept": "application/json",
    })
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:
            payload = json.loads(resp.read().decode("utf-8", "replace"))
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", "replace")[:160]
        if "invalid_grant" in detail:
            return None, "refreshToken 已失效（invalid_grant），需要在客户端重新登录"
        return None, "刷新失败 HTTP %s %s" % (exc.code, detail)
    except Exception as exc:
        return None, "刷新请求异常：%s" % exc

    access = payload.get("access_token")
    if not access:
        return None, "刷新响应缺少 access_token"

    rec["accessToken"] = access
    rec["refreshToken"] = payload.get("refresh_token", old_rt)
    rec["expiresAtMs"] = int((time.time() + int(payload.get("expires_in", 3600))) * 1000)
    rec["generation"] = int(rec.get("generation", 0)) + 1
    save_record(path, auth, key, rec)
    return rec, None


def api_headers(token):
    return {
        "Accept": "application/json",
        "Authorization": "Bearer " + token,
        "Origin": API_BASE,
        "Referer": API_BASE + "/",
    }


def query_params():
    return {
        "device_platform": "web",
        "biz_id": "3",
        "app_id": "3001",
        "version_code": "22201",
        "unix": str(int(time.time() * 1000)),
        "timezone_offset": "28800",
        "is_desktop": "1",
        "desktop_version": "3.1.6",
        "sys_language": "zh",
        "lang": "zh",
        "uuid": os.environ.get("MINIMAX_UUID", DEFAULT_UUID),
        "device_id": os.environ.get("MINIMAX_DEVICE_ID", DEFAULT_DEVICE_ID),
        "os_name": "macOS",
        "browser_name": "Chrome",
        "device_memory": "16",
        "cpu_core_num": "8",
        "browser_language": "zh-CN",
        "browser_platform": "MacIntel",
        "user_id": os.environ.get("MINIMAX_USER_ID", DEFAULT_USER_ID),
        "op_ticket": "undefined",
        "screen_width": "1470",
        "screen_height": "956",
        "client": "desktop",
    }


def call(path, method="GET", body=None):
    url = API_BASE + path + "?" + urllib.parse.urlencode(query_params())
    data = None
    headers = api_headers(_TOKEN[0])
    if method == "POST":
        data = json.dumps(body or {}).encode()
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:
            return resp.getcode(), json.loads(resp.read().decode("utf-8", "replace"))
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", "replace")
        try:
            return exc.code, json.loads(raw)
        except ValueError:
            return exc.code, {"raw": raw[:200]}
    except Exception as exc:
        return 0, {"error": str(exc)}


_TOKEN = [""]


def is_app_running():
    try:
        out = subprocess.run(["pgrep", "-f", "MiniMax Code.app/Contents/MacOS"],
                             capture_output=True, text=True, timeout=5).stdout
        return bool(out.strip())
    except Exception:
        return False


def today_progress(panel):
    for day in (panel.get("data") or {}).get("days") or []:
        if day.get("is_today"):
            return day
    return None


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--force", action="store_true")
    parser.add_argument("--doctor", action="store_true")
    args = parser.parse_args()

    path = find_auth_file()
    if not path:
        emit("NO_AUTH_FILE", "未找到 MiniMax Code 登录态，请先打开客户端登录一次")
        return 1

    auth, key, rec = load_record(path)
    if not key or not rec:
        emit("NO_AUTH_FILE", "登录态文件结构异常（没有 records）")
        return 1

    exp_ms = float(rec.get("expiresAtMs") or 0)
    remain = (exp_ms / 1000) - time.time()

    if args.doctor:
        emit("OK", "登录态可读（%s）" % path.replace(os.path.expanduser("~"), "~"),
             token_expires_at=time.strftime("%Y-%m-%d %H:%M",
                                            time.localtime(exp_ms / 1000)),
             remain_minutes=round(remain / 60, 1),
             app_running=is_app_running())
        return 0

    if is_app_running() and not args.force:
        emit("SKIP_APP_RUNNING",
             "MiniMax Code 正在运行，客户端会自行签到；为避免抢刷新令牌，本次跳过",
             remain_minutes=round(remain / 60, 1))
        return 0

    if remain < REFRESH_MARGIN_SECONDS:
        # 关键：刷新前重新读一次文件。桌面端会自己轮换 refreshToken，
        # 若在上一步读取之后、刷新之前客户端刚好刷新过，手里这份就是旧的，
        # 直接拿去刷会拿到 invalid_grant，甚至把客户端踢下线。
        # 参考 CreditDaddy 的做法：先对齐磁盘上的最新值，再决定要不要刷。
        fresh_auth, fresh_key, fresh_rec = None, None, None
        try:
            fresh_auth, fresh_key, fresh_rec = load_record(path)
        except (OSError, ValueError):
            # 读不到就用手里这份继续，不要让一次瞬时读取失败毁掉整次运行
            fresh_rec = None
        if fresh_rec and fresh_rec.get("refreshToken") != rec.get("refreshToken"):
            auth, key, rec = fresh_auth, fresh_key, fresh_rec
            remain = (float(rec.get("expiresAtMs") or 0) / 1000) - time.time()

    if remain < REFRESH_MARGIN_SECONDS:
        rec, err = refresh_token(path, auth, key, rec)
        if rec is None:
            emit("NEED_RELOGIN", err or "刷新失败")
            return 1

    _TOKEN[0] = rec["accessToken"]

    code, panel = call("/minimax-cloud/api/v1/signin/status")
    if code == 401:
        emit("AUTH_ERROR", "令牌被拒绝（HTTP 401），请打开客户端重新登录", http=code)
        return 1
    if code == 0:
        emit("NETWORK", "查询失败：%s" % str(panel.get("error"))[:120], http=0)
        return 1
    if code != 200:
        emit("ERROR", "查询失败 HTTP %s" % code, http=code)
        return 1

    day = today_progress(panel)
    if not day:
        emit("ERROR", "签到面板里没有今日条目", http=code)
        return 1

    # status=3 实测为「今日已签」；1 为未签
    already = day.get("status") == 3
    if already or args.dry_run:
        emit("ALREADY" if already else "DRY_RUN",
             "今日已签到（第 %s 天，%s 积分）" % (day.get("day_no"), day.get("points"))
             if already else "今日未签到（dry-run 未执行领取）",
             http=code, day_no=day.get("day_no"), points=day.get("points"))
        return 0

    ccode, result = call("/minimax-cloud/api/v1/signin/claim", "POST", {})
    if ccode != 200:
        emit("ERROR", "领取失败 HTTP %s %s" % (ccode, str(result)[:120]), http=ccode)
        return 1

    data = result.get("data") or {}
    points = data.get("points")
    claim_result = data.get("claim_result")
    day_no = data.get("day_no")

    # 核对是否真到账
    granted_today = None
    vcode, details = call("/minimax-cloud/api/v1/credit/details")
    if vcode == 200:
        today_start = time.mktime(time.localtime()[:3] + (0, 0, 0, 0, 0, -1))
        for item in details.get("details") or []:
            g = float(item.get("granted_at_ms") or 0) / 1000
            if g >= today_start:
                granted_today = item.get("granted_amount")
                break

    emit("CLAIMED",
         "签到成功：第 %s 天 +%s 积分%s" % (
             day_no, points,
             "（已核对到账）" if granted_today else "（未在明细里确认到账）"),
         http=ccode, day_no=day_no, points=points,
         claim_result=claim_result, granted_today=granted_today)
    return 0


if __name__ == "__main__":
    sys.exit(main())
