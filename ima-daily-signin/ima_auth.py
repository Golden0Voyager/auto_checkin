#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""ima 凭证获取 / 失效恢复（微信扫码，只需扫一次）。

    python3 ima_auth.py                    首次授权，或凭证失效后重新授权
    python3 ima_auth.py --to me@qq.com     同时把二维码发到邮箱（云端用）
    python3 ima_auth.py --dry-run          只生成二维码，不轮询、不写凭证
    python3 ima_auth.py --force            跳过存活检查，强制重新扫码
    python3 ima_auth.py --test-mail --to me@qq.com   只验证 SMTP 配置

流程：微信 qrconnect 二维码 → 手机确认 → code 换 refresh_token → 原子写入
credentials.json（权限 600，旧文件备份为 .json.bak）。

为什么必须扫码：ima 无账号密码通道，access token 仅 2 小时有效，
长期凭证只能由微信 OAuth 授权换取。协议事实参考
https://github.com/LeapYa/ima-qiandao （2026-11-11 核实，上游无 LICENSE）。
"""
import argparse
import os
import re
import secrets
import smtplib
import sys
import time
import urllib.parse
import urllib.request
import uuid
from email.mime.image import MIMEImage
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from pathlib import Path

from ima_common import (
    CRED_FILE,
    LOGIN_URL,
    REFRESH_URL,
    load_credentials,
    post_json,
    save_credentials,
    stamp,
)

APPID = "wx0d63f5de059f1d52"
CHECKIN_PAGE = "https://ima.qq.com/copilot-token-daily-checkin/pc"
WX_AUTH = "https://ima.qq.com/wx-auth/"
QRCONNECT_URL = "https://open.weixin.qq.com/connect/qrconnect"
QRCODE_URL = "https://open.weixin.qq.com/connect/qrcode/"
POLL_URL = "https://lp.open.weixin.qq.com/connect/l/qrconnect?uuid="

UA = {"User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0 Safari/537.36"}
ACCOUNT_TYPE_WX = 2
QR_MAX_ATTEMPTS = 3
QR_LIFETIME_SECONDS = 300
HERE = Path(__file__).resolve().parent
QR_FILE = HERE / "login_qr.png"


def save_qr_image(data):
    """按真实格式保存二维码。

    2026-11-11 实测 /connect/qrcode/<uuid> 返回 470x470 JPEG，
    若强行存成 .png，部分扫码工具与邮件客户端会读不出来。
    """
    path = QR_FILE.with_suffix(".jpg") if data[:3] == b"\xff\xd8\xff" else QR_FILE
    path.write_bytes(data)
    return path


def http_get(url, timeout=30):
    req = urllib.request.Request(url, headers=UA)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read()


def new_guid():
    """16 位数字设备标识；服务端只当标识用，不做签名校验。"""
    return str(secrets.randbelow(9 * 10**15) + 10**15)


def api_headers(cookie):
    """授权链路只用最小请求头，与签到页的 Origin/Referer 头隔离，互不影响。"""
    return {
        "Content-Type": "application/json",
        "from_browser_ima": "1",
        "extension_version": "5.17.2",
        "x-ima-cookie": cookie,
    }


def credential_alive(cred):
    device_cookie = "IMA-GUID=%s; PLATFORM=H5" % cred["ima_guid"]
    body = {"userId": cred["ima_uid"], "refreshToken": cred["refresh_token"], "tokenType": -1}
    data = post_json(REFRESH_URL, body, api_headers(device_cookie))
    return data.get("code") == 0 and bool(data.get("token")), "code=%s msg=%s" % (
        data.get("code"), data.get("msg"))


def gen_qr():
    state = uuid.uuid4().hex
    redirect_uri = WX_AUTH + "?v=2&r=" + urllib.parse.quote(CHECKIN_PAGE, safe="")
    page_url = (
        QRCONNECT_URL + "?appid=" + APPID
        + "&redirect_uri=" + urllib.parse.quote(redirect_uri, safe="")
        + "&response_type=code&scope=snsapi_login&state=" + state
        + "&login_type=jssdk&self_redirect=default#wechat_redirect"
    )
    html = http_get(page_url).decode("utf-8", "replace")
    m = (re.search(r'uuid\s*=\s*["\']([0-9a-zA-Z=_\-]+)["\']', html)
         or re.search(r'"uuid"\s*:\s*"([0-9a-zA-Z=_\-]+)"', html)
         or re.search(r"/qrcode/([0-9a-zA-Z=_\-]+)", html))
    if not m:
        raise RuntimeError("授权页未找到 uuid（页面可能改版，长度 %d）" % len(html))
    qr_uuid = m.group(1)
    return qr_uuid, http_get(QRCODE_URL + qr_uuid)


def poll_code(qr_uuid, deadline):
    while time.time() < deadline:
        try:
            body = http_get(POLL_URL + qr_uuid, timeout=40).decode("utf-8", "replace")
        except Exception:
            time.sleep(2)
            continue
        m = re.search(r"wx_errcode=(\d+)", body)
        err = int(m.group(1)) if m else -1
        if err == 405:
            m2 = re.search(r"wx_code='([^']*)'", body)
            return m2.group(1) if m2 else None
        if err in (402, 403):
            return None
        time.sleep(2)  # 408 等待扫码 / 404 已扫待确认
    return None


def exchange(code, guid):
    body = {
        "accountType": ACCOUNT_TYPE_WX,
        "code": code,
        "authAppid": APPID,
        "clientInfo": {"guid": guid, "platform": 4, "qimei36": ""},
    }
    data = post_json(LOGIN_URL, body, api_headers("IMA-GUID=%s; PLATFORM=H5" % guid))
    if data.get("code") != 0:
        raise RuntimeError("登录失败 code=%s msg=%s" % (data.get("code"), data.get("msg")))
    def pick(*names):
        return next((data[n] for n in names if data.get(n)), None)

    cred = {
        "ima_uid": pick("userId", "user_id"),
        "uid_type": str(pick("idType", "id_type") or "2"),
        "ima_guid": guid,
        "refresh_token": pick("refreshToken", "refresh_token"),
        "saved_at": stamp(),
    }
    if not cred["refresh_token"]:
        raise RuntimeError("登录响应中没有 refresh_token")
    return cred


def smtp_config():
    host, user, password = (os.environ.get(k) for k in
                            ("IMA_SMTP_HOST", "IMA_SMTP_USER", "IMA_SMTP_PASS"))
    if not (host and user and password):
        raise RuntimeError("未配置 IMA_SMTP_HOST / IMA_SMTP_USER / IMA_SMTP_PASS")
    try:
        port = int(os.environ.get("IMA_SMTP_PORT", "465"))
    except ValueError:
        raise RuntimeError("IMA_SMTP_PORT 不是合法端口") from None
    return host, port, user, password


def send_mail(to, subject, text, png=None):
    host, port, user, password = smtp_config()
    msg = MIMEMultipart()
    msg["Subject"], msg["From"], msg["To"] = subject, user, to
    msg.attach(MIMEText(text, "plain", "utf-8"))
    if png:
        with open(png, "rb") as fp:
            img = MIMEImage(fp.read())
        img.add_header("Content-Disposition", "attachment", filename=Path(png).name)
        msg.attach(img)
    smtp = smtplib.SMTP_SSL(host, port, timeout=20) if port == 465 else smtplib.SMTP(host, port, timeout=20)
    try:
        if port != 465:
            smtp.starttls()
        smtp.login(user, password)
        smtp.sendmail(user, [to], msg.as_string())
    finally:
        try:
            smtp.quit()
        except Exception:
            pass
    print("      邮件已发送至 %s" % to)


def main():
    parser = argparse.ArgumentParser(description="ima 凭证获取/恢复（微信扫码）")
    parser.add_argument("--to", default=os.environ.get("IMA_MAIL_TO") or os.environ.get("IMA_SMTP_USER"),
                        help="二维码收件邮箱，默认取 IMA_MAIL_TO / IMA_SMTP_USER")
    parser.add_argument("--test-mail", action="store_true", help="只测试 SMTP 配置")
    parser.add_argument("--dry-run", action="store_true", help="只生成二维码，不轮询不写凭证")
    parser.add_argument("--force", action="store_true", help="跳过存活检查，强制重新扫码")
    parser.add_argument("--timeout", type=int, default=900, help="总轮询时限（秒）")
    args = parser.parse_args()

    if args.test_mail:
        if not args.to:
            sys.exit("[错误] 需要 --to 指定收件人")
        send_mail(args.to, "ima 签到 SMTP 配置测试", "收到说明邮件配置正确，二维码可以正常送达。")
        print("SMTP 配置正确")
        return 0

    old = {}
    if CRED_FILE.exists():
        try:
            old = load_credentials()
        except Exception as exc:
            print("[提示] 旧凭证不可读，将重新授权：%s" % exc)
    guid = old.get("ima_guid") or new_guid()

    if old and not args.force:
        print("[1/4] 检查现有凭证...")
        alive, why = credential_alive(old)
        if alive:
            print("      凭证仍然有效，无需扫码。")
            return 0
        print("      凭证已失效（%s），进入扫码流程。" % why)
    else:
        print("[1/4] 首次授权%s。" % ("（--force）" if args.force else ""))

    print("[2/4] 生成微信登录二维码...")
    deadline = time.time() + args.timeout
    code = None
    for attempt in range(1, QR_MAX_ATTEMPTS + 1):
        try:
            qr_uuid, png = gen_qr()
        except Exception as exc:
            sys.exit("[错误] 生成二维码失败: %s" % exc)
        qr_path = save_qr_image(png)
        print("      第 %d 张二维码: %s" % (attempt, qr_path))
        if args.to:
            try:
                send_mail(
                    args.to,
                    "ima 登录二维码 - 请微信扫码",
                    "请用微信扫描附件二维码并确认登录。二维码 5 分钟有效。",
                    str(qr_path),
                )
            except Exception as exc:
                if os.environ.get("GITHUB_ACTIONS") == "true":
                    sys.exit("[错误] 二维码无法送达：%s" % exc)
                print("      [警告] 邮件发送失败：%s（可直接打开上面的 PNG 扫码）" % exc)
        if args.dry_run:
            print("[dry-run] 只生成二维码，未轮询、未写凭证。")
            return 0
        print("[3/4] 等待微信扫码确认（二维码约 5 分钟有效）...")
        code = poll_code(qr_uuid, min(deadline, time.time() + QR_LIFETIME_SECONDS))
        if code or time.time() >= deadline:
            break
        print("      二维码已过期或未扫，自动换一张...")
    if not code:
        sys.exit("[失败] 超时未完成扫码，请重新运行本脚本。")

    print("[4/4] 换取并保存凭证...")
    try:
        cred = exchange(code, guid)
    except Exception as exc:
        sys.exit("[错误] %s" % exc)
    path = save_credentials(cred)
    print("      已写入 %s（权限 600，旧文件备份为 .json.bak）" % path)
    alive, why = credential_alive(cred)
    print("      新凭证验证%s" % ("通过，可以安装定时任务了" if alive else "未通过: %s" % why))
    return 0 if alive else 1


if __name__ == "__main__":
    sys.exit(main())
