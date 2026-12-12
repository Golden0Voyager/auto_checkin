"""Qoder 国际版领取脚本的离线回归测试（不联网、不碰登录态、不领取）。

覆盖两处容易静默失效的逻辑：
  1. 查询活动列表的网络抖动要能自愈（5/15/30 退避），但领取的 POST 绝不重试；
  2. 巡检口径里 NETWORK 必须 needs_attention=true，而 INACTIVE / ALREADY 保持正常。
"""

import contextlib
import importlib.util
import io
import json
import os
import sys
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
# qoder-intl-claim.py 是本机私有脚本（.gitignore 明确排除），CI 上不存在。
# 缺文件时整组跳过，别让上游 CI 因为 import 失败而挂掉。
INTL_PATH = ROOT / "qoder-intl-claim.py"
if INTL_PATH.is_file():
    _SPEC = importlib.util.spec_from_file_location("qoder_intl_claim", INTL_PATH)
    intl = importlib.util.module_from_spec(_SPEC)
    _SPEC.loader.exec_module(intl)
else:
    intl = None
LOCAL_ONLY = unittest.skipUnless(intl is not None,
                                 "需要本机私有脚本 qoder-intl-claim.py")

NETWORK_ERROR = (0, {"error": "nodename nor servname provided"})
EMPTY_LIST = (200, {"campaigns": []})


@LOCAL_ONLY
class RetryTests(unittest.TestCase):
    def setUp(self):
        # 每个用例都重置单趟预算时钟，避免测试耗时互相影响
        intl._started_at = time.monotonic()
        patcher = mock.patch.object(intl.time, "sleep")
        self.sleep = patcher.start()
        self.addCleanup(patcher.stop)

    def test_network_error_recovers_on_second_attempt(self):
        with mock.patch.object(intl, "_request_once",
                               side_effect=[NETWORK_ERROR, EMPTY_LIST]) as once:
            code, payload = intl.request("https://example.test/campaigns", {})
        self.assertEqual((code, payload), EMPTY_LIST)
        self.assertEqual(once.call_count, 2)
        self.sleep.assert_called_once_with(5)

    def test_retries_use_5_15_30_then_give_up(self):
        with mock.patch.object(intl, "_request_once",
                               side_effect=[NETWORK_ERROR] * 4) as once:
            code, _ = intl.request("https://example.test/campaigns", {})
        self.assertEqual(code, 0)
        self.assertEqual(once.call_count, 4)
        self.assertEqual([c.args[0] for c in self.sleep.call_args_list], [5, 15, 30])

    def test_429_and_5xx_are_retryable(self):
        for status in (429, 500, 503):
            with self.subTest(status=status):
                self.sleep.reset_mock()
                with mock.patch.object(intl, "_request_once",
                                       side_effect=[(status, {"raw": "busy"}),
                                                    EMPTY_LIST]):
                    code, _ = intl.request("https://example.test/campaigns", {})
                self.assertEqual(code, 200)
                self.sleep.assert_called_once_with(5)

    def test_auth_and_business_4xx_are_not_retried(self):
        for status in (400, 401, 403, 404, 409):
            with self.subTest(status=status):
                self.sleep.reset_mock()
                with mock.patch.object(intl, "_request_once",
                                       return_value=(status, {"raw": "no"})) as once:
                    code, _ = intl.request("https://example.test/campaigns", {})
                self.assertEqual(code, status)
                self.assertEqual(once.call_count, 1)
                self.sleep.assert_not_called()

    def test_no_retry_when_budget_is_exhausted(self):
        with mock.patch.object(intl, "_remaining", return_value=0), \
             mock.patch.object(intl, "_request_once",
                               return_value=NETWORK_ERROR) as once:
            code, _ = intl.request("https://example.test/campaigns", {})
        self.assertEqual(code, 0)
        self.assertEqual(once.call_count, 1)
        self.sleep.assert_not_called()

    def test_retry_can_be_disabled(self):
        with mock.patch.object(intl, "_request_once",
                               return_value=NETWORK_ERROR) as once:
            code, _ = intl.request("https://example.test/claim", {}, retry=False)
        self.assertEqual(code, 0)
        self.assertEqual(once.call_count, 1)

    def test_unreadable_http_error_body_does_not_crash(self):
        # 连接重置时连错误响应体都读不出来，仍要返回可重试的 5xx
        broken = intl.urllib.error.HTTPError(
            "https://example.test/campaigns", 503, "busy", {},
            io.BytesIO(b"busy"))
        broken.read = mock.Mock(side_effect=OSError("connection reset"))
        self.addCleanup(broken.close)
        with mock.patch.object(intl.urllib.request, "urlopen", side_effect=broken):
            code, payload = intl._request_once(
                "https://example.test/campaigns", {}, "GET")
        self.assertEqual(code, 503)
        self.assertIn("error", payload)


