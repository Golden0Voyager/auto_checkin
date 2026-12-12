#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""纯离线单测：不联网、不读写真实凭证、不触发任何领取动作。"""
import argparse
import contextlib
import io
import json
import os
import stat
import sys
import tempfile
import time
import unittest
import urllib.error
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import ima_common
import ima_signin


class FakeResp:
    def __init__(self, body=b"", status=200):
        self.body, self.status = body, status

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def read(self):
        return self.body


def sample_cred():
    return {
        "ima_uid": "10001",
        "uid_type": "2",
        "ima_guid": "1234567890123456",
        "refresh_token": "OLD_REFRESH",
        "saved_at": "2026-11-11 00:00:00",
    }


class TestBkn(unittest.TestCase):
    def test_deterministic_and_bounded(self):
        a = ima_common.bkn("some-access-token")
        self.assertEqual(a, ima_common.bkn("some-access-token"))
        self.assertGreaterEqual(a, 0)
        self.assertLessEqual(a, 0x7FFFFFFF)

    def test_different_token_changes_value(self):
        self.assertNotEqual(ima_common.bkn("aaa"), ima_common.bkn("bbb"))


class TestHttp(unittest.TestCase):
    def test_normal_json(self):
        with patch("ima_common.urllib.request.urlopen",
                   return_value=FakeResp(b'{"code":0,"token":"t"}')):
            data = ima_common.post_json("https://example.invalid", {}, {})
        self.assertEqual(data["code"], 0)
        self.assertEqual(data["http_status"], 200)

    def test_403_empty_body_is_caught(self):
        err = urllib.error.HTTPError("https://example.invalid", 403, "Forbidden", {}, io.BytesIO(b""))
        with patch("ima_common.urllib.request.urlopen", side_effect=err):
            data = ima_common.post_json("https://example.invalid", {}, {})
        self.assertEqual(data["code"], -1)
        self.assertIn("空响应", data["msg"])

    def test_non_json_is_caught(self):
        with patch("ima_common.urllib.request.urlopen",
                   return_value=FakeResp(b"<html>oops</html>")):
            data = ima_common.post_json("https://example.invalid", {}, {})
        self.assertEqual(data["code"], -1)
        self.assertIn("非 JSON", data["msg"])

    def test_network_error_is_caught(self):
        with patch("ima_common.urllib.request.urlopen",
                   side_effect=urllib.error.URLError("offline")):
            data = ima_common.post_json("https://example.invalid", {}, {})
        self.assertEqual(data["code"], -1)

    def test_server_msg_is_redacted_before_logging(self):
        raw = b'{"code":1,"msg":"token=SECRET123 13800138000 me@example.com"}'
        with patch("ima_common.urllib.request.urlopen", return_value=FakeResp(raw)):
            data = ima_common.post_json("https://example.invalid", {}, {})
        for secret in ("SECRET123", "13800138000", "me@example.com"):
            self.assertNotIn(secret, data["msg"])


