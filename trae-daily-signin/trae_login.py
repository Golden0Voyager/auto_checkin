#!/usr/bin/env python3
"""TRAE CN 网页授权登录：不装客户端，浏览器登录一次即可拿到签到所需凭据。

用法：
    python3 trae_login.py start          # 生成设备身份 + 授权链接
    python3 trae_login.py finish '<回调链接>'  # 用 AuthCode 换双令牌并落盘

协议参数来自社区项目 ggzhzc/workbuddy-trae-checkin（2026-11-02 更新），
经对照 Maquer/trae-signin 与 qilimixingkong/trae-checkin 的文档核对。
所有凭据只写本机，文件权限 600。
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import secrets
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

try:
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import ec
except ImportError:  # 允许在没有第三方包时靠系统 openssl 完成一次性登录
    serialization = ec = None

HERE = Path(__file__).resolve().parent
SESSION_PATH = HERE / ".login_session.json"
CRED_PATH = HERE / "credentials.json"

AUTHORIZE_BASE = "https://www.trae.cn/authorization"
API = "https://api.trae.cn"
EXCHANGE = API + "/trae/api/v3/oauth/ExchangeToken"
EXCHANGE_LEGACY = "https://api.trae.com.cn/cloudide/api/v3/trae/oauth/ExchangeToken"

CLIENT_ID = "ono9krqynydwx5"
PLATFORM = "IDE_PC"
OAUTH_APP_ID = "6eefa01c-1036-4c7e-9ca5-d891f63bfcd8"
APP_VERSION = "3.3.100"
PLUGIN_VERSION = "2.3.83560"
CALLBACK = "http://127.0.0.1:17388/authorize"

USER_AGENT = f"Trae/{APP_VERSION}"

_REFRESH_KEYS = {"refreshtoken", "refresh_token"}
_ACCESS_KEYS = {"accesstoken", "access_token", "token"}


def _atomic_json(path: Path, data: dict[str, Any]) -> None:
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, path)
    os.chmod(path, 0o600)


def _qs_quote(value: Any) -> str:
    """对齐 JS 的 encodeURIComponent + 保留 '/'。"""
    return urllib.parse.quote(str(value), safe="").replace("%2F", "/")


def _b64url(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def _random_hex(n_bytes: int) -> str:
    return secrets.token_hex(n_bytes)


def _device_id() -> str:
    """15 位十进制，首位非 0；32 位 hex / UUID 会被服务端判 9074。"""
    return str(secrets.randbelow(9) + 1) + "".join(str(secrets.randbelow(10)) for _ in range(14))


def _device_keypair() -> tuple[str, str]:
    """生成 P-256 设备密钥对（私钥 PKCS#8、公钥 SPKI）。无 cryptography 时用 openssl。"""
    if serialization is None:
        import subprocess
        import tempfile

        with tempfile.TemporaryDirectory() as td:
            sec1 = Path(td) / "ec.key"
            pkcs8 = Path(td) / "pkcs8.key"
            spki = Path(td) / "pub.pem"
            subprocess.run(["openssl", "ecparam", "-name", "prime256v1", "-genkey",
                            "-noout", "-out", str(sec1)], check=True, capture_output=True)
            subprocess.run(["openssl", "pkcs8", "-topk8", "-nocrypt", "-in", str(sec1),
                            "-out", str(pkcs8)], check=True, capture_output=True)
            subprocess.run(["openssl", "ec", "-in", str(sec1), "-pubout", "-out", str(spki)],
                           check=True, capture_output=True)
            return pkcs8.read_text(encoding="utf-8"), spki.read_text(encoding="utf-8")

    key = ec.generate_private_key(ec.SECP256R1())
    private_pem = key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    ).decode()
    public_pem = key.public_key().public_bytes(
        serialization.Encoding.PEM,
        serialization.PublicFormat.SubjectPublicKeyInfo,
    ).decode()
    return private_pem, public_pem


def _authorize_url(sess: dict[str, Any]) -> str:
    params = [
        ("login_version", "1"),
        ("auth_from", "trae"),
        ("login_channel", "native_ide"),
        ("plugin_version", PLUGIN_VERSION),
        ("auth_type", "local"),
        ("client_id", CLIENT_ID),
        ("redirect", "0"),
        ("login_trace_id", sess["trace"]),
        ("auth_callback_url", CALLBACK),
        ("machine_id", sess["machineId"]),
        ("device_id", sess["deviceId"]),
        ("x_device_id", sess["deviceId"]),
        ("x_machine_id", sess["machineId"]),
        ("x_device_brand", "PC"),
        ("x_device_type", "Windows"),
        ("x_os_version", "10.0.19045"),
        ("x_env", ""),
        ("x_app_version", APP_VERSION),
        ("x_app_type", "stable"),
        ("code_challenge", sess["challenge"]),
        ("code_challenge_method", "S256"),
        ("channel_name", "common"),
    ]
    query = "&".join(f"{k}={_qs_quote(v)}" for k, v in params)
    return f"{AUTHORIZE_BASE}?{query}"


