#!/usr/bin/env python3
"""TRAE CN 每日签到：状态 → 领取 → 回查确认。

设计要点（协议来自社区项目，代码为独立实现）：
1. **两道闸门**：checked_in（账号今日）+ did_checked_in（设备今日），两者都为 false 才可领。
2. **code=0 不等于到账**：领取后必须用同一设备号回查 checked_in 是否翻转，
   否则标 UNCONFIRMED 并以非零码退出，交给下一趟排程重试。
3. **9074 是设备级 / 同 IP 突发限流**，不是账号封禁：换新设备号 + 递增间隔重试。
4. **凭据不出本机**：refreshToken + 设备私钥写 credentials.json（600），日志脱敏。
5. 令牌临期用 ECDSA P-256（低 s 归一化）签名换发，refreshToken 不轮换。
"""

from __future__ import annotations

import argparse
import base64
import json
import os
import re
import secrets
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

try:
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature, encode_dss_signature
except ImportError:  # 定时任务里没有第三方包也能跑：签名回落到系统 openssl
    hashes = serialization = ec = None
    decode_dss_signature = encode_dss_signature = None

HERE = Path(__file__).resolve().parent
CRED_PATH = HERE / "credentials.json"
STATE_PATH = HERE / ".trae_state.json"

UG_HOST = "https://api.trae.cn"
STATUS_PATH = "/trae/api/v2/ug/checkin_credits/status"
CLAIM_PATH = "/trae/api/v2/ug/checkin_credits/claim"
ENTITLE_PATH = "/trae/api/v2/pay/user_current_entitlement_list"
EXCHANGE_PATH = "/trae/api/v3/oauth/ExchangeToken"

IDE_VERSION = "1.107.1"
USER_AGENT = f"Trae/{IDE_VERSION}"
CLIENT_ID_OLD = "en1oxy7wnw8j9n"
REQ_BODY = {"req_source": 1}

CODE_OK = 0
CODE_ALREADY = 9095          # 今日已签
CODE_RATE_LIMIT = 9074       # 设备级 / 同 IP 短窗口限流
CODE_AUTH = (401, 403)
P256_N = 0xFFFFFFFF00000000FFFFFFFFFFFFFFFFBCE6FAADA7179E84F3B9CAC2FC632551

CST = timezone(timedelta(hours=8))


class NeedAuthError(Exception):
    """refreshToken 也救不回来，需要重新走一次网页授权。"""


# ────────────────────────────── 工具 ──────────────────────────────

def now_cst() -> datetime:
    return datetime.now(CST)


def today() -> str:
    return now_cst().strftime("%Y-%m-%d")


def stamp() -> str:
    return now_cst().strftime("%Y-%m-%d %H:%M:%S")


def redact(text: Any) -> str:
    """日志/异常脱敏：令牌、设备私钥、长十六进制串一律抹掉。"""
    s = str(text)
    s = re.sub(
        r"(?i)(token|authcode|codeverifier|signature|refresh_token|access_token)"
        r"(\"?\s*[:=]\s*\"?)([A-Za-z0-9._\-]{12,})",
        lambda m: m.group(1) + m.group(2) + "<redacted>", s,
    )
    s = re.sub(r"-----BEGIN [A-Z ]+-----[\s\S]*?-----END [A-Z ]+-----", "<pem>", s)
    s = re.sub(r"\b[A-Za-z0-9._\-]{28,}\b", "<redacted>", s)
    s = re.sub(r"(?<!\d)1[3-9]\d{9}(?!\d)", "<phone>", s)
    return s


def atomic_json(path: Path, data: dict[str, Any]) -> None:
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, path)
    os.chmod(path, 0o600)


def load_cred() -> dict[str, Any]:
    if not CRED_PATH.exists():
        raise NeedAuthError(f"缺少 {CRED_PATH}，请先运行 trae_login.py start / finish 完成网页授权")
    return json.loads(CRED_PATH.read_text(encoding="utf-8"))


