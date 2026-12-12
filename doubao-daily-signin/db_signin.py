#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""豆包「天天领额度」· 自动签到主脚本（macOS）。

    python3 db_signin.py --doctor     离线自检（不联网、不签到）
    python3 db_signin.py --probe      逐个 profile 验证登录态（只读）
    python3 db_signin.py --dry-run    只查询状态，不签到
    python3 db_signin.py              正常签到
    python3 db_signin.py --json       一行 JSON 输出（launchd 用）

设计约定
--------
1. 幂等：先查活动详情，`daily_checkin.checked_in_today == true` 直接放行，
   不重复发签到请求；即使发了，服务端也会回 `idempotent: true`。
2. 只认业务码与 status：签到成功看 `code == 0`，里程碑领取看 `task_status == 2`，
   绝不从文案里猜「是不是已经签过了」。
3. 领取后复核：签到/领奖后重拉详情，比对累计额度，输出 verification。
4. 失败如实判失败：被拒、状态异常一律退出非 0 并标记 PARTIAL，
   交给下个排程（07:20 / 21:20）幂等补领，不做静默成功。
5. 登录态从本机客户端 Cookie 库读，不抓包、不开调试端口、不外传凭据。
"""
import argparse
import json
import shutil
import sys
import tempfile
import time
from pathlib import Path

from db_common import (
    AUTH_CODES,
    CHECKIN_URL,
    CLAIM_URL,
    CLIENT_DIR,
    CODE_NO_ACTIVITY,
    CODE_OK,
    CODE_SIGNIN_CLOSED,
    CODE_TRANSIENT,
    DETAIL_URL,
    GROUP_CODE,
    IDENTITY_URL,
    REPORT_URL,
    KeychainError,
    api_url,
    build_cookie_header,
    claimable_milestones,
    client_running,
    cookie_db_path,
    cookie_fingerprint,
    derive_key,
    get_json,
    keychain_available,
    keychain_secret,
    load_profile_cookies,
    load_state,
    milestones,
    post_json,
    profile_dirs,
    progress_text,
    redact,
    save_state,
    signin_state,
    stamp,
    today_cst,
    total_amount,
)

HERE = Path(__file__).resolve().parent
LOG_FILE = HERE / "signin.log"
MAX_RETRIES = 2          # 仅对网络/限流失败重试
RETRY_DELAY = 20         # 秒；launchd 双跑本身是第二层兜底
MAX_CLAIM_ROUNDS = 5
SUCCESS_RESULTS = ("OK", "CLAIMED", "ALREADY")
# 已知且用户已决定不手动补领的活动侧状态：如实记日志，但不算失败、
# 不累加连续失败、不触发巡检告警。活动若恢复，下一趟会自动重新签到。
QUIET_RESULTS = ("NO_ACTIVITY", "SIGNIN_CLOSED")


class NeedAuthError(RuntimeError):
    """本机没有可用登录态，需要用户打开客户端重新登录。"""


# ────────────────────────────── 输出 ──────────────────────────────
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
    print("[豆包 天天领额度] %s" % result.get("time"))
    for key in ("report", "progress", "week", "detail"):
        if result.get(key):
            print(result[key])
    if result.get("needs_attention"):
        print("需要人工处理：%s" % result.get("hint", ""))
    elif result.get("retry_next_run"):
        print("本轮未完全成功，下个排程会自动补领（签到幂等，不会重复到账）")


def post_resilient(url, body, cookie_header, retries=MAX_RETRIES, delay=None, sleep=None):
    """只对归一化码 -1（网络/限流）做有限重试；业务码原样返回不重放。

    返回 (响应, 重试次数)。
    """
    attempts = 0
    wait = RETRY_DELAY if delay is None else delay
    nap = time.sleep if sleep is None else sleep
    while True:
        resp = post_json(url, body, cookie_header)
        if resp.get("code") != CODE_TRANSIENT or attempts >= retries:
            return resp, attempts
        attempts += 1
        nap(wait)


# ────────────────────────────── 登录态 ──────────────────────────────
def _primary_key():
    _svc, secret = keychain_secret()
    return derive_key(secret)


def resolve_session(state, need_detail=True):
    """挑一个能用（或至少能读出 cookie）的 profile。

    返回 (profile_name, cookie_header, detail 或 None, notes)。
    顺序上优先沿用上次成功的 profile，省掉无谓的无效请求。
    """
    if not CLIENT_DIR.is_dir():
        raise NeedAuthError("找不到豆包客户端数据目录，请先安装并登录豆包客户端")
    key = _primary_key()

    preferred = state.get("profile") or ""
    names = [p.name for p in profile_dirs() if cookie_db_path(p)]
    if not names:
        raise NeedAuthError("客户端目录里没有 Cookies 库，请打开豆包客户端登录一次")
    names.sort(key=lambda n: (n != preferred, n != "Default", n))

    notes = []
    tmpdir = Path(tempfile.mkdtemp(prefix="db-signin-"))
    try:
        for name in names:
            profile = CLIENT_DIR / name
            cookies = load_profile_cookies(profile, key, tmpdir)
            header = build_cookie_header(cookies)
            if not header:
                notes.append("%s: 无可解密 cookie" % name)
                continue
            if not need_detail:
                return name, header, None, notes
            resp = post_json(api_url(DETAIL_URL), {"campaign_group_code": GROUP_CODE}, header)
            code = resp.get("code")
            if code == CODE_OK and isinstance(resp.get("data"), dict):
                if name != preferred:
                    notes.append("使用 profile %s" % name)
                return name, header, resp["data"], notes
            notes.append("%s: code=%s %s" % (name, code, redact(resp.get("msg") or "登录态无效", 80)))
            if code not in AUTH_CODES and code != CODE_TRANSIENT:
                # 非鉴权类错误（例如活动参数变更）也要暴露出来，不能吞成 NEED_AUTH
                notes.append("%s: 非鉴权错误，活动接口可能已改版" % name)
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)
    raise NeedAuthError("；".join(notes) or "没有可用的登录态")


def refetch_detail(cookie_header, result):
    resp, n = post_resilient(api_url(DETAIL_URL), {"campaign_group_code": GROUP_CODE}, cookie_header)
    result["retries"] += n
    if resp.get("code") == CODE_OK and isinstance(resp.get("data"), dict):
        return resp["data"]
    result["messages"].append("复核活动详情未成功 code=%s" % resp.get("code"))
    return None


def fetch_identity(cookie_header):
    """只读账号信息，用于账号展示；失败不影响签到。"""
    resp = get_json(api_url(IDENTITY_URL), cookie_header)
    data = resp.get("data") or {}
    if not isinstance(data, dict):
        return {}
    uid = data.get("user_id_str") or data.get("user_id")
    name = data.get("name") or data.get("screen_name")
    out = {}
    if uid:
        out["uid"] = str(uid)
    if name:
        out["name"] = redact(str(name), 24)
    return out


# ────────────────────────────── 自检 / 探测 ──────────────────────────────
def doctor():
    """纯本地自检：钥匙串、客户端目录、Cookie 库、解密能力、历史状态。绝不联网。"""
    out = {
        "result": "OK",
        "time": stamp(),
        "python": sys.version.split()[0],
        "client_dir": str(CLIENT_DIR),
        "issues": [],
    }
    state = load_state()
    out["last_success"] = state.get("last_success")
    out["consecutive_failures"] = int(state.get("consecutive_failures") or 0)
    if out["consecutive_failures"] >= 3:
        out["result"] = "WARN"
        out["issues"].append("已连续失败 %d 次，检查日志与登录态" % out["consecutive_failures"])

    svc = keychain_available()
    out["keychain_entry"] = svc
    if not svc:
        out["result"] = "NEED_AUTH"
        out["issues"].append("钥匙串里没有豆包 Safe Storage 条目，无法解密 Cookie")

    if not CLIENT_DIR.is_dir():
        out["result"] = "NEED_AUTH"
        out["issues"].append("未安装豆包客户端（%s）" % CLIENT_DIR)
        out["report"] = "；".join(out["issues"])
        return out

    profiles = []
    decrypted_ok = 0
    key = None
    try:
        key = _primary_key()
    except KeychainError as exc:
        out["issues"].append(str(exc))

    tmpdir = Path(tempfile.mkdtemp(prefix="db-doctor-"))
    try:
        for entry in profile_dirs():
            db = cookie_db_path(entry)
            if not db:
                continue
            item = {"profile": entry.name, "cookie_db": str(db)}
            if key is not None:
                cookies = load_profile_cookies(entry, key, tmpdir)
                item["cookies"] = len(cookies)
                item["has_session"] = bool(cookies.get("sessionid"))
                if cookies.get("sessionid"):
                    decrypted_ok += 1
            profiles.append(item)
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)

    out["profiles"] = profiles
    if not profiles:
        out["result"] = "NEED_AUTH"
        out["issues"].append("没有可读的 Cookies 库，请打开豆包客户端登录一次")
    elif key is not None and not decrypted_ok:
        out["result"] = "NEED_AUTH"
        out["issues"].append("所有 profile 都解不出 sessionid，登录态已失效或加密方式变了")

    out["last_checkin_date"] = state.get("last_checkin_date")
    out["total_amount"] = state.get("total_amount")
    out["report"] = ("登录态就绪，可以自动签到" if not out["issues"]
                     else "；".join(out["issues"]))
    return out


def probe():
    """逐个 profile 打一次只读详情请求，报告哪个 profile 的会话有效。"""
    out = {"result": "OK", "time": stamp(), "profiles": [], "notes": []}
    if not CLIENT_DIR.is_dir():
        out.update({"result": "NEED_AUTH", "report": "未安装豆包客户端"})
        return out
    try:
        key = _primary_key()
    except KeychainError as exc:
        out.update({"result": "NEED_AUTH", "report": redact(exc)})
        return out

    tmpdir = Path(tempfile.mkdtemp(prefix="db-probe-"))
    try:
        for entry in profile_dirs():
            if not cookie_db_path(entry):
                continue
            cookies = load_profile_cookies(entry, key, tmpdir)
            header = build_cookie_header(cookies)
            item = {"profile": entry.name, "cookies": len(cookies),
                    "has_session": bool(cookies.get("sessionid"))}
            if header:
                resp = post_json(api_url(DETAIL_URL), {"campaign_group_code": GROUP_CODE}, header)
                item["code"] = resp.get("code")
                if resp.get("code") == CODE_OK:
                    detail = resp.get("data") or {}
                    item["valid"] = True
                    item["total_amount"] = total_amount(detail)
                    item["progress"] = progress_text(detail)
                else:
                    item["valid"] = False
                    item["msg"] = redact(resp.get("msg") or "", 80)
            else:
                item["valid"] = False
            out["profiles"].append(item)
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)

    valid = [p["profile"] for p in out["profiles"] if p.get("valid")]
    if valid:
        out["report"] = "有效会话：%s" % ", ".join(valid)
    else:
        out["result"] = "NEED_AUTH"
        out["report"] = "没有有效会话，请打开豆包客户端重新登录"
    return out


# ────────────────────────────── 签到主流程 ──────────────────────────────
def claim_milestones(cookie_header, detail, result, failures, dry_run):
    """领取所有 task_status=2 的里程碑，返回 (最新 detail, 已领列表)。

    领取后立刻重拉详情确认 status 变 3；biz_error（确认中）留待下轮，不当失败。
    """
    claimed = []
    tried = set()
    for _ in range(MAX_CLAIM_ROUNDS):
        pending = [m for m in claimable_milestones(detail) if m["code"] not in tried]
        if not pending:
            break
        target = pending[0]
        tried.add(target["code"])
        if dry_run:
            result["messages"].append("里程碑 %s 点可领取（dry-run，未执行）" % target["threshold"])
            break
        resp, n = post_resilient(
            api_url(CLAIM_URL),
            {"campaign_group_code": GROUP_CODE, "campaign_item_code": target["code"]},
            cookie_header,
        )
        result["retries"] += n
        code = resp.get("code")
        if code in AUTH_CODES:
            raise NeedAuthError("领取奖励时登录态失效 code=%s" % code)
        if code != CODE_OK:
            failures.append("里程碑 %s 点领取被拒 code=%s msg=%s"
                            % (target["threshold"], code, resp.get("msg")))
            break
        data = resp.get("data") or {}
        biz = data.get("biz_error") if isinstance(data, dict) else None
        if biz:
            result["milestone_pending"] = True
            result["messages"].append("里程碑 %s 点：%s（下轮再确认）"
                                      % (target["threshold"],
                                         redact(biz.get("message") or "领取结果确认中", 60)))
            break
        claimed.append({"threshold": target["threshold"], "reward": target["reward"]})
        result["messages"].append("里程碑 %s 点已领取%s" % (
            target["threshold"], "，+%s 额度" % target["reward"] if target.get("reward") else ""))
        fresh = refetch_detail(cookie_header, result)
        if fresh is None:
            break
        detail = fresh
    return detail, claimed


def checkin(args):
    result = {
        "time": stamp(),
        "dry_run": args.dry_run,
        "daily_claimed": False,
        "milestones_claimed": [],
        "retries": 0,
        "messages": [],
    }
    failures = []
    state = load_state()
    fingerprint = None

    try:
        profile, header, detail, notes = resolve_session(state)
        result["profile"] = profile
        if notes:
            result["notes"] = notes

        identity = fetch_identity(header)
        if identity.get("name"):
            result["account"] = identity["name"]
        fingerprint = cookie_fingerprint(header)
        result["fingerprint"] = fingerprint
        if state.get("fingerprint") and state["fingerprint"] != fingerprint:
            state = {}
            result["messages"].append("检测到账号已更换，重置本地状态")

        before_state = signin_state(detail)
        if before_state is None:
            raise RuntimeError("活动详情里没有「每日签到」任务，活动可能已改版，请人工核对客户端")
        total_before = total_amount(detail)
        result["total_before"] = total_before

        # 1) 每日签到（真实前端顺序：先上报卡片点击，再调 checkin）
        if before_state["checked_in_today"]:
            result["messages"].append("今天已签到")
        elif args.dry_run:
            result["messages"].append("今天可签到（dry-run，未执行）")
        else:
            try:
                rresp, rn = post_resilient(api_url(REPORT_URL), {
                    "event_type": "click",
                    "biz_event_name": "daily_signin",
                    "biz_params": {
                        "campaign_code": "daily_signin",
                        "campaign_group_code": GROUP_CODE,
                    },
                    "card_event": {"card_group_id": "",
                                   "campaign_code": "daily_signin"},
                }, header)
                result["retries"] += rn
            except Exception:
                pass  # 上报失败不阻断，checkin 自己会报拒绝原因
            resp, n = post_resilient(api_url(CHECKIN_URL), {"scene": GROUP_CODE}, header)
            result["retries"] += n
            code = resp.get("code")
            if code in AUTH_CODES:
                raise NeedAuthError("签到时登录态失效 code=%s" % code)
            if code == CODE_SIGNIN_CLOSED:
                # 平台临时拒绝（灰度/风控/时段）：登录态正常，等下趟重试。
                # 复核一次详情：若已翻转已签则按已签处理，不算失败。
                result["signin_closed"] = True
                result["messages"].append(
                    "平台临时拒绝签到 code=%s（登录态正常，等下趟重试）" % code)
            elif code != CODE_OK:
                failures.append("签到被拒 code=%s msg=%s" % (code, resp.get("msg")))
            else:
                data = resp.get("data") or {}
                idempotent = data.get("idempotent") is True or data.get("checked_in") is False
                reward = data.get("reward_amount")
                if idempotent:
                    result["messages"].append("今日已签到（服务端幂等放行）")
                else:
                    result["daily_claimed"] = True
                    result["daily_reward"] = reward
                    result["continuous_days"] = data.get("continuous_days")
                    result["checkin_date"] = data.get("checkin_date")
                    result["messages"].append("签到成功%s" % (
                        "，+%s 额度" % reward if reward else ""))

        # 2) 复核：重拉详情，既确认到账，也拿到刚解锁的里程碑
        detail2 = refetch_detail(header, result)
        if detail2 is not None:
            detail = detail2
            if result["daily_claimed"]:
                after = total_amount(detail)
                if isinstance(total_before, (int, float)) and isinstance(after, (int, float)):
                    if after > total_before:
                        result["verification"] = "OK"
                    else:
                        result["verification"] = "UNCHANGED"
                        result["messages"].append("提示：累计额度未增加，可能有统计延迟")
                else:
                    result["verification"] = "UNKNOWN"
        else:
            result["verification"] = "UNKNOWN"

        # 3) 里程碑
        detail, claimed = claim_milestones(header, detail, result, failures, args.dry_run)
        result["milestones_claimed"] = claimed
        if claimed:
            detail = refetch_detail(header, result) or detail

        st = signin_state(detail) or before_state
        result["continuous_days"] = result.get("continuous_days") or st.get("continuous_days")
        result["total_amount"] = total_amount(detail)
        result["milestones"] = milestones(detail)
        result["progress"] = progress_text(detail)
        result["detail"] = " | ".join(result["messages"])

        if result.get("signin_closed") and not failures:
            # 平台临时拒绝（710010702）：登录态正常，等下趟重试，不算脚本故障，
            # 也不计入连续失败。复核详情若已翻转已签则按 ALREADY。
            now_state = signin_state(detail) or {}
            if now_state.get("checked_in_today"):
                result["result"] = "ALREADY"
                result["report"] = "今日已签到（710010702 后复核详情已翻转）"
                result["needs_attention"] = False
            else:
                result["result"] = "SIGNIN_CLOSED"
                result["report"] = result["detail"] or "平台临时拒绝签到，等下趟重试"
                result["needs_attention"] = True
                result["retry_next_run"] = True
                result["hint"] = "下个排程（07:20 / 21:20）会自动重试；连续多日 SIGNIN_CLOSED 再人工核对客户端"
        elif failures:
            result["result"] = "PARTIAL" if (result["daily_claimed"] or claimed) else "ERROR"
            result["report"] = result["detail"] + "；" + "；".join(failures)
            result["retry_next_run"] = True
            result["hint"] = "下个排程（07:20 / 21:20）会自动补领"
        elif args.dry_run:
            # 之前 dry-run 明明说「今天可签到」却标成 ALREADY，会误导巡检
            result["result"] = "DRY_RUN"
            result["report"] = result["detail"] or "仅查询，未签到"
        else:
            result["result"] = "CLAIMED" if (result["daily_claimed"] or claimed) else "ALREADY"
            result["report"] = result["detail"] or "已是最新状态"

    except NeedAuthError as exc:
        hint = "打开豆包客户端登录一次，然后重新运行本脚本"
        if client_running():
            # 客户端在跑时最新会话可能只在内存，磁盘 Cookie 滞后，不是真的掉登录
            hint = "豆包客户端正在运行、磁盘上的 Cookie 可能滞后：先完全退出豆包再跑一次；仍失败则重开客户端登录"
        result.update({
            "result": "NEED_AUTH",
            "report": "登录态不可用：%s" % redact(exc, 240),
            "needs_attention": True,
            "hint": hint,
        })
    except KeychainError as exc:
        result.update({
            "result": "NEED_AUTH",
            "report": redact(exc),
            "needs_attention": True,
            "hint": "在终端里跑一次 python3 db_signin.py --doctor，按提示允许钥匙串访问",
        })
    except Exception as exc:  # noqa: BLE001 - 定时任务必须把异常变成可读日志
        result.update({
            "result": "ERROR",
            "report": "%s: %s" % (type(exc).__name__, redact(exc)),
            "needs_attention": True,
            "hint": "查看 signin.log，或先跑 --dry-run 复查",
        })

    if not args.dry_run:
        state["fingerprint"] = fingerprint or state.get("fingerprint", "")
        state["profile"] = result.get("profile") or state.get("profile", "")
        state["last_run"] = stamp()
        if result.get("result") in SUCCESS_RESULTS:
            state["last_success"] = today_cst()
            state["consecutive_failures"] = 0
        elif result.get("result") in QUIET_RESULTS:
            # 已知的活动侧状态不是故障，别把排查时的重试次数滚成雪球
            state["consecutive_failures"] = 0
        else:
            state["consecutive_failures"] = int(state.get("consecutive_failures") or 0) + 1
        if result.get("total_amount") is not None:
            state["total_amount"] = result["total_amount"]
        state["last_checkin_date"] = (result.get("checkin_date")
                                      or state.get("last_checkin_date") or "")
        save_state(state)
        result["last_success"] = state.get("last_success")
        result["consecutive_failures"] = state["consecutive_failures"]

    for key in ("report", "detail", "progress"):
        if result.get(key):
            result[key] = redact(result[key])
    emit(result, args.json)
    # dry-run 是诊断动作；NO_ACTIVITY 是已知且不补领的活动侧状态。
    # 两者都不该让 launchd 记成失败，否则每天两趟都是 exit 1。
    final = result.get("result")
    return 0 if (final in SUCCESS_RESULTS or final in QUIET_RESULTS
                 or final == "DRY_RUN") else 1


def main():
    parser = argparse.ArgumentParser(description="豆包「天天领额度」自动签到")
    parser.add_argument("--doctor", action="store_true", help="离线自检，不联网")
    parser.add_argument("--probe", action="store_true", help="逐个 profile 验证登录态（只读）")
    parser.add_argument("--dry-run", action="store_true", help="只查询，不签到")
    parser.add_argument("--json", action="store_true", help="一行 JSON 输出")
    args = parser.parse_args()

    if args.doctor:
        out = doctor()
        print(json.dumps(out, ensure_ascii=False))
        return 0 if out.get("result") in ("OK", "WARN") else 1
    if args.probe:
        out = probe()
        print(json.dumps(out, ensure_ascii=False))
        return 0 if out.get("result") in ("OK", "WARN") else 1
    return checkin(args)


if __name__ == "__main__":
    sys.exit(main())
