#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""纯离线上测试：不联网、不读真实钥匙串、不碰真实 Cookie 库。

    python3 -m unittest discover -s tests -v
"""
import io
import json
import shutil
import sqlite3
import stat
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

HERE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HERE))

import db_common  # noqa: E402
import db_signin  # noqa: E402


# ───────────────────────── AES 小工具（测试侧） ─────────────────────────
def _aes_encrypt(plain, key):
    try:
        from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
        enc = Cipher(algorithms.AES(key), modes.CBC(db_common.AES_IV)).encryptor()
        return enc.update(plain) + enc.finalize()
    except ImportError:
        pass
    try:
        from Crypto.Cipher import AES  # type: ignore
        return AES.new(key, AES.MODE_CBC, db_common.AES_IV).encrypt(plain)
    except ImportError:
        pass
    proc = subprocess.run(
        ["/usr/bin/openssl", "enc", "-aes-128-cbc", "-e", "-nopad",
         "-K", key.hex(), "-iv", db_common.AES_IV.hex()],
        input=plain, capture_output=True, check=True,
    )
    return proc.stdout


def _pad(plain):
    pad = 16 - len(plain) % 16
    return plain + bytes([pad]) * pad


def make_cookie_blob(value, key, prefix=b"\x00" * db_common.APP_PREFIX_LEN, version=b"v10"):
    """构造一条真实的 Chromium cookie 密文：v10 + AES(32 字节头 + value)。"""
    return version + _aes_encrypt(_pad(prefix + value.encode("utf-8")), key)


TEST_KEY = db_common.derive_key(b"unit-test-password")


def detail_payload(checked_today=False, total=200, milestones=None, continuous=1):
    return {
        "campaign_code": db_common.GROUP_CODE,
        "progress": {"total_amount": total},
        "tasks": [
            {"campaign_code": "c2b_guide", "task_kind": "c2b_guide", "task_status": 0},
            {
                "campaign_code": "daily_signin",
                "task_kind": "daily_signin",
                "task_status": 3 if checked_today else 1,
                "daily_checkin": {
                    "checked_in_today": checked_today,
                    "continuous_days": continuous,
                    "total_days": continuous,
                    "last_checkin_date": "2026-11-11" if checked_today else None,
                    "reward_status": 3 if checked_today else 1,
                },
            },
        ],
        "milestones": milestones if milestones is not None else [
            {"campaign_code": "points_milestone_500", "milestone_threshold": 500,
             "task_status": 1, "reward_summaries": [{"reward_amount": 200}],
             "title": "累计获得 500 点额度"},
            {"campaign_code": "points_milestone_2000", "milestone_threshold": 2000,
             "task_status": 1, "reward_summaries": [{"reward_amount": 500}],
             "title": "累计获得 2000 点额度"},
        ],
    }


# ───────────────────────── 解密与 Cookie 解析 ─────────────────────────
class CryptoLayerTest(unittest.TestCase):
    def test_strip_pkcs7_accepts_valid_padding(self):
        self.assertEqual(db_common.strip_pkcs7(b"abc" + bytes([13]) * 13), b"abc")

    def test_strip_pkcs7_rejects_bad_padding(self):
        self.assertIsNone(db_common.strip_pkcs7(b"abc" + b"\x00" * 13))
        self.assertIsNone(db_common.strip_pkcs7(b""))

    def test_decrypt_strips_32_byte_app_prefix(self):
        blob = make_cookie_blob("abcdef123456", TEST_KEY)
        self.assertEqual(db_common.decrypt_cookie_value(blob, TEST_KEY), "abcdef123456")

    def test_decrypt_handles_short_value(self):
        # system 这种短值同样带头，剥完只剩 6 字节
        blob = make_cookie_blob("system", TEST_KEY)
        self.assertEqual(db_common.decrypt_cookie_value(blob, TEST_KEY), "system")

    def test_decrypt_returns_none_with_wrong_key(self):
        blob = make_cookie_blob("secret-value", TEST_KEY)
        wrong = db_common.derive_key(b"other-password")
        self.assertIsNone(db_common.decrypt_cookie_value(blob, wrong))

    def test_plaintext_blob_passthrough(self):
        self.assertEqual(db_common.decrypt_cookie_value(b"plain-value", TEST_KEY), "plain-value")

    def test_derive_key_is_stable_and_16_bytes(self):
        a = db_common.derive_key(b"pw")
        self.assertEqual(a, db_common.derive_key(b"pw"))
        self.assertEqual(len(a), 16)

    def test_expires_parser(self):
        # 1601-01-01 起的微秒；2026-11-11 对应约 1.34e16
        self.assertEqual(db_common._parse_expires(0), 0)
        self.assertEqual(db_common._parse_expires(None), 0)
        self.assertGreater(db_common._parse_expires(13400000000000000), 1_700_000_000)


class CookieHeaderTest(unittest.TestCase):
    def test_priority_order_and_no_empty(self):
        header = db_common.build_cookie_header({"zzz": "1", "sessionid": "abc", "sid_tt": "d"})
        self.assertTrue(header.startswith("sessionid=abc"))
        self.assertIn("sid_tt=d", header)
        self.assertIn("zzz=1", header)

    def test_empty_cookies(self):
        self.assertEqual(db_common.build_cookie_header({}), "")

    def test_header_length_capped(self):
        big = {n: "x" * 900 for n in ("sessionid", "sid_tt", "ttwid", "a", "b", "c", "d", "e")}
        self.assertLessEqual(len(db_common.build_cookie_header(big)), db_common.MAX_COOKIE_HEADER + 10)

    def test_redact_removes_session_and_hex(self):
        text = db_common.redact("sessionid=deadbeef" + "a" * 24 + " 手机 13800138000 a@b.com")
        self.assertNotIn("deadbeef", text)
        self.assertNotIn("13800138000", text)
        self.assertNotIn("a@b.com", text)


class ReadCookiesTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="db-test-"))
        self.db = self.tmp / "Cookies"
        con = sqlite3.connect(self.db)
        con.execute(
            "CREATE TABLE cookies (name TEXT, host_key TEXT, encrypted_value BLOB, "
            "value TEXT, expires_utc INTEGER, last_access_utc INTEGER, is_secure INTEGER)"
        )
        con.commit()
        con.close()

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _insert(self, name, host, value=None, blob=None, expires=0, access=0):
        con = sqlite3.connect(self.db)
        con.execute("INSERT INTO cookies VALUES (?,?,?,?,?,?,0)",
                    (name, host, blob if blob is not None else b"", value or "", expires, access))
        con.commit()
        con.close()

    def test_reads_and_decrypts_doubao_cookies(self):
        self._insert("sessionid", ".doubao.com", blob=make_cookie_blob("sess-1", TEST_KEY))
        self._insert("dbx-web-theme", ".doubao.com", blob=make_cookie_blob("system", TEST_KEY))
        cookies = db_common.read_cookies(self.db, TEST_KEY)
        self.assertEqual(cookies["sessionid"], "sess-1")
        self.assertEqual(cookies["dbx-web-theme"], "system")

    def test_skips_foreign_hosts(self):
        self._insert("sessionid", ".example.com", blob=make_cookie_blob("nope", TEST_KEY))
        self.assertEqual(db_common.read_cookies(self.db, TEST_KEY), {})

    def test_skips_expired_and_prefers_specific_host(self):
        past = 13_000_000_000_000_000
        self._insert("sessionid", ".doubao.com", blob=make_cookie_blob("old", TEST_KEY), expires=past)
        self._insert("sessionid", "www.doubao.com", blob=make_cookie_blob("new", TEST_KEY))
        self.assertEqual(db_common.read_cookies(self.db, TEST_KEY)["sessionid"], "new")

    def test_keeps_plaintext_value_column(self):
        self._insert("plainck", ".doubao.com", value="plain-value")
        self.assertEqual(db_common.read_cookies(self.db, TEST_KEY)["plainck"], "plain-value")


# ───────────────────────── 活动数据解析 ─────────────────────────
class DetailParsingTest(unittest.TestCase):
    def test_signin_state(self):
        st = db_common.signin_state(detail_payload(checked_today=True, continuous=3))
        self.assertTrue(st["checked_in_today"])
        self.assertEqual(st["continuous_days"], 3)

    def test_signin_state_missing_task(self):
        self.assertIsNone(db_common.signin_state({"tasks": [{"task_kind": "c2b_guide"}]}))

    def test_total_amount(self):
        self.assertEqual(db_common.total_amount(detail_payload(total=880)), 880)
        self.assertIsNone(db_common.total_amount({}))

    def test_milestones_sorted_and_rewards(self):
        ms = db_common.milestones(detail_payload())
        self.assertEqual([m["threshold"] for m in ms], [500, 2000])
        self.assertEqual(ms[0]["reward"], 200)

    def test_claimable_only_status_two(self):
        payload = detail_payload(milestones=[
            {"campaign_code": "m500", "milestone_threshold": 500, "task_status": 2,
             "reward_summaries": [{"reward_amount": 200}]},
            {"campaign_code": "m2000", "milestone_threshold": 2000, "task_status": 1,
             "reward_summaries": [{"reward_amount": 500}]},
        ])
        self.assertEqual([m["code"] for m in db_common.claimable_milestones(payload)], ["m500"])

    def test_next_milestone_remain(self):
        nxt = db_common.next_milestone(detail_payload(total=200))
        self.assertEqual(nxt["threshold"], 500)
        self.assertEqual(nxt["remain"], 300)

    def test_progress_text(self):
        text = db_common.progress_text(detail_payload(checked_today=True, total=200))
        self.assertIn("累计 200", text)
        self.assertIn("还差 300", text)


# ───────────────────────── 签到主流程（全 mock） ─────────────────────────
class CheckinFlowTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="db-flow-"))
        self.client = self.tmp / "Doubao"
        (self.client / "Profile 4").mkdir(parents=True)
        self.state_path = self.tmp / ".db_state.json"
        self.log = self.tmp / "signin.log"

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def run_flow(self, *, checked_today=False, detail_total=200, after_total=None,
                 checkin_code=0, idempotent=False, reward=200, milestones=None,
                 claim_responses=None, transient_times=0, dry_run=False, state=None,
                 identity=None, fail_session=False):
        """驱动一次完整签到流程，返回 (exit_code, result_dict, calls)。"""
        calls = []
        seq = {"detail": 0, "transient_left": transient_times}
        claim_queue = list(claim_responses or [])

        def fake_post(url, body, cookie=""):
            calls.append((url, body, cookie))
            if fail_session:
                return {"code": db_common.CODE_LOGIN_EXPIRED, "msg": "登录已过期"}
            if url.startswith(db_common.DETAIL_URL):
                seq["detail"] += 1
                total = detail_total
                if seq["detail"] > 1 and after_total is not None:
                    total = after_total
                return {"code": 0, "data": detail_payload(
                    checked_today=checked_today if seq["detail"] == 1 else (
                        checkin_code != db_common.CODE_SIGNIN_CLOSED),
                    total=total, milestones=milestones)}
            if url.startswith(db_common.CHECKIN_URL):
                if seq["transient_left"] > 0:
                    seq["transient_left"] -= 1
                    return {"code": db_common.CODE_TRANSIENT, "msg": "网络抖动"}
                return {"code": checkin_code, "msg": "ok", "data": {
                    "checked_in": True, "idempotent": idempotent,
                    "reward_amount": reward, "continuous_days": 3,
                    "checkin_date": "2026-11-11"}}
            if url.startswith(db_common.CLAIM_URL):
                return claim_queue.pop(0) if claim_queue else {"code": 0, "data": {}}
            return {"code": 0, "data": {}}

        argv = type("A", (), {"dry_run": dry_run, "json": True})()
        buf = io.StringIO()
        with patch.object(db_signin, "post_json", side_effect=fake_post), \
             patch.object(db_signin, "CLIENT_DIR", self.client), \
             patch.object(db_signin, "profile_dirs", return_value=[self.client / "Profile 4"]), \
             patch.object(db_signin, "cookie_db_path", return_value=self.tmp / "Cookies"), \
             patch.object(db_signin, "load_profile_cookies",
                          return_value={"sessionid": "sess", "sid_tt": "tt"}), \
             patch.object(db_signin, "keychain_secret", return_value=("svc", b"pw")), \
             patch.object(db_signin, "derive_key", return_value=TEST_KEY), \
             patch.object(db_signin, "get_json", return_value=identity or {"data": {"user_id_str": "1"}}), \
             patch.object(db_signin, "client_running", return_value=False), \
             patch.object(db_signin, "LOG_FILE", self.log), \
             patch.object(db_signin, "load_state", return_value=dict(state or {})), \
             patch.object(db_signin, "save_state",
                          side_effect=lambda s, p=None: db_common.save_state(s, self.state_path)), \
             patch.object(db_signin, "RETRY_DELAY", 0), \
             redirect_stdout(buf):
            code = db_signin.checkin(argv)
        out = json.loads(buf.getvalue())
        return code, out, calls

    # ---- 幂等 ----
    def test_already_when_checked_in_today(self):
        code, out, calls = self.run_flow(checked_today=True)
        self.assertEqual(code, 0)
        self.assertEqual(out["result"], "ALREADY")
        self.assertFalse([c for c in calls if c[0].startswith(db_common.CHECKIN_URL)])

    def test_claimed_sends_checkin_once(self):
        code, out, calls = self.run_flow(checked_today=False, after_total=400)
        self.assertEqual(code, 0)
        self.assertTrue(out["daily_claimed"])
        self.assertEqual(out["daily_reward"], 200)
        self.assertEqual(len([c for c in calls if c[0].startswith(db_common.CHECKIN_URL)]), 1)
        self.assertEqual(out["verification"], "OK")

    def test_server_idempotent_is_not_reported_as_claimed(self):
        code, out, _ = self.run_flow(checked_today=False, idempotent=True)
        self.assertEqual(code, 0)
        self.assertFalse(out["daily_claimed"])
        self.assertEqual(out["result"], "ALREADY")

    def test_verification_unchanged_when_total_stays(self):
        code, out, _ = self.run_flow(checked_today=False, detail_total=200, after_total=200)
        self.assertEqual(out["verification"], "UNCHANGED")
        self.assertEqual(code, 0)

    # ---- 失败必须判失败 ----
    def test_checkin_rejected_is_partial_or_error(self):
        code, out, _ = self.run_flow(checked_today=False, checkin_code=10086)
        self.assertEqual(code, 1)
        self.assertEqual(out["result"], "ERROR")
        self.assertTrue(out["retry_next_run"])

    def test_login_expired_maps_to_need_auth(self):
        code, out, _ = self.run_flow(fail_session=True)
        self.assertEqual(code, 1)
        self.assertEqual(out["result"], "NEED_AUTH")
        self.assertTrue(out["needs_attention"])

    def test_missing_signin_task_is_error(self):
        argv = type("A", (), {"dry_run": True, "json": True})()
        buf = io.StringIO()
        with patch.object(db_signin, "resolve_session",
                          return_value=("Profile 4", "sessionid=x", {"tasks": []}, [])), \
             patch.object(db_signin, "get_json", return_value={"data": {}}), \
             patch.object(db_signin, "load_state", return_value={}), \
             patch.object(db_signin, "save_state"), \
             patch.object(db_signin, "LOG_FILE", self.log), \
             redirect_stdout(buf):
            code = db_signin.checkin(argv)
        self.assertEqual(code, 1)
        self.assertEqual(json.loads(buf.getvalue())["result"], "ERROR")

    # ---- 重试策略 ----
    def test_retries_only_on_transient(self):
        code, out, calls = self.run_flow(checked_today=False, transient_times=2, after_total=400)
        self.assertTrue(out["daily_claimed"])
        self.assertEqual(out["retries"], 2)
        self.assertEqual(len([c for c in calls if c[0].startswith(db_common.CHECKIN_URL)]), 3)

    def test_business_rejection_never_retried(self):
        code, out, calls = self.run_flow(checked_today=False, checkin_code=10086)
        self.assertEqual(len([c for c in calls if c[0].startswith(db_common.CHECKIN_URL)]), 1)

    # ---- 里程碑 ----
    def test_claims_claimable_milestone(self):
        ms = [
            {"campaign_code": "m500", "milestone_threshold": 500, "task_status": 2,
             "reward_summaries": [{"reward_amount": 200}]},
            {"campaign_code": "m2000", "milestone_threshold": 2000, "task_status": 1,
             "reward_summaries": [{"reward_amount": 500}]},
        ]
        code, out, calls = self.run_flow(checked_today=True, milestones=ms, after_total=500,
                                         claim_responses=[{"code": 0, "data": {"task_status": 3}}])
        self.assertEqual(code, 0)
        self.assertEqual(out["milestones_claimed"][0]["threshold"], 500)
        claim_calls = [c for c in calls if c[0].startswith(db_common.CLAIM_URL)]
        self.assertEqual(claim_calls[0][1]["campaign_item_code"], "m500")

    def test_biz_error_pending_is_not_failure(self):
        ms = [{"campaign_code": "m500", "milestone_threshold": 500, "task_status": 2,
               "reward_summaries": [{"reward_amount": 200}]}]
        code, out, _ = self.run_flow(
            checked_today=True, milestones=ms,
            claim_responses=[{"code": 0, "data": {"biz_error": {"code": 3, "message": "确认中"}}}])
        self.assertEqual(code, 0)
        self.assertTrue(out.get("milestone_pending"))
        self.assertEqual(out["milestones_claimed"], [])

    def test_locked_milestone_sends_no_claim(self):
        code, out, calls = self.run_flow(checked_today=True)
        self.assertEqual([c for c in calls if c[0].startswith(db_common.CLAIM_URL)], [])

    def test_dry_run_never_claims_or_writes_state(self):
        ms = [{"campaign_code": "m500", "milestone_threshold": 500, "task_status": 2,
               "reward_summaries": [{"reward_amount": 200}]}]
        code, out, calls = self.run_flow(checked_today=False, milestones=ms, after_total=400)
        self.assertTrue(out["daily_claimed"])
        calls.clear()
        # 清掉上一轮的 state，确认 dry-run 自己不会写文件
        self.state_path.unlink(missing_ok=True)
        code, out, calls = self.run_flow(checked_today=False, milestones=ms, dry_run=True)
        self.assertEqual(code, 0)
        self.assertFalse(out["daily_claimed"])
        self.assertEqual([c for c in calls if c[0].startswith(db_common.CHECKIN_URL)], [])
        self.assertEqual([c for c in calls if c[0].startswith(db_common.CLAIM_URL)], [])
        self.assertFalse(self.state_path.exists())

    # ---- 状态 ----
    def test_state_records_success(self):
        self.run_flow(checked_today=True)
        state = json.loads(self.state_path.read_text())
        self.assertEqual(state["consecutive_failures"], 0)
        self.assertEqual(state["last_success"], db_common.today_cst())
        self.assertEqual(state["profile"], "Profile 4")
        mode = stat.S_IMODE(self.state_path.stat().st_mode)
        self.assertEqual(mode, 0o600)

    def test_state_counts_failures(self):
        self.run_flow(fail_session=True, state={"consecutive_failures": 2})
        state = json.loads(self.state_path.read_text())
        self.assertEqual(state["consecutive_failures"], 3)

    def test_fingerprint_change_resets_state(self):
        _, out, _ = self.run_flow(checked_today=True, state={"fingerprint": "deadbeefdead"})
        self.assertIn("检测到账号已更换，重置本地状态", out["messages"])


class ResolveSessionTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="db-sess-"))
        self.client = self.tmp / "Doubao"
        for name in ("Default", "Profile 4"):
            (self.client / name).mkdir(parents=True)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_prefers_cached_profile_and_falls_back(self):
        seen = []

        def fake_post(url, body, cookie=""):
            seen.append(cookie)
            if "bad" in cookie:
                return {"code": db_common.CODE_NO_SESSION}
            return {"code": 0, "data": detail_payload()}

        def fake_load(profile, key, tmpdir):
            return {"sessionid": "bad" if profile.name == "Default" else "good"}

        with patch.object(db_signin, "CLIENT_DIR", self.client), \
             patch.object(db_signin, "profile_dirs",
                          return_value=[self.client / "Default", self.client / "Profile 4"]), \
             patch.object(db_signin, "cookie_db_path", return_value=self.tmp / "Cookies"), \
             patch.object(db_signin, "load_profile_cookies", side_effect=fake_load), \
             patch.object(db_signin, "keychain_secret", return_value=("svc", b"pw")), \
             patch.object(db_signin, "post_json", side_effect=fake_post):
            name, header, detail, notes = db_signin.resolve_session({"profile": "Profile 4"})
        self.assertEqual(name, "Profile 4")
        self.assertEqual(len(seen), 1)  # 缓存的 profile 优先，不浪费一次无效请求
        self.assertIn("sessionid=good", header)
        self.assertIsNotNone(detail)

    def test_no_client_dir_raises(self):
        with patch.object(db_signin, "CLIENT_DIR", self.tmp / "nope"):
            with self.assertRaises(db_signin.NeedAuthError):
                db_signin.resolve_session({})

    def test_all_profiles_invalid_raises(self):
        with patch.object(db_signin, "CLIENT_DIR", self.client), \
             patch.object(db_signin, "profile_dirs", return_value=[self.client / "Default"]), \
             patch.object(db_signin, "cookie_db_path", return_value=self.tmp / "Cookies"), \
             patch.object(db_signin, "load_profile_cookies", return_value={"sessionid": "x"}), \
             patch.object(db_signin, "keychain_secret", return_value=("svc", b"pw")), \
             patch.object(db_signin, "post_json",
                          return_value={"code": db_common.CODE_LOGIN_EXPIRED}):
            with self.assertRaises(db_signin.NeedAuthError):
                db_signin.resolve_session({})


class DoctorTest(unittest.TestCase):
    def test_doctor_offline_reports_profiles(self):
        tmp = Path(tempfile.mkdtemp(prefix="db-doc-"))
        client = tmp / "Doubao"
        (client / "Profile 4").mkdir(parents=True)
        (client / "Profile 4" / "Cookies").write_bytes(b"")
        try:
            with patch.object(db_signin, "CLIENT_DIR", client), \
                 patch.object(db_signin, "profile_dirs", return_value=[client / "Profile 4"]), \
                 patch.object(db_signin, "cookie_db_path", return_value=client / "Profile 4" / "Cookies"), \
                 patch.object(db_signin, "keychain_available", return_value="Doubao Browser Safe Storage"), \
                 patch.object(db_signin, "keychain_secret", return_value=("svc", b"pw")), \
                 patch.object(db_signin, "load_profile_cookies", return_value={"sessionid": "x"}), \
                 patch.object(db_signin, "load_state", return_value={}):
                out = db_signin.doctor()
            self.assertEqual(out["result"], "OK")
            self.assertEqual(out["profiles"][0]["has_session"], True)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_doctor_without_keychain_needs_auth(self):
        with patch.object(db_signin, "keychain_available", return_value=None), \
             patch.object(db_signin, "load_state", return_value={}):
            out = db_signin.doctor()
        self.assertEqual(out["result"], "NEED_AUTH")
        self.assertTrue(out["issues"])


class TestNoActivityAndDryRun(unittest.TestCase):
    """710010702 归类（SIGNIN_CLOSED）与 dry-run 标签：两个真实的误报来源。"""

    def setUp(self):
        self.host = CheckinFlowTest()  # 复用同一套 fake 驱动
        self.host.setUp()

    def tearDown(self):
        self.host.tearDown()

    def test_signin_closed_is_transient_not_failure(self):
        # 2026-12-12 复核：710010702 是平台临时拒绝（灰度/风控），登录态正常。
        # 记 SIGNIN_CLOSED + needs_attention，等下趟重试；不计连续失败、不让 exit 1。
        code, out, calls = self.host.run_flow(
            checked_today=False, checkin_code=db_common.CODE_NO_ACTIVITY)
        self.assertEqual(code, 0, "已知临时状态不该让 launchd 每天记 exit 1")
        self.assertEqual(out["result"], "SIGNIN_CLOSED")
        self.assertTrue(out["needs_attention"])
        self.assertTrue(out.get("retry_next_run"))
        self.assertEqual(out.get("consecutive_failures"), 0,
                         "临时拒绝不该累加连续失败次数")
        self.assertEqual(len([c for c in calls if c[0].startswith(db_common.CHECKIN_URL)]), 1,
                         "账号/活动侧错误不应对 checkin 做额外重试")

    def test_no_activity_does_not_hit_failure_branch(self):
        _, out, _ = self.host.run_flow(
            checked_today=False, checkin_code=db_common.CODE_NO_ACTIVITY)
        self.assertNotIn("签到被拒", out.get("report", ""))

    def test_other_business_code_still_is_error_with_retry(self):
        code, out, _ = self.host.run_flow(checked_today=False, checkin_code=10086)
        self.assertEqual(code, 1)
        self.assertEqual(out["result"], "ERROR")
        self.assertTrue(out.get("retry_next_run"))

    def test_dry_run_reports_dry_run_not_already(self):
        code, out, calls = self.host.run_flow(checked_today=False, dry_run=True)
        self.assertEqual(code, 0)
        self.assertEqual(out["result"], "DRY_RUN")
        self.assertFalse([c for c in calls if c[0].startswith(db_common.CHECKIN_URL)],
                         "dry-run 绝不能发出签到请求")

    def test_dry_run_when_already_checked_in(self):
        code, out, _ = self.host.run_flow(checked_today=True, dry_run=True)
        self.assertEqual(code, 0)
        self.assertEqual(out["result"], "DRY_RUN")


if __name__ == "__main__":
    unittest.main()
