#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Qoder 国际版每日 Credits 领取（macOS）

为什么需要单独的脚本
--------------------
国际版（openapi.qoder.sh）的 /sash/api/v1/me/campaigns 对请求方做了差异化
下发：不带客户端那组 ``cosy-machine*`` 头时，服务端只返回 VIEW_DETAILS 类活动，
每日 100 Credits 的 CLAIM_BENEFIT 活动被过滤掉，领取接口也会回 409
INTERNAL_ERROR。带上这组头后一切正常（已实测：列表出现活动、领取返回 200）。

设备指纹最早靠抓包复用一次机器配置；2026-10-27 起改为按账号 uid 稳定派生
（见 derive_profile）：服务端只把这些值当设备标识、不做签名校验，实测自行
派生与真实抓取的返回完全一致，于是不再依赖「客户端一重启抓包值就失效」的
脆弱流程。旧配置 ``~/.qoder-intl-machine.json`` 仅作兼容保留，抓包脚本见
qoder-capture-intl-headers.sh。

排程契约（launchd 任务 qoder-daily-credits）
------------------------------------------
活动常在 10:00 之后才下发（10-27 实测 10:05 无、11:05 有；11-05 的
2000 Credits 是 11-05 ~ 11-08 的跨天窗口，并非历史上的窄窗口）。因此
10:05 / 11:05 / 23:05 三趟保持不动：
  * 保留 23:05，兜住当天晚发布的活动；
  * 不必加趟，晚发布由后续趟自然兜住；
  * 单趟内的网络抖动由本脚本的 RETRY_DELAYS 自愈，不依赖下一趟；
  * NETWORK 属于 needs_attention=true，巡检能直接看出哪趟真漏了。

修复记录（2026-11-10）
----------------------
11-09 白天 10:05 / 11:05 两趟都报 INACTIVE（campaign_count=1），但同一个
每日 100 Credits 活动在客户端里可见、在 23:05 趟也能读到，用户只能手动领取。
对照社区 qoder2api-hub 的 CHANGELOG 与 qoder_tasks.py 定位到两处口径问题：
  * #25：intl 端官方可能把活动的 actionType 从 CLAIM_BENEFIT 降级成
    VIEW_DETAILS（已领取后尤其常见）。死认 actionType 会把真实活动过滤掉，
    于是「列表里有活动」被误报成「没有活动」。归类改为看奖励本身：
    有 benefit.amount > 0，或 actionType == CLAIM_BENEFIT。
  * #130：GET /me/campaigns 实测 10 次里 2 次返回空 / 无每日活动（列表抖动），
    一次空结果就结束本轮会让当天整轮签到丢掉。增加 0.8s / 2.0s 两次重查，
    拿到每日活动即停；网络与鉴权错误仍走原有错误路径。
另补齐官方桌面端 User-Agent: Qoder（v1.1.1 指出缺桌面头时服务端会返回空
活动列表）。设备指纹派生、排程、POST 领取不重试的语义均未改动。
参考：shuishuipingan/qoder2api-hub（仅借鉴结论与判据，未搬代码）。

用法
----
    QODER_TOKEN=<token> python3 qoder-intl-claim.py [--dry-run]

    --dry-run  只查询不领取
    --machine-profile PATH   指定机器配置路径

