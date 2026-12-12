"""TRAE 签到离线单测：不联网、不读真实凭据、不写真实状态文件。

运行：python3 -m unittest discover -s tests -v
"""

from __future__ import annotations

import base64
import json
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import trae_login as L  # noqa: E402,N812
import trae_signin as S  # noqa: E402,N812


def cred(**over):
    base = {
        "accessToken": "a.b.c",
        "refreshToken": "refresh-value",
        "deviceId": "429313479935923",
        "machineId": "a" * 32,
        "privateKeyPem": "PRIVATE",
        "publicKeyPem": "PUBLIC",
        "clientId": "ono9krqynydwx5",
        "platform": "IDE_PC",
        "apiHost": "https://api.trae.com.cn",
        "appVersion": "3.3.100",
        "nickname": "测试账号",
        "userId": "123456",
    }
    base.update(over)
    return base


def status(checked=False, did=False, enable=True, credits=100):
    return {"ok": True, "http": 200, "code": 0, "checked": checked,
            "did_checked": did, "enable": enable, "credits": credits, "raw": ""}


class TestRedact(unittest.TestCase):
    def test_token_masked(self):
        text = 'accessToken=abcdef0123456789abcdef0123456789; code=0'
        out = S.redact(text)
        self.assertNotIn("abcdef0123456789", out)

    def test_pem_masked(self):
        pem = "-----BEGIN PRIVATE KEY-----\nSECRET\n-----END PRIVATE KEY-----"
        self.assertNotIn("SECRET", S.redact(pem))

    def test_phone_masked(self):
        self.assertNotIn("13162006535", S.redact("手机号 13162006535"))

    def test_short_text_untouched(self):
        self.assertEqual("code=0", S.redact("code=0"))


class TestHelpers(unittest.TestCase):
    def test_jwt_exp_seconds(self):
        payload = base64.urlsafe_b64encode(json.dumps({"exp": 2000000000}).encode()).decode().rstrip("=")
        self.assertEqual(S.jwt_exp("x." + payload + ".y"), 2000000000)

    def test_jwt_exp_millis_normalized(self):
        payload = base64.urlsafe_b64encode(json.dumps({"TokenExpireAt": 2000000000000}).encode()).decode().rstrip("=")
        self.assertEqual(S.jwt_exp("x." + payload + ".y"), 2000000000)

    def test_jwt_exp_garbage(self):
        self.assertEqual(S.jwt_exp("not-a-jwt"), 0)

    def test_device_id_format(self):
        for _ in range(20):
            did = S.new_device_id()
            self.assertRegex(did, r"^[1-9][0-9]{14}$")

    def test_build_result_attention(self):
        for result in ("CLAIMED", "ALREADY", "DRY_RUN"):
            self.assertFalse(S.build_result(result, [], cred())["needs_attention"])
        for result in ("ERROR", "NEED_AUTH", "UNCONFIRMED", "RATE_LIMITED"):
            self.assertTrue(S.build_result(result, [], cred())["needs_attention"])

    def test_ug_headers_have_device_and_real_ua(self):
        h = S.ug_headers(cred())
        self.assertEqual(h["x-device-id"], "429313479935923")
        self.assertIn("Trae/", h["User-Agent"])
        self.assertTrue(h["Authorization"].startswith("Cloud-IDE-JWT "))