class TestCredentials(unittest.TestCase):
    def test_atomic_save_mode_and_backup(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "credentials.json"
            with patch.object(ima_common, "CRED_FILE", path):
                ima_common.save_credentials(sample_cred())
                first = json.loads(path.read_text(encoding="utf-8"))
                self.assertEqual(first["refresh_token"], "OLD_REFRESH")
                self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
                ima_common.save_credentials(dict(first, refresh_token="NEW"))
                self.assertTrue(path.with_suffix(".json.bak").exists())
                self.assertEqual(ima_common.load_credentials()["refresh_token"], "NEW")

    def test_missing_field_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "credentials.json"
            path.write_text(json.dumps({"ima_uid": "1"}), encoding="utf-8")
            with patch.object(ima_common, "CRED_FILE", path):
                with self.assertRaises(ValueError):
                    ima_common.load_credentials()

    def test_rotated_refresh_token_written_back(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "credentials.json"
            ima_common.save_credentials(sample_cred(), path)
            with patch("ima_common.post_json",
                       return_value={"code": 0, "token": "ACCESS", "refreshToken": "ROTATED"}):
                token, cred, expiry = ima_common.refresh_access_token(sample_cred(), path)
            self.assertEqual(token, "ACCESS")
            self.assertEqual(cred["refresh_token"], "ROTATED")
            self.assertEqual(expiry, 0)
            self.assertEqual(json.loads(path.read_text())["refresh_token"], "ROTATED")
            self.assertTrue(path.with_suffix(".json.bak").exists())

    def test_expired_credential_raises(self):
        with patch("ima_common.post_json", return_value={"code": 600001, "msg": "expired"}):
            with self.assertRaises(ima_common.AuthExpired):
                ima_common.refresh_access_token(sample_cred(), Path(tempfile.gettempdir()) / "unused.json")


class TestStateAndPrivacy(unittest.TestCase):
    def test_redact_masks_tokens_pii(self):
        text = ima_common.redact("IMA-TOKEN=abc123; refreshToken: XYZ; 13800138000 a@b.com")
        for secret in ("abc123", "XYZ", "13800138000", "a@b.com"):
            self.assertNotIn(secret, text)

    def test_extract_expiry_seconds_millis_and_missing(self):
        future = int(time.time()) + 86400
        self.assertEqual(ima_common.extract_refresh_expiry({"tokenExpiredTime": future}), future)
        self.assertEqual(ima_common.extract_refresh_expiry({"expireTime": future * 1000}), future)
        self.assertEqual(ima_common.extract_refresh_expiry({"code": 0}), 0)
        self.assertEqual(ima_common.extract_refresh_expiry({"expireAt": "not-a-number"}), 0)

    def test_state_roundtrip_and_corruption_tolerance(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / ".ima_state.json"
            ima_common.save_state({"last_success": "2026-11-11", "consecutive_failures": 2}, path)
            self.assertEqual(ima_common.load_state(path)["last_success"], "2026-11-11")
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
            path.write_text("{broken", encoding="utf-8")
            self.assertEqual(ima_common.load_state(path), {})

    def test_fingerprint_stable_when_refresh_token_rotates(self):
        base = ima_common.fingerprint(sample_cred())
        rotated = dict(sample_cred(), refresh_token="NEW_REFRESH")
        self.assertEqual(base, ima_common.fingerprint(rotated))
        self.assertNotEqual(base, ima_common.fingerprint(dict(sample_cred(), ima_uid="99999")))


class TestDoctor(unittest.TestCase):
    def _doctor(self, cred_path, state=None):
        with patch.object(ima_signin, "CRED_FILE", cred_path), \
             patch.object(ima_common, "CRED_FILE", cred_path), \
             patch.object(ima_signin, "load_state", return_value=state or {}):
            return ima_signin.doctor()

    def test_no_credential_needs_auth(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(self._doctor(Path(tmp) / "missing.json")["result"], "NEED_AUTH")

    def test_valid_credential_ok(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "credentials.json"
            ima_common.save_credentials(sample_cred(), path)
            out = self._doctor(path)
            self.assertEqual(out["result"], "OK")
            self.assertEqual(out["credential_mode"], "0o600")

    def test_wide_permission_warns(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "credentials.json"
            ima_common.save_credentials(sample_cred(), path)
            os.chmod(path, 0o644)
            self.assertEqual(self._doctor(path)["result"], "WARN")

    def test_consecutive_failures_warn(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "credentials.json"
            ima_common.save_credentials(sample_cred(), path)
            out = self._doctor(path, {"consecutive_failures": 4})
            self.assertEqual(out["result"], "WARN")
            self.assertIn("连续失败", "".join(out["issues"]))

    def test_expiring_credential_warns(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "credentials.json"
            ima_common.save_credentials(sample_cred(), path)
            out = self._doctor(path, {"credential_expiry": time.time() + 1.5 * 86400})
            self.assertEqual(out["result"], "WARN")
            self.assertLess(out["credential_expiry_days"], 3)


class TestActivity(unittest.TestCase):
    def test_find_item_and_summary(self):
        info = {"infos": [{"top": "周一", "status": 2},
                          {"top": "今日", "status": 3},
                          {"top": "满签奖励", "status": 4}]}
        self.assertEqual(ima_common.find_item(info, "今日")["status"], 3)
        self.assertIn("今日:可领", ima_common.week_summary(info))
        self.assertIn("已过期", ima_common.week_summary({"infos": [{"top": "周一", "status": 1}]}))
        self.assertIsNone(ima_common.find_item(info, "不存在"))

    def test_reward_field(self):
        self.assertEqual(ima_common.reward_of({"reward_received": 50}), 50)
        self.assertEqual(ima_common.reward_of({"rewardReceived": 80}), 80)


class MockCheckin:
    """完全离线的签到流程驱动器：所有网络与磁盘副作用都被替换。"""

    def __init__(self, case):
        self.case = case

    def run(self, **kw):
        p = {
            "today_status": 2, "bonus_status": 4,
            "points_before": 300, "points_after": 350,
            "daily_code": 0, "bonus_code": 0,
            "refetch_code": 0, "transient": 0,
            "dry_run": False, "state": None, "expiry": 0,
        }
        p.update(kw)

        def info(bonus, points):
            return {
                "code": 0,
                "infos": [{"top": "今日", "status": p["today_status"]},
                          {"top": "满签奖励", "status": bonus}],
                "checkin_days": 7,
                "total_reward_points": points,
            }
        calls, counter = [], {"get": 0, "transient": p["transient"]}

        def fake_post(url, body, headers, timeout=20):
            calls.append((url, dict(body)))
            if counter["transient"] > 0:
                counter["transient"] -= 1
                return {"code": -1, "msg": "限流"}
            if url == ima_common.ACTIVITY_INFO_URL:
                counter["get"] += 1
                if counter["get"] == 1:
                    return info(p["bonus_status"], p["points_before"])
                if p["refetch_code"] != 0:
                    return {"code": p["refetch_code"], "msg": "复核失败"}
                return info(p["bonus_status"], p["points_after"])
            if body.get("type") == ima_common.CHECKIN_DAILY:
                return {"code": p["daily_code"], "reward_received": 50, "msg": "日签"}
            return {"code": p["bonus_code"], "reward_received": 80, "msg": "满签"}

        cred = sample_cred()
        saved = {}
        buf = io.StringIO()
        with patch.object(ima_signin, "post_json", side_effect=fake_post), \
             patch.object(ima_signin, "load_credentials", return_value=cred), \
             patch.object(ima_signin, "refresh_access_token", return_value=("ACCESS", cred, p["expiry"])), \
             patch.object(ima_signin, "load_state", return_value=p["state"] or {}), \
             patch.object(ima_signin, "save_state", side_effect=lambda s: saved.update(s)), \
             patch.object(ima_signin, "append_log"), \
             patch.object(ima_signin, "RETRY_DELAY", 0), \
             contextlib.redirect_stdout(buf):
            code = ima_signin.checkin(argparse.Namespace(dry_run=p["dry_run"], json=True))
        return code, json.loads(buf.getvalue()), calls, saved


class TestCheckinFlow(unittest.TestCase):
    def setUp(self):
        self.m = MockCheckin(self)

    def test_daily_available_claims_type_one(self):
        """回归：主流程必须真的发出日签（曾因漏导入 CHECK_IN_URL 静默失败）。"""
        code, out, calls, _ = self.m.run(today_status=3)
        daily = [b for u, b in calls if u == ima_common.CHECK_IN_URL
                 and b.get("type") == ima_common.CHECKIN_DAILY]
        self.assertEqual(code, 0)
        self.assertEqual(len(daily), 1)
        self.assertTrue(out["daily_claimed"])
        self.assertEqual(out["result"], "CLAIMED")

    def test_bonus_status_drives_claim(self):
        code, out, calls, _ = self.m.run(bonus_status=3)
        bonus = [b for u, b in calls if u == ima_common.CHECK_IN_URL
                 and b.get("type") == ima_common.CHECKIN_WEEKLY_BONUS]
        self.assertEqual(code, 0)
        self.assertEqual(len(bonus), 1)
        self.assertTrue(out["bonus_claimed"])

    def test_locked_bonus_sends_no_request(self):
        code, out, calls, _ = self.m.run(bonus_status=4)
        self.assertEqual(code, 0)
        self.assertEqual([b for u, b in calls if b.get("type") == 2], [])
        self.assertFalse(out["bonus_claimed"])

    def test_dry_run_claims_nothing_and_writes_no_state(self):
        code, out, calls, saved = self.m.run(today_status=3, bonus_status=3, dry_run=True)
        self.assertEqual(code, 0)
        self.assertEqual([u for u, _ in calls if u == ima_common.CHECK_IN_URL], [])
        self.assertIn("dry-run", out["detail"])
        self.assertEqual(saved, {})

    def test_code_1002_is_idempotent_success(self):
        code, out, _, _ = self.m.run(today_status=3, daily_code=1002)
        self.assertEqual(code, 0)
        self.assertIn("幂等放行", out["detail"])
        self.assertNotIn("重试", out["report"])

    def test_daily_rejected_is_failure(self):
        code, out, _, saved = self.m.run(today_status=3, daily_code=999)
        self.assertEqual(code, 1)
        self.assertIn("ERROR", out["result"])
        self.assertTrue(out["retry_next_run"])
        self.assertEqual(saved["consecutive_failures"], 1)

    def test_abnormal_today_status_is_failure(self):
        code, out, _, _ = self.m.run(today_status=4)
        self.assertEqual(code, 1)
        self.assertIn("状态异常", out["report"])

    def test_bonus_unknown_code_is_partial_not_silent(self):
        code, out, _, _ = self.m.run(today_status=3, bonus_status=3, bonus_code=999)
        self.assertEqual(code, 1)
        self.assertEqual(out["result"], "PARTIAL")
        self.assertTrue(out["daily_claimed"], "日签收益应保留")
        self.assertTrue(out["retry_next_run"])

    def test_refetch_failure_with_pending_bonus_is_failure(self):
        code, out, _, _ = self.m.run(today_status=3, refetch_code=999)
        self.assertEqual(code, 1)
        self.assertIn("复核", out["report"])

    def test_reward_increase_is_verified(self):
        code, out, _, _ = self.m.run(today_status=3)
        self.assertEqual(code, 0)
        self.assertEqual(out["verification"], "OK")

    def test_unchanged_reward_is_flagged_but_not_fatal(self):
        code, out, _, _ = self.m.run(today_status=3, points_after=300)
        self.assertEqual(code, 0)
        self.assertEqual(out["verification"], "UNCHANGED")
        self.assertIn("统计延迟", out["detail"])

    def test_transient_failures_are_retried(self):
        code, out, calls, _ = self.m.run(transient=2)
        self.assertEqual(code, 0)
        self.assertEqual(out["retries"], 2)
        self.assertGreaterEqual(len(calls), 4)

    def test_success_resets_failure_counter(self):
        fp = ima_common.fingerprint(sample_cred())
        code, out, _, saved = self.m.run(
            state={"consecutive_failures": 3, "fingerprint": fp})
        self.assertEqual(code, 0)
        self.assertEqual(saved["consecutive_failures"], 0)
        self.assertEqual(out["consecutive_failures"], 0)
        self.assertTrue(saved["last_success"])

    def test_changed_fingerprint_resets_state(self):
        _, _, _, saved = self.m.run(state={"consecutive_failures": 9, "fingerprint": "OLD-ACCOUNT"})
        self.assertEqual(saved["consecutive_failures"], 0)

    def test_expiry_evidence_is_persisted(self):
        future = int(time.time()) + 10 * 86400
        _, out, _, saved = self.m.run(expiry=future)
        self.assertEqual(out["credential_expiry"], future)
        self.assertEqual(saved["credential_expiry"], future)


if __name__ == "__main__":
    unittest.main()