输出为单行 JSON（与 qoder_signin.py 的结果字段保持一致），便于日志分析。
"""

import argparse
import base64
import hashlib
import json
import os
import platform
import plistlib
import socket
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime

BASE = os.environ.get("QODER_BASE_URL", "https://openapi.qoder.sh").rstrip("/")
CAMPAIGNS = "/sash/api/v1/me/campaigns"
PROFILE_DEFAULT = os.path.expanduser("~/.qoder-intl-machine.json")
TIMEOUT = 20

# 与上游 qoder_signin.py 对齐：只重试网络层错误 / 429 / 5xx，退避 5/15/30 秒。
# 401/403/业务 4xx 重试不会变好。写操作（POST claim）一律不重试。
RETRY_DELAYS = (5, 15, 30)
# 列表抖动重查：查询本身成功、但归类后没有每日 Credits 活动时再查两次。
# 与 RETRY_DELAYS 分工不同：那个治网络错误，这个治「服务端偶发少下发活动」。
LIST_RETRY_DELAYS = (0.8, 2.0)
# 官方桌面端 UA；国际版活动平台靠它 + cosy-* 头区分客户端请求（社区 v1.1.1）。
CLIENT_UA = "Qoder"
# 单趟总预算；封装器还要串行跑 CN 版，留足时间给解释器启动与收尾。
BUDGET_SECONDS = 240.0
_started_at = time.monotonic()


def emit(payload):
    sys.stdout.write(json.dumps(payload, ensure_ascii=False) + "\n")


# 设备指纹来源，由 main() 设置，便于在日志里区分「派生」与「旧版抓取」
_PROFILE_SOURCE = [None]


# 巡检口径以 needs_attention 为准：false 一律算正常。NETWORK 必须标 true，
# 否则「查询根本没发出去」会被误判成当天正常；INACTIVE 保持 false —— 列表无
# 活动通常是活动尚未发布，不是故障。
ATTENTION_RESULTS = (
    "AUTH_ERROR", "AUTH_REJECTED", "FORBIDDEN", "ERROR", "NETWORK",
    "MACHINE_PROFILE_MISSING", "MACHINE_PROFILE_INVALID")


def result(kind, report, **extra):
    payload = {"result": kind, "report": report,
               "needs_attention": kind in ATTENTION_RESULTS}
    payload.update(extra)
    if _PROFILE_SOURCE[0]:
        payload.setdefault("machine_source", _PROFILE_SOURCE[0])
    return payload


def fmt_window(campaign):
    def f(ts):
        try:
            return datetime.fromtimestamp(int(ts)).strftime("%m-%d %H:%M")
        except Exception:
            return "?"
    return "%s ~ %s" % (f(campaign.get("startAt")), f(campaign.get("endAt")))


def _derive_uuid(uid, salt):
    """由 uid + salt 稳定派生一个 UUIDv4 形状的标识。

    与 qoder2api-hub 的 qoder_fingerprint.derive_id 同构：md5 前 12 位 +
    版本位 "4" + 变体位 "a"。同一账号每次都得到相同值，等价于「一台固定设备」。
    """
    digest = hashlib.md5(("%s:%s" % (salt, uid)).encode("utf-8")).hexdigest()
    digest = digest[:12] + "4" + digest[13:16] + "a" + digest[17:]
    return "%s-%s-%s-%s-%s" % (digest[0:8], digest[8:12], digest[12:16],
                               digest[16:20], digest[20:32])


def _derive_machine_token(uid):
    """派生 cosy-machinetoken：sha512 + base64url，取前 43 字符。"""
    raw = hashlib.sha512(("machinetoken:%s" % uid).encode("utf-8")).digest()
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")[:43]


def _app_version():
    """从客户端 Info.plist 读版本号（读不到就退回已知版本）。"""
    try:
        with open("/Applications/Qoder.app/Contents/Info.plist", "rb") as handle:
            data = plistlib.load(handle)
        version = str(data.get("CFBundleShortVersionString") or "").strip()
        if version:
            return version
    except Exception:
        pass
    return "0.4.11"


def derive_profile(uid):
    """按 uid 稳定派生国际版所需的 cosy-* 请求头。

    为什么不再抓包：服务端只是把这些值当作「设备标识」用于风控分组，
    并不做密码学校验（实测自行派生与真实抓取得到的返回完全一致：
    3 项活动、可领取、可写入）。既然能稳定派生，就不必依赖「客户端重启后
    旧令牌失效、必须重新抓取」的脆弱流程。
    """
    machine_type = _derive_uuid(uid, "machinetype").replace("-", "")[:18]
    return {
        "cosy-clienttype": "10",
        "cosy-version": _app_version(),
        "cosy-machineos": "aarch64_darwin" if platform.machine() == "arm64"
                          else "x86_64_darwin",
        "cosy-machinehostname": socket.gethostname(),
        "cosy-machineid": _derive_uuid(uid, "machine"),
        "cosy-machinecode": machine_type,
        "cosy-machinetype": machine_type,
        "cosy-machinetoken": _derive_machine_token(uid),
    }


def load_profile(path):
    """兼容旧版抓包得到的机器配置（仅在拿不到 uid 时使用）。"""
    if not os.path.exists(path):
        return None, "缺少机器配置 %s（或设置 QODER_INTL_UID 后自动派生）" % path
    try:
        with open(path, encoding="utf-8") as handle:
            profile = json.load(handle)
    except Exception as exc:
        return None, "机器配置解析失败：%s" % exc
    if not isinstance(profile, dict) or not profile.get("cosy-machinetoken"):
        return None, "机器配置缺少 cosy-machinetoken"
    return profile, None


def _remaining():
    return BUDGET_SECONDS - (time.monotonic() - _started_at)


def _request_once(url, headers, method):
    req = urllib.request.Request(url, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:
            body = resp.read().decode("utf-8", "replace")
            try:
                return resp.getcode(), json.loads(body)
            except ValueError:
                return resp.getcode(), {"raw": body[:300]}
    except urllib.error.HTTPError as exc:
        # 连接中断时读错误体本身也可能抛异常；别让一次抖动把整趟打成 traceback
        try:
            body = exc.read().decode("utf-8", "replace")
        except Exception:
            return exc.code, {"error": "error body unreadable"}
        try:
            return exc.code, json.loads(body)
        except ValueError:
            return exc.code, {"raw": body[:300]}
    except Exception as exc:  # 网络层错误
        return 0, {"error": str(exc)}


def request(url, headers, method="GET", retry=True):
    """发一次 HTTP；retry=True 时按 RETRY_DELAYS 退避重试。

    只覆盖网络层错误（code=0）、429 与 5xx；401/403/业务 4xx 重试不会变好。
    查活动列表走重试，领奖的 POST 必须传 retry=False —— 服务端可能已入账
    而响应丢失，重试等于重复写。预算不足时立即返回当前结果，不拖累整趟。
    """
    attempt = 0
    while True:
        code, payload = _request_once(url, headers, method)
        retryable = code == 0 or code == 429 or 500 <= code < 600
        if not (retry and retryable) or attempt >= len(RETRY_DELAYS):
            return code, payload
        delay = RETRY_DELAYS[attempt]
        if _remaining() <= delay + TIMEOUT:
            return code, payload
        time.sleep(delay)
        attempt += 1


def active(campaign, now):
    try:
        return int(campaign.get("startAt", 0)) <= now <= int(campaign.get("endAt", 0))
    except (TypeError, ValueError):
        return True


def benefit_amount(campaign):
    """奖励额度；纯详情类活动没有 benefit，返回 0。"""
    benefit = campaign.get("benefit")
    if not isinstance(benefit, dict):
        return 0.0
    try:
        return float(benefit.get("amount") or 0)
    except (TypeError, ValueError):
        return 0.0


def is_daily_credits(campaign):
    """是否每日 Credits 活动（只看奖励本身，不单看 actionType）。

    社区 #25 实测：intl 端领取后官方会把活动 actionType 降成 VIEW_DETAILS，
    死认 CLAIM_BENEFIT 会把真实活动过滤掉、误报「列表里没有活动」。
    有实际奖励额度即算每日活动；CLAIM_BENEFIT 作为旧口径兼容保留。
    纯详情类活动既无 benefit 也不是 CLAIM_BENEFIT，会被正确排除。
    """
    if benefit_amount(campaign) > 0:
        return True
    return str(campaign.get("actionType") or "") == "CLAIM_BENEFIT"


def fetch_campaigns(headers):
    """查活动列表；没有每日 Credits 活动时做短退避重查。

    只重查「HTTP 200 但归类后没有每日活动」这一种（社区 #130 实测约 2/10
    概率列表抖动）。网络/鉴权错误不在此重试，交回 main() 既有错误路径。
    返回 (code, payload, list_retries)。
    """
    retries = 0
    for delay in (None,) + LIST_RETRY_DELAYS:
        if delay is not None:
            if _remaining() <= delay + TIMEOUT:
                break
            time.sleep(delay)
            retries += 1
        code, payload = request(BASE + CAMPAIGNS, headers)
        if code != 200 or not isinstance(payload, dict):
            return code, payload, retries
        rows = [c for c in (payload.get("campaigns") or []) if isinstance(c, dict)]
        if any(is_daily_credits(c) for c in rows):
            return code, payload, retries
    return code, payload, retries


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--machine-profile", default=PROFILE_DEFAULT)
    args = parser.parse_args()

    token = os.environ.get("QODER_TOKEN", "").strip()
    if not token:
        emit(result("AUTH_ERROR", "未提供 QODER_TOKEN"))
        return 1

    # 优先用 uid 稳定派生设备指纹；拿不到 uid 才退回旧版抓包配置。
    uid = os.environ.get("QODER_INTL_UID", "").strip()
    if uid:
        profile = derive_profile(uid)
        profile_source = "derived"
    else:
        profile, err = load_profile(args.machine_profile)
        if profile is None:
            kind = "MACHINE_PROFILE_MISSING" if "缺少" in err else "MACHINE_PROFILE_INVALID"
            emit(result(kind, err))
            return 1
        profile_source = "captured"
    _PROFILE_SOURCE[0] = profile_source

    headers = {"Authorization": "Bearer " + token, "Accept": "application/json",
               "User-Agent": CLIENT_UA}
    headers.update(profile)

    code, payload, list_retries = fetch_campaigns(headers)
    if code == 401:
        emit(result("AUTH_REJECTED", "登录态被服务端拒绝（HTTP 401），请打开 Qoder 国际版重新登录", http=code))
        return 1
    if code == 403:
        emit(result("FORBIDDEN", "查询被拒绝（HTTP 403），请稍后重试", http=code))
        return 1
    if code == 0:
        emit(result("NETWORK", "网络请求失败：%s" % str(payload.get("error"))[:120], http=0))
        return 1
    if code != 200 or not isinstance(payload, dict):
        emit(result("ERROR", "查询活动失败：HTTP %s" % code, http=code))
        return 1

    campaigns = [c for c in (payload.get("campaigns") or []) if isinstance(c, dict)]
    daily = [c for c in campaigns if c.get("actionType") == "CLAIM_BENEFIT"]
    now = time.time()
    todo = [c for c in daily if c.get("claimStatus") == "CLAIMABLE" and active(c, now)]
    done = [c for c in daily if c.get("claimStatus") == "CLAIMED"]

    if not daily:
        # 实测：活动经常在 10:00 之后才发布（10-27 是 10:05 无、11:05 有），
        # 所以「列表没有」多数是发布时机问题，不能直接断定机器配置失效。
        emit(result(
            "INACTIVE",
            "当前列表里没有每日 Credits 活动（可能尚未发布或已结束；"
            "若连续多天如此再考虑重抓机器配置）",
            http=code,
            campaign_count=len(campaigns),
            machine_profile=os.path.basename(args.machine_profile)))
        return 0

    if not todo:
        target = done[-1] if done else daily[-1]
        amount = (target.get("benefit") or {}).get("amount")
        emit(result("ALREADY",
                    "本周期已领取 %s Credits（%s，窗口 %s）" % (
                        amount, target.get("campaignKey"), fmt_window(target)),
                    http=code, campaign=target.get("campaignKey"),
                    credits=amount, window=fmt_window(target)))
        return 0

    if args.dry_run:
        emit(result("DRY_RUN", "可领取 %d 个活动（未执行）" % len(todo),
                    http=code, campaign=todo[0].get("campaignKey")))
        return 0

    total, claimed_any, last = 0, False, None
    for campaign in todo:
        url = "%s%s/%s/claim" % (BASE, CAMPAIGNS, campaign.get("campaignId"))
        # 写操作不重试：若服务端已处理而响应超时，重试可能重复计数
        ccode, cpayload = request(url, headers, method="POST", retry=False)
        ok = ccode == 200 and isinstance(cpayload, dict) and cpayload.get("status") == "CLAIMED"
        if ok:
            amount = (cpayload.get("benefit") or {}).get("amount") or 0
            total += int(amount)
            claimed_any = claimed_any or not cpayload.get("replayed")
            last = campaign
        else:
            emit(result("ERROR",
                        "领取失败：HTTP %s %s" % (ccode, str(cpayload)[:120]),
                        http=ccode, campaign=campaign.get("campaignKey")))
            return 1

    if claimed_any:
        emit(result("CLAIMED", "成功领取 %d Credits（%s），领取后 30 天有效" % (
            total, last.get("campaignKey")),
            http=200, campaign=last.get("campaignKey"), credits=total,
            window=fmt_window(last)))
    else:
        emit(result("ALREADY", "本周期已领取（服务端回放），无重复发放",
                    http=200, campaign=last.get("campaignKey"), credits=total,
                    window=fmt_window(last)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