def load_state() -> dict[str, Any]:
    try:
        d = json.loads(STATE_PATH.read_text(encoding="utf-8"))
        return d if isinstance(d, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


def jwt_exp(token: str) -> int:
    try:
        payload = token.split(".")[1]
        payload += "=" * (-len(payload) % 4)
        data = json.loads(base64.urlsafe_b64decode(payload))
        v = int(data.get("exp") or data.get("TokenExpireAt") or 0)
        return v // 1000 if v > 1e12 else v
    except Exception:  # noqa: BLE001 - 非 JWT 只是无法预判过期，不影响主流程
        return 0


def new_device_id() -> str:
    return str(secrets.randbelow(9) + 1) + "".join(str(secrets.randbelow(10)) for _ in range(14))


# ────────────────────────────── HTTP ──────────────────────────────

def ug_headers(cred: dict[str, Any]) -> dict[str, str]:
    h = {
        "Authorization": f"Cloud-IDE-JWT {cred['accessToken']}",
        "X-User-Region": "CN",
        "User-Agent": USER_AGENT,       # 默认 UA 会被判脚本 → 9074
        "Content-Type": "application/json",
        "Accept": "application/json",
        "x-device-type": "Windows",
        "x-os-version": "10.0.19045",
        "x-app-version": IDE_VERSION,
    }
    if cred.get("deviceId"):
        h["x-device-id"] = str(cred["deviceId"])
        h["X-Device-Id"] = str(cred["deviceId"])
    return h


def post_json(url: str, body: dict[str, Any], headers: dict[str, str], timeout: int = 20) -> tuple[int, dict[str, Any], str]:
    req = urllib.request.Request(
        url, data=json.dumps(body, ensure_ascii=False).encode(), headers=headers, method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", "ignore")
            return resp.status, _as_dict(raw), raw[:300]
    except urllib.error.HTTPError as e:
        raw = e.read().decode("utf-8", "ignore")
        return e.code, _as_dict(raw), raw[:300]
    except Exception as e:  # noqa: BLE001 - 定时任务里网络抖动不该崩
        return 0, {}, redact(e)


def _as_dict(raw: str) -> dict[str, Any]:
    try:
        d = json.loads(raw)
        return d if isinstance(d, dict) else {}
    except json.JSONDecodeError:
        return {}


# ────────────────────────────── 令牌续期 ──────────────────────────────

def _der_encode_int(n: int) -> bytes:
    raw = n.to_bytes((n.bit_length() + 7) // 8 or 1, "big")
    if raw[0] & 0x80:
        raw = b"\x00" + raw
    return b"\x02" + bytes([len(raw)]) + raw


def _der_decode_ints(der: bytes) -> tuple[int, int]:
    """解析 SEQUENCE { INTEGER r, INTEGER s }；只处理 ECDSA 的短长度形式。"""
    if not der or der[0] != 0x30:
        raise ValueError("签名不是 DER SEQUENCE")
    pos = 1
    length = der[pos]
    pos += 1
    if length & 0x80:
        n = length & 0x7F
        length = int.from_bytes(der[pos:pos + n], "big")
        pos += n
    end = pos + length

    def read_int(p: int) -> tuple[int, int]:
        if der[p] != 0x02:
            raise ValueError("签名缺少 INTEGER")
        size = der[p + 1]
        p += 2
        return int.from_bytes(der[p:p + size], "big"), p + size

    r, pos = read_int(pos)
    s, pos = read_int(pos)
    if pos > end:
        raise ValueError("DER 长度不匹配")
    return r, s


def _ec_sign_openssl(pem: str, data: bytes) -> str:
    """无 cryptography 时用系统 openssl 签名，再做低 s 归一化。"""
    import subprocess
    import tempfile

    with tempfile.TemporaryDirectory() as td:
        key_path = Path(td) / "device.key"
        data_path = Path(td) / "payload.bin"
        sig_path = Path(td) / "sig.der"
        key_path.write_text(pem, encoding="utf-8")
        os.chmod(key_path, 0o600)
        data_path.write_bytes(data)
        proc = subprocess.run(
            ["openssl", "dgst", "-sha256", "-sign", str(key_path), "-out", str(sig_path), str(data_path)],
            capture_output=True, timeout=20,
        )
        if proc.returncode != 0:
            raise NeedAuthError("openssl 设备签名失败：" + redact(proc.stderr.decode(errors="ignore")[:120]))
        r, s = _der_decode_ints(sig_path.read_bytes())

    if s > P256_N // 2:
        s = P256_N - s
    inner = _der_encode_int(r) + _der_encode_int(s)
    der = b"\x30" + bytes([len(inner)]) + inner
    return base64.b64encode(der).decode()


def _ec_sign_low_s(pem: str, data: bytes) -> str:
    if serialization is None:
        return _ec_sign_openssl(pem, data)
    key = serialization.load_pem_private_key(pem.encode(), password=None)
    der = key.sign(data, ec.ECDSA(hashes.SHA256()))
    r, s = decode_dss_signature(der)
    if s > P256_N // 2:
        s = P256_N - s
    return base64.b64encode(encode_dss_signature(r, s)).decode()


def refresh_tokens(cred: dict[str, Any]) -> bool:
    """用 refreshToken + 设备私钥签名换发 accessToken。成功写回凭据并返回 True。"""
    rt = str(cred.get("refreshToken") or "")
    if not rt or not cred.get("privateKeyPem"):
        raise NeedAuthError("凭据缺少 refreshToken 或设备私钥，需重新网页授权")

    combos = [
        (str(cred.get("clientId") or ""), str(cred.get("platform") or "IDE_PC")),
        (CLIENT_ID_OLD, "IDE_PC"),
        (CLIENT_ID_OLD, "SOLO_PC"),
    ]
    seen: set[tuple[str, str]] = set()
    errors: list[str] = []
    for client_id, platform in combos:
        if not client_id or (client_id, platform) in seen:
            continue
        seen.add((client_id, platform))
        ts = int(time.time())
        nonce = secrets.token_hex(16)
        canonical = "\n".join(["POST", EXCHANGE_PATH, client_id, rt, str(ts), nonce])
        signature = _ec_sign_low_s(cred["privateKeyPem"], canonical.encode())
        body = {
            "ClientID": client_id,
            "ClientSecret": "",
            "RefreshToken": rt,
            "DeviceInfo": {
                "DeviceID": cred.get("deviceId", ""),
                "MachineID": cred.get("machineId", ""),
                "PlatformCode": platform,
                "DeviceType": "PC",
                "DeviceName": "PC",
                "DeviceModel": "",
                "ClientVersion": IDE_VERSION,
                "DevicePublicKey": cred.get("publicKeyPem", ""),
                "DeviceBrand": "",
                "DeviceCPU": "",
                "OSInfo": "Windows",
                "OSVersion": "10.0.19045",
            },
            "DeviceProof": {"Timestamp": ts, "Nonce": nonce, "Signature": signature},
            "IDEVersion": IDE_VERSION,
        }
        status, data, raw = post_json(
            UG_HOST + EXCHANGE_PATH, body,
            {"Content-Type": "application/json", "Accept": "application/json",
             "User-Agent": USER_AGENT, "x-cloudide-token": ""},
        )
        result = data.get("Result") if isinstance(data.get("Result"), dict) else {}
        token = str(result.get("Token") or "")
        if status < 400 and token:
            cred["accessToken"] = token
            if result.get("RefreshToken"):
                cred["refreshToken"] = result["RefreshToken"]
            cred["refreshed_at"] = int(time.time())
            atomic_json(CRED_PATH, cred)
            return True
        err = data.get("ResponseMetadata", {}).get("Error", {}) if isinstance(data.get("ResponseMetadata"), dict) else {}
        errors.append(f"code={err.get('Code', data.get('code', '?'))}")
        if "10101" not in raw and "20403" not in raw:
            break
    raise NeedAuthError("令牌续期失败：" + " / ".join(errors) + "，需重新网页授权")


# ────────────────────────────── 业务接口 ──────────────────────────────

def status_of(cred: dict[str, Any]) -> dict[str, Any]:
    status, data, raw = post_json(UG_HOST + STATUS_PATH, REQ_BODY, ug_headers(cred))
    return {
        "ok": status == 200 and data.get("code", -1) == CODE_OK,
        "http": status,
        "code": data.get("code", -1),
        "checked": data.get("checked_in") is True,
        "did_checked": data.get("did_checked_in") is True,
        "enable": data.get("enable"),
        "credits": data.get("credits") if isinstance(data.get("credits"), (int, float)) else None,
        "raw": redact(raw[:160]),
    }


def claim(cred: dict[str, Any]) -> dict[str, Any]:
    status, data, raw = post_json(UG_HOST + CLAIM_PATH, REQ_BODY, ug_headers(cred))
    payload = data.get("data") if isinstance(data.get("data"), dict) else {}
    return {
        "http": status,
        "code": data.get("code", -1),
        "msg": redact(str(data.get("message") or raw[:160])),
        "points": payload.get("points") if isinstance(payload.get("points"), (int, float)) else None,
    }


def credits_balance(cred: dict[str, Any]) -> int | None:
    status, data, _ = post_json(
        UG_HOST + ENTITLE_PATH, {"require_usage": True}, ug_headers(cred),
    )
    if status >= 400 or not data:
        return None
    root = data.get("data") if isinstance(data.get("data"), dict) else data
    usage = root.get("usage_summary") if isinstance(root.get("usage_summary"), dict) else {}
    total, used = float(usage.get("total_amount") or 0), float(usage.get("consumed_amount") or 0)
    if total > 0:
        return int(total - used)
    packs = root.get("user_entitlement_pack_list") or []
    found, total_remaining = False, 0
    for p in packs:
        info = p.get("entitlement_base_info") or {}
        limit = float((info.get("quota") or {}).get("credits_limit") or 0)
        if limit > 0:
            found = True
            total_remaining += max(limit - float((p.get("usage") or {}).get("credits_amount") or 0), 0)
    return int(total_remaining) if found else None


# ────────────────────────────── 主流程 ──────────────────────────────

def build_result(result: str, messages: list[str], cred: dict[str, Any], **extra: Any) -> dict[str, Any]:
    return {
        "result": result,
        "time": stamp(),
        "account": cred.get("nickname") or "TRAE CN",
        "messages": messages,
        "needs_attention": result not in ("CLAIMED", "ALREADY", "DRY_RUN"),
        **extra,
    }


def run(cred: dict[str, Any], *, dry_run: bool = False) -> dict[str, Any]:
    messages: list[str] = []

    # 1. 令牌临期（< 1 小时）先续期，避免签到半路 401
    exp = jwt_exp(cred.get("accessToken", ""))
    if exp and exp - time.time() < 3600:
        try:
            refresh_tokens(cred)
            messages.append("令牌已续期")
        except NeedAuthError as e:
            return build_result("NEED_AUTH", [redact(e)], cred)

    # 2. 查询今日状态
    st = status_of(cred)
    if st["http"] in CODE_AUTH:
        try:
            refresh_tokens(cred)
            messages.append("401 后令牌已续期")
            st = status_of(cred)
        except NeedAuthError as e:
            return build_result("NEED_AUTH", [redact(e)], cred)
    if not st["ok"]:
        return build_result("ERROR", [f"状态接口异常 http={st['http']} code={st['code']} {st['raw']}"], cred)

    balance = credits_balance(cred)
    extra = {
        "checked_in": st["checked"], "did_checked_in": st["did_checked"],
        "today_credits": st["credits"], "balance": balance,
        "device_id_tail": str(cred.get("deviceId", ""))[-4:],
    }

    if dry_run:
        return build_result("DRY_RUN", ["仅查询状态，未领取"], cred, **extra)

    if st["checked"] or st["did_checked"]:
        which = "账号今日已签" if st["checked"] else "本设备今日已签"
        return build_result("ALREADY", [which, f"当前余额 {balance}" if balance is not None else "余额未知"], cred, **extra)

    if st["enable"] is False:
        return build_result("SKIP", ["活动未开放（enable=false）"], cred, **extra)

    # 3. 领取；9074 换设备号 + 递增退避
    for attempt in range(3):
        res = claim(cred)
        if res["code"] == CODE_OK:
            points = res["points"]
            messages.append("领取返回 code=0" + (f"，本次 +{int(points)} 积分" if points else ""))
            # 4. 回查确认：code=0 也可能没真到账
            after = status_of(cred)
            if after["ok"] and (after["checked"] or after["did_checked"]):
                messages.append("回查确认：签到状态已翻转")
                extra.update(checked_in=after["checked"], did_checked_in=after["did_checked"],
                             balance=credits_balance(cred))
                return build_result("CLAIMED", messages, cred, **extra)
            messages.append("回查未确认到账，下个排程自动重试")
            return build_result("UNCONFIRMED", messages, cred, **extra)

        if res["code"] == CODE_ALREADY:
            return build_result("ALREADY", ["服务端返回今日已签"], cred, **extra)

        if res["code"] == CODE_RATE_LIMIT:
            if attempt == 2:
                break
            cred["deviceId"] = new_device_id()
            atomic_json(CRED_PATH, cred)
            wait = 20 + attempt * 15
            messages.append(f"code=9074 设备限流，已换设备号并等待 {wait}s")
            time.sleep(wait)
            continue

        return build_result("ERROR", [f"领取失败 code={res['code']} {res['msg']}"], cred, **extra)

    return build_result("RATE_LIMITED", messages + ["连续 9074，冷却后由下趟排程重试"], cred, **extra)


def doctor() -> dict[str, Any]:
    issues: list[str] = []
    cred: dict[str, Any] = {}
    try:
        cred = load_cred()
    except NeedAuthError as e:
        issues.append(redact(e))
    if cred:
        for key in ("accessToken", "refreshToken", "deviceId", "privateKeyPem", "publicKeyPem"):
            if not cred.get(key):
                issues.append(f"凭据缺 {key}")
        if not re.fullmatch(r"[0-9]{12,20}", str(cred.get("deviceId", ""))):
            issues.append("设备号格式错误（应 12~20 位纯数字）")
        exp = jwt_exp(cred.get("accessToken", ""))
        if not exp:
            issues.append("accessToken 非 JWT，无法预判过期")
        elif exp - time.time() < 0:
            issues.append("accessToken 已过期，需续期或重新授权")
    st = load_state()
    return {
        "result": "OK" if not issues else "ISSUES",
        "time": stamp(),
        "issues": issues,
        "credential_file": str(CRED_PATH),
        "credential_mode": oct(CRED_PATH.stat().st_mode & 0o777) if CRED_PATH.exists() else None,
        "api_host": UG_HOST,
        "token_expires_at": datetime.fromtimestamp(exp, CST).strftime("%Y-%m-%d %H:%M") if cred and (exp := jwt_exp(cred.get("accessToken", ""))) else None,
        "last_success": st.get("last_success"),
        "consecutive_failures": st.get("consecutive_failures", 0),
        "report": "凭据就绪，可以自动签到" if not issues else "有项目需处理",
    }


def main() -> None:
    ap = argparse.ArgumentParser(description="TRAE CN 每日签到")
    ap.add_argument("--doctor", action="store_true", help="只做本地凭据自检，不联网")
    ap.add_argument("--probe", action="store_true", help="只读查询签到状态，不领取")
    ap.add_argument("--dry-run", action="store_true", help="联网但只查状态，不领取")
    ap.add_argument("--json", action="store_true", help="单行 JSON 输出（默认即是）")
    args = ap.parse_args()

    if args.doctor:
        print(json.dumps(doctor(), ensure_ascii=False))
        return
    try:
        cred = load_cred()
    except NeedAuthError as e:
        print(json.dumps(build_result("NEED_AUTH", [redact(e)], {}), ensure_ascii=False))
        sys.exit(2)

    if args.probe or args.dry_run:
        st = status_of(cred)
        out = build_result("DRY_RUN", ["仅查询状态，未领取"], cred,
                           checked_in=st["checked"], did_checked_in=st["did_checked"],
                           enable=st["enable"], today_credits=st["credits"],
                           balance=credits_balance(cred))
        print(json.dumps(out, ensure_ascii=False))
        return

    out = run(cred)
    st = load_state()
    if out["result"] in ("CLAIMED", "ALREADY"):
        st["last_success"] = today()
        st["last_checkin_date"] = today()
        st["consecutive_failures"] = 0
    else:
        st["consecutive_failures"] = int(st.get("consecutive_failures", 0)) + 1
    st["last_result"] = out["result"]
    st["last_balance"] = out.get("balance")
    atomic_json(STATE_PATH, st)
    print(json.dumps(out, ensure_ascii=False))
    sys.exit(0 if out["result"] in ("CLAIMED", "ALREADY") else 1)


if __name__ == "__main__":
    main()
