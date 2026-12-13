"""东方财富妙想（ai.eastmoney.com）每日登录奖励。

接口（前端 bundle 实测，基址为 userConfig 生产域名）：
  POST /invResearch/api/clawCredit/dailyGift         领取每日礼包（无 body）
  POST /invResearch/api/clawCredit/getChangeLogs     流水回读（按 sourceType 核对）
  POST /invResearch/api/clawCredit/summary           汇总（余额）

鉴权：Cookie 整串中的 ct/ut 两枚令牌同时以 em_cToken/em_uToken 请求头发出，
另带 em_base_info={"productType":"mx_web"}。响应信封 {code, message, data}，code=0 成功。
流水来源类型：dailyGift（登录奖励，100/天）、mcpDailyGift（MCP 登录奖励，100/天，
访问技能·MCP 页面时发放）。领取后以流水核对，不轻信回执。
"""

from __future__ import annotations

import json

import requests

from dailycheckin import CheckIn

BASE = "https://llm-useraccessconfigzp.eastmoney.com"
SUMMARY_URL = f"{BASE}/invResearch/api/clawCredit/summary"
DAILY_GIFT_URL = f"{BASE}/invResearch/api/clawCredit/dailyGift"
CHANGE_LOGS_URL = f"{BASE}/invResearch/api/clawCredit/getChangeLogs"

USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/140.0.0.0 Safari/537.36"
)


class Eastmoney(CheckIn):
    name = "东方财富妙想积分"

    def __init__(self, check_item):
        self.check_item = check_item

    def main(self):
        cookie = (self.check_item.get("cookie") or "").strip()
        if not cookie:
            raise RuntimeError("缺少 cookie：请在 config.json 的 EASTMONEY 里填东方财富登录 Cookie 整串")
        cookies = {}
        for raw in cookie.split(";"):
            item = raw.strip()
            if "=" in item:
                k, v = item.split("=", 1)
                cookies[k.strip()] = v.strip()
        if not cookies.get("ct") or not cookies.get("ut"):
            raise RuntimeError("cookie 里缺少 ct/ut，登录态不完整")

        session = requests.Session()
        session.headers.update({
            "user-agent": USER_AGENT,
            "accept": "application/json, text/plain, */*",
            "accept-language": "zh-CN,zh;q=0.9",
            "content-type": "application/json",
            "origin": "https://ai.eastmoney.com",
            "referer": "https://ai.eastmoney.com/experts",
            "em_cToken": cookies["ct"],
            "em_uToken": cookies["ut"],
            "em_base_info": json.dumps({"productType": "mx_web"}),
        })
        session.headers["cookie"] = cookie
        proxy = self.check_item.get("proxy", "")
        if proxy:
            session.proxies.update({"http": proxy, "https": proxy})

        before = self._today_gifts(session)
        if "dailyGift" not in before:
            self._api(session, "POST", DAILY_GIFT_URL, {})
        after = self._today_gifts(session)

        parts = []
        for source, label in (("dailyGift", "登录奖励"), ("mcpDailyGift", "MCP登录奖励")):
            if source in after:
                fresh = "新领" if source not in before else "已领"
                parts.append(f"{label} +{after[source]:g}（{fresh}）")
        summary = self._api(session, "POST", SUMMARY_URL, {})
        balance = summary.get("remainingCredit")
        msg = "；".join(parts) if parts else "今日尚无登录奖励流水"
        if balance is not None:
            msg += f"；余额 {balance:g}" if isinstance(balance, (int, float)) else f"；余额 {balance}"
        return msg

    def _today_gifts(self, session):
        data = self._api(session, "POST", CHANGE_LOGS_URL, {})
        records = data.get("records") if isinstance(data, dict) else None
        gifts = {}
        if not isinstance(records, list):
            return gifts
        for rec in records:
            if not isinstance(rec, dict):
                continue
            source = rec.get("sourceType")
            if source in ("dailyGift", "mcpDailyGift") and source not in gifts:
                amount = rec.get("changeAmount")
                if isinstance(amount, (int, float)):
                    gifts[source] = float(amount)
        return gifts

    @staticmethod
    def _api(session: requests.Session, method: str, url: str, body: dict) -> dict:
        resp = session.request(method, url, json=body, timeout=30)
        if resp.status_code in (401, 403):
            raise RuntimeError(f"HTTP {resp.status_code}：登录态已失效，请重新导出东方财富 Cookie")
        try:
            payload = resp.json()
        except ValueError:
            raise RuntimeError(f"响应不是 JSON（HTTP {resp.status_code}）：{resp.text[:120]}")
        code = payload.get("code")
        if code != 0:
            raise RuntimeError(f"接口返回失败 code={code} msg={payload.get('message') or ''}")
        data = payload.get("data")
        return data if isinstance(data, dict) else {}


if __name__ == "__main__":
    import json as _json
    import os

    _root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    with open(os.path.join(_root, "config.json"), encoding="utf-8") as f:
        datas = _json.loads(f.read())
    _check_item = datas.get("EASTMONEY", [])[0]
    print(Eastmoney(check_item=_check_item).main())
