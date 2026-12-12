#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""ima 每日登录福利 · 自动签到主脚本。

    python3 ima_signin.py --doctor       离线自检（不联网、不领取）
    python3 ima_signin.py --probe-local 只读探测本机客户端登录态
    python3 ima_signin.py --dry-run     只查询状态，不领取
    python3 ima_signin.py               正常签到
    python3 ima_signin.py --json        一行 JSON 输出（launchd / Actions 用）

健壮性设计参考 xxy9468615/cat_checkin 的 scripts/ima.py：
幂等只认业务码、异常状态如实判失败、领取后复核、失败交下轮自动重试。
约定与 ~/Code/auto_checkin/minimax-daily-signin 保持一致：
输出一行 JSON、失败退出码非 0、needs_attention 表示需要人工扫码。
"""
import argparse
import json
import shutil
import sqlite3
import stat
import sys
import tempfile
import time
from pathlib import Path

from ima_common import (
    ACTIVITY_INFO_URL,
    CHECK_IN_URL,
    CHECKIN_DAILY,
    CHECKIN_WEEKLY_BONUS,
    CODE_ALREADY_CHECKED_IN,
    CODE_NOT_FULL_WEEK,
    CODE_OK,
    CODE_TRANSIENT,
    CRED_FILE,
    STATUS_AVAILABLE,
    STATUS_CLAIMED,
    STATUS_TEXT,
    AuthExpired,
    auth_headers,
    build_cookie,
    find_item,
    fingerprint,
    load_credentials,
    load_state,
    post_json,
    redact,
    refresh_access_token,
    reward_of,
    save_state,
    stamp,
    today_cst,
    week_summary,
)

HERE = Path(__file__).resolve().parent
LOG_FILE = HERE / "signin.log"
BONUS_TITLE = "满签奖励"
CLIENT_DIR = Path.home() / "Library" / "Application Support" / "com.tencent.imamac"
MAX_RETRIES = 2          # 仅对限流/网络失败重试
RETRY_DELAY = 20         # 秒；launchd 每天双跑本身也是一层兜底
SUCCESS_RESULTS = ("OK", "CLAIMED", "ALREADY")


def doctor():
    """纯本地自检：凭证、权限、最近成功与连续失败、有效期预警。绝不联网。"""
    out = {
        "result": "OK",
        "time": stamp(),
        "credential_file": str(CRED_FILE),
        "python": sys.version.split()[0],
        "issues": [],
    }
    state = load_state()
    out["last_success"] = state.get("last_success")
    out["consecutive_failures"] = int(state.get("consecutive_failures") or 0)
    if out["consecutive_failures"] >= 3:
        out["result"] = "WARN"
        out["issues"].append("已连续失败 %d 次，检查日志与凭证" % out["consecutive_failures"])

    expiry = float(state.get("credential_expiry") or 0)
    if expiry > time.time():
        days = (expiry - time.time()) / 86400.0
        out["credential_expiry_days"] = round(days, 1)
        if days < 3:
            out["result"] = "WARN"
            out["issues"].append("凭证预计 %.1f 天后过期，建议提前重新扫码" % days)

    if not CRED_FILE.exists():
        out["result"] = "NEED_AUTH"
        out["issues"].append("还没有凭证，请先运行 python3 ima_auth.py 微信扫码一次")
        return out
    try:
        cred = load_credentials()
    except (ValueError, OSError, json.JSONDecodeError) as exc:
        out["result"] = "NEED_AUTH"
        out["issues"].append("凭证不可读: %s" % exc)
        return out
    out["saved_at"] = cred.get("saved_at") or cred.get("rotated_at")
    mode = stat.S_IMODE(CRED_FILE.stat().st_mode)
    out["credential_mode"] = oct(mode)
    if mode & 0o077:
        out["result"] = "WARN"
        out["issues"].append("凭证权限过宽（%s），建议 chmod 600" % oct(mode))
    out["report"] = "凭证齐备%s" % ("，但有待处理项" if out["issues"] else "，可以自动签到")
    return out


def probe_local():
    """只读探测本机 ima 客户端是否留有可提取的登录态，不解密、不输出任何令牌。"""
    out = {"result": "OK", "time": stamp(), "client_dir": str(CLIENT_DIR), "findings": []}
    if not CLIENT_DIR.exists():
        out["findings"].append("未找到 ima 客户端数据目录，走微信扫码授权即可")
        return out
    cookie_db = CLIENT_DIR / "Default" / "Cookies"
    if cookie_db.exists():
        tmp = Path(tempfile.mkdtemp(prefix="ima-probe-")) / "Cookies"
        try:
            shutil.copy2(cookie_db, tmp)
            con = sqlite3.connect(str(tmp))
            try:
                total = con.execute("SELECT count(*) FROM cookies").fetchone()[0]
                wanted = con.execute(
                    "SELECT count(*) FROM cookies WHERE name LIKE 'IMA-%' OR name LIKE '%TOKEN%'"
                ).fetchone()[0]
            finally:
                con.close()
            out["findings"].append("Cookies 库：共 %d 条，登录相关 %d 条" % (total, wanted))
            if wanted == 0:
                out["findings"].append("本机未留存 ima 登录 Cookie，需要微信扫码授权一次")
        except (sqlite3.Error, OSError) as exc:
            out["findings"].append("Cookies 库无法只读解析: %s" % exc)
        finally:
            shutil.rmtree(tmp.parent, ignore_errors=True)
    else:
        out["findings"].append("未找到 Cookies 库，需要微信扫码授权一次")
    state = CLIENT_DIR / "Local State"
    if state.exists():
        try:
            with open(state, "r", encoding="utf-8") as fp:
                has_key = bool(json.load(fp).get("os_crypt", {}).get("encrypted_key"))
            out["findings"].append("Local State 含 Chromium 加密密钥: %s" % has_key)
        except (OSError, ValueError):
            pass
    out["report"] = "；".join(out["findings"])
    return out


def append_log(line):
    try:
        with open(LOG_FILE, "a", encoding="utf-8") as fp:
            fp.write(json.dumps(line, ensure_ascii=False) + "\n")
    except OSError:
        pass


def emit(result, as_json):
    append_log(result)
    if as_json:
        print(json.dumps(result, ensure_ascii=False))
        return
    print("[ima 每日签到] %s" % result.get("time"))
    for key in ("report", "week", "progress", "detail"):
        if result.get(key):
            print(result[key])
    if result.get("needs_attention"):
        print("需要人工处理：%s" % result.get("hint", ""))
    elif result.get("retry_next_run"):
        print("本轮未完全成功，下个排程会自动补领（日签幂等，不会重复到账）")


def post_resilient(url, body, headers, retries=MAX_RETRIES, delay=None, sleep=None):
    """只归一化码 -1（限流/网络）做有限重试；业务码立即返回不重放请求。

    轮换型凭证与签到接口都不适合无脑重试，业务拒绝必须原样交给裁决层。
    返回 (响应, 重试次数)。
    """
    attempts = 0
    wait = RETRY_DELAY if delay is None else delay
    nap = time.sleep if sleep is None else sleep
    while True:
        resp = post_json(url, body, headers)
        if resp.get("code") != CODE_TRANSIENT or attempts >= retries:
            return resp, attempts
        attempts += 1
        nap(wait)


def checkin(args):
    result = {
        "time": stamp(),
        "dry_run": args.dry_run,
        "daily_claimed": False,
        "bonus_claimed": False,
        "retries": 0,
        "messages": [],
    }
    failures = []
    state = load_state()
    fp = None
    expiry = 0
    try:
        cred = load_credentials()
        fp = fingerprint(cred)
        if state.get("fingerprint") and state["fingerprint"] != fp:
            state = {}
            result["messages"].append("检测到账号已更换，重置本地状态")
        token, cred, expiry = refresh_access_token(cred)
        result["credential_expiry"] = expiry or None
        headers = auth_headers(build_cookie(cred, token), token)

        info, n = post_resilient(ACTIVITY_INFO_URL, {}, headers)
        result["retries"] += n
        if info.get("code") != CODE_OK:
            raise RuntimeError("查询活动失败 code=%s msg=%s" % (info.get("code"), info.get("msg")))

        points_before = info.get("total_reward_points")
        today = find_item(info, "今日")
        if today is None:
            raise RuntimeError("接口未返回「今日」条目，活动可能已改版，请人工核对客户端")

        # 1) 日常签到：只认业务码，绝不用文案启发式判「已签到」
        status = today.get("status")
        daily_newly = False
        if status == STATUS_AVAILABLE:
            if args.dry_run:
                result["messages"].append("今天可签到（dry-run，未执行）")
            else:
                resp, n = post_resilient(CHECK_IN_URL, {"type": CHECKIN_DAILY}, headers)
                result["retries"] += n
                code = resp.get("code")
                if code == CODE_OK:
                    daily_newly = True
                    result["daily_claimed"] = True
                    result["daily_reward"] = reward_of(resp)
                    result["messages"].append("签到成功%s" % (
                        "，+%s 算力" % result["daily_reward"] if result["daily_reward"] else ""))
                elif code == CODE_ALREADY_CHECKED_IN:
                    result["messages"].append("今日已签到（幂等放行）")
                else:
                    failures.append("每日签到被拒 code=%s msg=%s" % (code, resp.get("msg")))
        elif status == STATUS_CLAIMED:
            result["messages"].append("今天已签到")
        else:
            failures.append("今日格状态异常（status=%s %s），需人工核查" % (
                status, STATUS_TEXT.get(status, "未知")))

        # 2) 领取后复核：重拉活动信息，既确认到账，也拿到第 7 天刚解锁的满签格
        refetch_ok = False
        info2, n = post_resilient(ACTIVITY_INFO_URL, {}, headers)
        result["retries"] += n
        if info2.get("code") == CODE_OK:
            refetch_ok = True
            info = info2
        else:
            result["messages"].append("复核活动信息未成功，沿用签到前快照")

        if daily_newly:
            points_after = info.get("total_reward_points")
            if isinstance(points_before, (int, float)) and isinstance(points_after, (int, float)):
                result["verification"] = "OK" if points_after > points_before else "UNCHANGED"
                if points_after <= points_before:
                    result["messages"].append("提示：累计算力未增加，可能服务端统计延迟")
            else:
                result["verification"] = "UNKNOWN"

        # 3) 满签奖励：以服务端 status=3 为唯一信号，不按本地日历锚定周日
        bonus = find_item(info, BONUS_TITLE)
        result["bonus_status"] = bonus.get("status") if bonus else None
        bonus_secured = bool(bonus and bonus.get("status") == STATUS_CLAIMED)
        bonus_ready = bool(bonus and bonus.get("status") == STATUS_AVAILABLE)
        if bonus_ready and not args.dry_run:
            resp, n = post_resilient(CHECK_IN_URL, {"type": CHECKIN_WEEKLY_BONUS}, headers)
            result["retries"] += n
            code = resp.get("code")
            if code == CODE_OK:
                bonus_secured = True
                result["bonus_claimed"] = True
                result["bonus_reward"] = reward_of(resp)
                result["messages"].append("满签奖励已领取%s" % (
                    "，+%s 算力" % result["bonus_reward"] if result["bonus_reward"] else ""))
            elif code == CODE_NOT_FULL_WEEK:
                result["messages"].append("满签奖励未到条件（本周未签满）")
            elif code == CODE_ALREADY_CHECKED_IN:
                bonus_secured = True
                result["messages"].append("满签奖励本期已领取")
            else:
                # 未知拒绝（含限流）≠ 核实不可领，判失败交下轮补领；
                # 日签收益已入账且幂等，重试不会重复到账。
                failures.append("满签奖励试领未成功 code=%s，下轮自动补领" % code)
        elif bonus_ready and args.dry_run:
            result["messages"].append("满签奖励可领取（dry-run，未执行）")

        if (not refetch_ok and daily_newly and bonus is not None
                and not bonus_secured and bonus.get("status") != STATUS_CLAIMED):
            failures.append("复核失败且满签奖励可能已解锁，下轮自动补领")

        result["checkin_days"] = info.get("checkin_days")
        result["total_reward_points"] = info.get("total_reward_points")
        result["week"] = "本周进度: %s" % week_summary(info)
        result["progress"] = "累计已签到 %s 天，共 %s 算力" % (
            info.get("checkin_days"), info.get("total_reward_points"))
        result["detail"] = " | ".join(result["messages"])

        if failures:
            result["result"] = "PARTIAL" if (result["daily_claimed"] or result["bonus_claimed"]) else "ERROR"
            result["report"] = result["detail"] + "；" + "；".join(failures)
            result["retry_next_run"] = True
            result["hint"] = "下个排程（07:10 / 21:10）会自动补领"
        else:
            result["result"] = "CLAIMED" if (result["daily_claimed"] or result["bonus_claimed"]) else "ALREADY"
            result["report"] = result["detail"]

    except AuthExpired as exc:
        result.update({
            "result": "NEED_AUTH",
            "report": "凭证已失效：%s" % redact(exc),
            "needs_attention": True,
            "hint": "运行 python3 ima_auth.py 重新微信扫码（约 10 秒）",
        })
    except FileNotFoundError as exc:
        result.update({
            "result": "NEED_AUTH",
            "report": redact(exc),
            "needs_attention": True,
            "hint": "运行 python3 ima_auth.py 微信扫码授权一次",
        })
    except Exception as exc:  # noqa: BLE001 - 定时任务必须把异常变成可读日志，不能静默退出
        result.update({
            "result": "ERROR",
            "report": "%s: %s" % (type(exc).__name__, redact(exc)),
            "needs_attention": True,
            "hint": "查看 signin.log，或先跑 --dry-run 复查",
        })

    # 状态落盘：连续失败计数、上次成功日、凭证有效期证据、账号指纹。
    # dry-run 不写，避免「只查询」把失败计数清零。
    if not args.dry_run:
        state["fingerprint"] = fp or state.get("fingerprint", "")
        state["last_run"] = stamp()
        if result.get("result") in SUCCESS_RESULTS:
            state["last_success"] = today_cst()
            state["consecutive_failures"] = 0
        else:
            state["consecutive_failures"] = int(state.get("consecutive_failures") or 0) + 1
        if expiry:
            state["credential_expiry"] = expiry
        state["last_points"] = result.get("total_reward_points")
        save_state(state)
        result["last_success"] = state.get("last_success")
        result["consecutive_failures"] = state["consecutive_failures"]

    for key in ("report", "detail"):
        if result.get(key):
            result[key] = redact(result[key])
    emit(result, args.json)
    return 0 if result.get("result") in SUCCESS_RESULTS else 1


def main():
    parser = argparse.ArgumentParser(description="ima 每日登录福利自动签到")
    parser.add_argument("--doctor", action="store_true", help="离线自检，不联网")
    parser.add_argument("--probe-local", action="store_true", help="只读探测本机客户端登录态")
    parser.add_argument("--dry-run", action="store_true", help="只查询，不领取")
    parser.add_argument("--json", action="store_true", help="一行 JSON 输出")
    args = parser.parse_args()

    if args.doctor:
        out = doctor()
        print(json.dumps(out, ensure_ascii=False))
        return 0 if out.get("result") in ("OK", "WARN") else 1
    if args.probe_local:
        print(json.dumps(probe_local(), ensure_ascii=False))
        return 0
    return checkin(args)


if __name__ == "__main__":
    sys.exit(main())