def cmd_start() -> None:
    private_pem, public_pem = _device_keypair()
    verifier = _random_hex(32)
    sess = {
        "trace": _random_hex(8),
        "verifier": verifier,
        "challenge": _b64url(hashlib.sha256(verifier.encode()).digest()),
        "callback": CALLBACK,
        "deviceId": _device_id(),
        "machineId": _random_hex(16),
        "privateKeyPem": private_pem,
        "publicKeyPem": public_pem,
        "clientId": CLIENT_ID,
        "platform": PLATFORM,
        "createdAt": int(time.time()),
    }
    _atomic_json(SESSION_PATH, sess)
    print("授权链接（15 分钟内有效）：")
    print()
    print(_authorize_url(sess))
    print()
    print("操作：浏览器打开 → 抖音扫码 / 手机号登录 → 跳到打不开的 127.0.0.1 页面")
    print("→ 复制地址栏整段链接 → 执行 python3 trae_login.py finish '<链接>'")


def _post(url: str, body: dict[str, Any], headers: dict[str, str]) -> dict[str, Any]:
    req = urllib.request.Request(
        url,
        data=json.dumps(body).encode(),
        headers={"Content-Type": "application/json", **headers},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            return json.loads(resp.read())
    except urllib.error.HTTPError as e:
        return {"_http_error": e.code, "_body": e.read().decode(errors="ignore")[:300]}
    except Exception as e:  # noqa: BLE001
        return {"_error": str(e)}


def _redact(text: str) -> str:
    """日志/报错脱敏：抹掉疑似令牌的长串。"""
    import re

    text = re.sub(
        r"(?i)(token|authcode|codeverifier|signature|refresh_token|access_token)"
        r"(\"?\s*[:=]\s*\"?)([A-Za-z0-9._\-]{16,})",
        lambda m: m.group(1) + m.group(2) + "<redacted>",
        text,
    )
    return re.sub(r"\b[A-Za-z0-9._\-]{32,}\b", "<redacted>", text)


def _deep_find(obj: Any, keys: set[str], depth: int = 0) -> str:
    if depth > 8:
        return ""
    if isinstance(obj, dict):
        for k, v in obj.items():
            if str(k).lower() in keys and isinstance(v, str) and v.strip():
                return v.strip()
        for v in obj.values():
            hit = _deep_find(v, keys, depth + 1)
            if hit:
                return hit
    elif isinstance(obj, list):
        for v in obj:
            hit = _deep_find(v, keys, depth + 1)
            if hit:
                return hit
    return ""


def _callback_params(raw: str) -> dict[str, str]:
    """回调可能是完整 URL，也可能只有 query / 从会话快照里抠出的无 scheme 片段。"""
    if "://" not in raw and "?" not in raw:
        raw = f"{CALLBACK}?{raw}"
    q = urllib.parse.parse_qs(urllib.parse.urlsplit(raw).query)
    return {k: (v or [""])[0] for k, v in q.items()}


def _extract_auth_code(raw: str) -> str:
    q = _callback_params(raw)
    blob = q.get("authCodeInfo", "")
    if blob:
        try:
            code = str(json.loads(blob).get("AuthCode") or "").strip()
            if code:
                return code
        except json.JSONDecodeError:
            pass
    for key in ("code", "AuthCode", "authCode"):
        if q.get(key, "").strip():
            return q[key].strip()
    return ""


def _callback_host(raw: str) -> str:
    """回调里的 host 指定该账号实际归属的 API 域名，不能写死。"""
    host = _callback_params(raw).get("host", "").strip().rstrip("/")
    if host.startswith(("http://", "https://")):
        return host
    if host:
        return "https://" + host
    return API


def _callback_identity(raw: str) -> tuple[str, str]:
    q = _callback_params(raw)
    try:
        info = json.loads(q.get("userInfo", "{}"))
    except json.JSONDecodeError:
        info = {}
    return str(info.get("UserID") or ""), str(info.get("ScreenName") or "")


def cmd_finish(raw_url: str) -> None:
    if not SESSION_PATH.exists():
        print("错误：没有待完成的登录会话，请先执行 start", file=sys.stderr)
        sys.exit(1)
    if time.time() - SESSION_PATH.stat().st_mtime > 900:
        print("错误：登录会话已超过 15 分钟，请重新执行 start", file=sys.stderr)
        sys.exit(1)

    sess = json.loads(SESSION_PATH.read_text(encoding="utf-8"))
    raw_url = raw_url.strip().strip("'\"")
    auth_code = _extract_auth_code(raw_url)
    if not auth_code:
        print("错误：回调链接里找不到 AuthCode，请确认粘贴的是地址栏整段链接", file=sys.stderr)
        sys.exit(1)
    host_base = _callback_host(raw_url)
    uid, nickname = _callback_identity(raw_url)

    dev = {
        "DeviceID": sess["deviceId"],
        "MachineID": sess["machineId"],
        "PlatformCode": PLATFORM,
        "DeviceType": "PC",
        "DeviceName": "PC",
        "DeviceModel": "",
        "ClientVersion": APP_VERSION,
        "DevicePublicKey": sess["publicKeyPem"],
        "DeviceBrand": "",
        "DeviceCPU": "",
        "OSInfo": "Windows",
        "OSVersion": "10.0.19045",
    }
    base_headers = {
        "Accept": "*/*",
        "User-Agent": USER_AGENT,
        "x-device-id": sess["deviceId"],
        "x-app-id": OAUTH_APP_ID,
        "x-platform-code": PLATFORM,
    }

    variants = [
        (
            "DeviceInfo",
            host_base + "/trae/api/v3/oauth/ExchangeToken",
            {**base_headers, "x-cloudide-token": ""},
            {
                "ClientID": CLIENT_ID,
                "AuthCode": auth_code,
                "CodeVerifier": sess["verifier"],
                "DeviceInfo": dev,
                "IDEVersion": APP_VERSION,
            },
        ),
        (
            "AuthCode",
            EXCHANGE_LEGACY,
            base_headers,
            {
                "ClientID": CLIENT_ID,
                "AuthCode": auth_code,
                "CodeVerifier": sess["verifier"],
                "DeviceID": sess["deviceId"],
                "PlatformCode": PLATFORM,
            },
        ),
        (
            "Code",
            EXCHANGE_LEGACY,
            base_headers,
            {
                "ClientID": CLIENT_ID,
                "Code": auth_code,
                "CodeVerifier": sess["verifier"],
                "DeviceID": sess["deviceId"],
                "PlatformCode": PLATFORM,
            },
        ),
    ]

    errors: list[str] = []
    for tag, url, headers, body in variants:
        resp = _post(url, body, headers)
        refresh = _deep_find(resp, _REFRESH_KEYS)
        access = _deep_find(resp, _ACCESS_KEYS)
        if refresh:
            cred = {
                "obtained_at": int(time.time()),
                "exchange_variant": tag,
                "accessToken": access or refresh,
                "refreshToken": refresh,
                "deviceId": sess["deviceId"],
                "machineId": sess["machineId"],
                "privateKeyPem": sess["privateKeyPem"],
                "publicKeyPem": sess["publicKeyPem"],
                "clientId": CLIENT_ID,
                "platform": PLATFORM,
                "apiHost": host_base,
                "appVersion": APP_VERSION,
                "userId": uid,
                "nickname": nickname,
            }
            _atomic_json(CRED_PATH, cred)
            SESSION_PATH.unlink(missing_ok=True)
            print(f"✓ 登录成功（兑换端点 {tag}）")
            print(f"  账号 {nickname or uid or '(未知)'} · API {host_base}")
            print(f"  凭据已写入 {CRED_PATH}（权限 600）")
            print(f"  设备号 {sess['deviceId'][:4]}…{sess['deviceId'][-4:]}")
            return
        # 失败响应里可能夹带令牌，脱敏后再进 stderr
        safe = json.dumps(resp, ensure_ascii=False)[:200]
        safe = _redact(safe)
        errors.append(f"{tag}: {safe}")

    print("✗ 兑换失败，服务端返回：", file=sys.stderr)
    for line in errors:
        print("  " + line, file=sys.stderr)
    sys.exit(1)


def main() -> None:
    if len(sys.argv) < 2:
        print(__doc__)
        sys.exit(1)
    if sys.argv[1] == "start":
        cmd_start()
    elif sys.argv[1] == "finish" and len(sys.argv) >= 3:
        cmd_finish(sys.argv[2])
    else:
        print(__doc__)
        sys.exit(1)


if __name__ == "__main__":
    main()