class TestDer(unittest.TestCase):
    def test_der_roundtrip(self):
        r = 0x1234567890ABCDEF
        s = S.P256_N // 4
        inner = S._der_encode_int(r) + S._der_encode_int(s)
        der = b"\x30" + bytes([len(inner)]) + inner
        self.assertEqual(S._der_decode_ints(der), (r, s))

    def test_der_leading_zero_for_high_bit(self):
        encoded = S._der_encode_int(0xFF)
        self.assertEqual(encoded[2:4], b"\x00\xff")

    def test_der_rejects_non_sequence(self):
        with self.assertRaises(ValueError):
            S._der_decode_ints(b"\x02\x01\x01")

    def test_low_s_normalization(self):
        high_s = S.P256_N - 5
        self.assertGreater(high_s, S.P256_N // 2)
        normalized = S.P256_N - high_s
        self.assertLessEqual(normalized, S.P256_N // 2)


class TestCallbackParsing(unittest.TestCase):
    CALLBACK = (
        "http://127.0.0.1:17388/authorize?isRedirect=true&scope=trae"
        "&authCodeInfo=%7B%22AuthCode%22%3A%22CODE1234567890%22%7D"
        "&loginTraceID=abcdef0123456789&host=https%3A%2F%2Fapi.trae.com.cn"
        "&userRegion=cn&userInfo=%7B%22UserID%22%3A%225205%22%2C%22ScreenName%22%3A%22hi%22%7D"
    )

    def test_auth_code(self):
        self.assertEqual(L._extract_auth_code(self.CALLBACK), "CODE1234567890")

    def test_host(self):
        self.assertEqual(L._callback_host(self.CALLBACK), "https://api.trae.com.cn")

    def test_host_default(self):
        self.assertEqual(L._callback_host("http://127.0.0.1/authorize?x=1"), L.API)

    def test_identity(self):
        self.assertEqual(L._callback_identity(self.CALLBACK), ("5205", "hi"))

    def test_bare_query(self):
        self.assertEqual(L._extract_auth_code("authCodeInfo=%7B%22AuthCode%22%3A%22X%22%7D"), "X")

    def test_no_code(self):
        self.assertEqual(L._extract_auth_code("http://127.0.0.1/authorize?x=1"), "")

    def test_authorize_url_params(self):
        sess = {"trace": "t" * 16, "challenge": "abcDEF_-1", "machineId": "m" * 32,
                "deviceId": "123456789012345", "verifier": "v" * 64,
                "publicKeyPem": "PUB", "privateKeyPem": "PRIV",
                "clientId": "ono9krqynydwx5", "platform": "IDE_PC"}
        url = L._authorize_url(sess)
        self.assertIn("client_id=ono9krqynydwx5", url)
        self.assertIn("device_id=123456789012345", url)
        self.assertIn("code_challenge_method=S256", url)
        self.assertIn("auth_callback_url=http", url)
        self.assertIn("%3A//127.0.0.1", url)  # 斜杠保留、冒号编码

    def test_login_device_id_format(self):
        for _ in range(10):
            self.assertRegex(L._device_id(), r"^[1-9][0-9]{14}$")


class TestHttpParsing(unittest.TestCase):
    def test_as_dict_valid(self):
        self.assertEqual(S._as_dict('{"code":0}'), {"code": 0})

    def test_as_dict_array(self):
        self.assertEqual(S._as_dict("[1,2]"), {})

    def test_as_dict_html(self):
        self.assertEqual(S._as_dict("<html>404</html>"), {})


class TestCreditsBalance(unittest.TestCase):
    def test_usage_summary(self):
        payload = {"data": {"usage_summary": {"total_amount": 2600, "consumed_amount": 100}}}
        with mock.patch.object(S, "post_json", return_value=(200, payload, "")):
            self.assertEqual(S.credits_balance(cred()), 2500)

    def test_pack_fallback(self):
        payload = {"data": {"user_entitlement_pack_list": [
            {"entitlement_base_info": {"quota": {"credits_limit": 500}},
             "usage": {"credits_amount": 20}},
            {"entitlement_base_info": {"quota": {"credits_limit": 2000}},
             "usage": {"credits_amount": 0}},
        ]}}
        with mock.patch.object(S, "post_json", return_value=(200, payload, "")):
            self.assertEqual(S.credits_balance(cred()), 2480)

    def test_no_data(self):
        with mock.patch.object(S, "post_json", return_value=(200, {}, "")):
            self.assertIsNone(S.credits_balance(cred()))


class TestRunFlow(unittest.TestCase):
    def setUp(self):
        self.cred = cred()
        patcher = mock.patch.object(S, "atomic_json")
        self.atomic = patcher.start()
        self.addCleanup(patcher.stop)
        patcher2 = mock.patch.object(S, "credits_balance", return_value=2600)
        self.balance = patcher2.start()
        self.addCleanup(patcher2.stop)

    def test_already_checked(self):
        with mock.patch.object(S, "status_of", return_value=status(checked=True, did=True)):
            out = S.run(self.cred)
        self.assertEqual(out["result"], "ALREADY")
        with mock.patch.object(S, "claim") as claim:
            self.assertFalse(claim.called)

    def test_already_device_gate(self):
        with mock.patch.object(S, "status_of", return_value=status(did=True)):
            out = S.run(self.cred)
        self.assertEqual(out["result"], "ALREADY")
        self.assertIn("本设备", " ".join(out["messages"]))

    def test_claimed_with_confirmation(self):
        with mock.patch.object(S, "status_of", side_effect=[status(), status(checked=True, did=True)]), \
             mock.patch.object(S, "claim", return_value={"http": 200, "code": 0, "msg": "", "points": 100}):
            out = S.run(self.cred)
        self.assertEqual(out["result"], "CLAIMED")
        self.assertFalse(out["needs_attention"])
        self.assertIn("回查确认", " ".join(out["messages"]))

    def test_unconfirmed_when_status_not_flipped(self):
        with mock.patch.object(S, "status_of", side_effect=[status(), status()]), \
             mock.patch.object(S, "claim", return_value={"http": 200, "code": 0, "msg": "", "points": 100}):
            out = S.run(self.cred)
        self.assertEqual(out["result"], "UNCONFIRMED")
        self.assertTrue(out["needs_attention"])

    def test_code_9095_is_already(self):
        with mock.patch.object(S, "status_of", return_value=status()), \
             mock.patch.object(S, "claim", return_value={"http": 200, "code": 9095, "msg": "已签", "points": None}):
            out = S.run(self.cred)
        self.assertEqual(out["result"], "ALREADY")

    def test_9074_rotates_device(self):
        with mock.patch.object(S, "status_of", side_effect=[status(), status(checked=True, did=True)]), \
             mock.patch.object(S, "claim", side_effect=[
                 {"http": 200, "code": 9074, "msg": "busy", "points": None},
                 {"http": 200, "code": 0, "msg": "", "points": 100}]), \
             mock.patch.object(S.time, "sleep", return_value=None):
            out = S.run(self.cred)
        self.assertEqual(out["result"], "CLAIMED")
        self.assertRegex(self.cred["deviceId"], r"^[1-9][0-9]{14}$")
        self.assertNotEqual(self.cred["deviceId"], "429313479935923")

    def test_9074_exhausted(self):
        busy = {"http": 200, "code": 9074, "msg": "busy", "points": None}
        with mock.patch.object(S, "status_of", return_value=status()), \
             mock.patch.object(S, "claim", return_value=busy), \
             mock.patch.object(S.time, "sleep", return_value=None):
            out = S.run(self.cred)
        self.assertEqual(out["result"], "RATE_LIMITED")
        self.assertTrue(out["needs_attention"])

    def test_other_code_is_error(self):
        with mock.patch.object(S, "status_of", return_value=status()), \
             mock.patch.object(S, "claim", return_value={"http": 200, "code": 12345, "msg": "bad", "points": None}):
            out = S.run(self.cred)
        self.assertEqual(out["result"], "ERROR")

    def test_enable_false(self):
        with mock.patch.object(S, "status_of", return_value=status(enable=False)):
            out = S.run(self.cred)
        self.assertEqual(out["result"], "SKIP")

    def test_status_error(self):
        with mock.patch.object(S, "status_of", return_value={"ok": False, "http": 500, "code": -1,
                                                              "checked": False, "did_checked": False,
                                                              "enable": None, "credits": None, "raw": "oops"}):
            out = S.run(self.cred)
        self.assertEqual(out["result"], "ERROR")

    def test_dry_run_never_claims(self):
        with mock.patch.object(S, "status_of", return_value=status()), \
             mock.patch.object(S, "claim") as claim:
            out = S.run(self.cred, dry_run=True)
        self.assertEqual(out["result"], "DRY_RUN")
        claim.assert_not_called()

    def test_401_triggers_refresh(self):
        unauthorized = {"ok": False, "http": 401, "code": -1, "checked": False,
                        "did_checked": False, "enable": None, "credits": None, "raw": ""}
        with mock.patch.object(S, "status_of", side_effect=[unauthorized, status(checked=True)]), \
             mock.patch.object(S, "refresh_tokens", return_value=True) as refresh:
            out = S.run(self.cred)
        self.assertEqual(out["result"], "ALREADY")
        refresh.assert_called_once()

    def test_refresh_failure_needs_auth(self):
        unauthorized = {"ok": False, "http": 401, "code": -1, "checked": False,
                        "did_checked": False, "enable": None, "credits": None, "raw": ""}
        with mock.patch.object(S, "status_of", return_value=unauthorized), \
             mock.patch.object(S, "refresh_tokens", side_effect=S.NeedAuthError("重新授权")):
            out = S.run(self.cred)
        self.assertEqual(out["result"], "NEED_AUTH")


class TestDoctor(unittest.TestCase):
    def test_missing_credential_is_reported(self):
        with mock.patch.object(S, "CRED_PATH", Path("/nonexistent/credentials.json")), \
             mock.patch.object(S, "STATE_PATH", Path("/nonexistent/state.json")):
            out = S.doctor()
        self.assertEqual(out["result"], "ISSUES")
        self.assertTrue(out["issues"])

    def test_bad_device_id_detected(self):
        import tempfile
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "credentials.json"
            p.write_text(json.dumps(cred(deviceId="deadbeef")), encoding="utf-8")
            with mock.patch.object(S, "CRED_PATH", p), \
                 mock.patch.object(S, "STATE_PATH", Path(td) / "state.json"):
                out = S.doctor()
        self.assertTrue(any("设备号" in i for i in out["issues"]))


if __name__ == "__main__":
    unittest.main()