@LOCAL_ONLY
class MainFlowTests(unittest.TestCase):
    """用假的 request 驱动 main()，确保全程不会真的发网络请求。"""

    def setUp(self):
        intl._started_at = time.monotonic()

    def campaign(self, status="CLAIMABLE"):
        return {
            "campaignId": "cid-1", "campaignKey": "act-test-001",
            "actionType": "CLAIM_BENEFIT", "claimStatus": status,
            "startAt": 0, "endAt": 4102444800,  # 2100-01-01，永远在窗口内
            "benefit": {"amount": 2000},
        }

    def run_main(self, responses, argv=()):
        calls = []

        def fake_request(url, headers, method="GET", retry=True):
            calls.append({"url": url, "method": method, "retry": retry})
            return responses.pop(0) if responses else NETWORK_ERROR

        buf = io.StringIO()
        env = {"QODER_TOKEN": "offline-test-token",
               "QODER_INTL_UID": "offline-test-uid",
               "QODER_BASE_URL": "https://openapi.qoder.sh"}
        with mock.patch.dict(os.environ, env), \
             mock.patch.object(intl, "request", side_effect=fake_request), \
             mock.patch.object(sys, "argv", ["qoder-intl-claim.py", *argv]), \
             contextlib.redirect_stdout(buf):
            code = intl.main()
        out = json.loads(buf.getvalue().strip())
        return code, out, calls

    def test_network_result_requires_attention(self):
        code, out, calls = self.run_main([NETWORK_ERROR] * 4)
        self.assertEqual(code, 1)
        self.assertEqual(out["result"], "NETWORK")
        self.assertTrue(out["needs_attention"])
        self.assertTrue(all(c["retry"] for c in calls), "查询列表应带重试")

    def test_dry_run_never_posts_claim(self):
        code, out, calls = self.run_main(
            [(200, {"campaigns": [self.campaign()]})], argv=["--dry-run"])
        self.assertEqual(code, 0)
        self.assertEqual(out["result"], "DRY_RUN")
        self.assertFalse(out["needs_attention"])
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0]["method"], "GET")

    def test_claim_post_is_never_retried(self):
        code, out, calls = self.run_main(
            [(200, {"campaigns": [self.campaign()]}), NETWORK_ERROR])
        self.assertEqual(code, 1)
        self.assertEqual(out["result"], "ERROR")
        post = [c for c in calls if c["method"] == "POST"]
        self.assertEqual(len(calls), 2, "POST 失败后不应再次尝试")
        self.assertEqual(len(post), 1)
        self.assertFalse(post[0]["retry"])

    def test_claim_success_stays_quiet(self):
        claim_reply = (200, {"status": "CLAIMED", "benefit": {"amount": 2000}})
        code, out, _ = self.run_main(
            [(200, {"campaigns": [self.campaign()]}), claim_reply])
        self.assertEqual(code, 0)
        self.assertEqual(out["result"], "CLAIMED")
        self.assertEqual(out["credits"], 2000)
        self.assertFalse(out["needs_attention"])

    def test_inactive_and_already_stay_quiet(self):
        for rows, expected in (([], "INACTIVE"),
                               ([self.campaign("CLAIMED")], "ALREADY")):
            with self.subTest(expected=expected):
                # 列表请求带重试：假响应要给够次数（3 次），否则会误判 NETWORK
                code, out, _ = self.run_main([(200, {"campaigns": rows})] * 3)
                self.assertEqual(code, 0)
                self.assertEqual(out["result"], expected)
                self.assertFalse(out["needs_attention"])


if __name__ == "__main__":
    unittest.main()
