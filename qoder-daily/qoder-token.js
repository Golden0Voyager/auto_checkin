'use strict';
/*
 * Qoder 登录态解密器（CN 版 / 国际版通用）。
 *
 * 运行方式（由 qoder-claim-macos.sh 调用，借助 Qoder 自带的 Electron
 * 二进制以 Node 模式执行，无需安装任何外部依赖）：
 *   ELECTRON_RUN_AS_NODE=1 "/Applications/Qoder CN.app/Contents/MacOS/Qoder CN" qoder-token.js cn
 *   ELECTRON_RUN_AS_NODE=1 "/Applications/Qoder.app/Contents/MacOS/Qoder"        qoder-token.js intl
 *
 * 背景：上游 qoder_signin.py 只在 Windows 上自动读取登录态——它用 DPAPI
 * 解开 Local State 里的 os_crypt 密钥。macOS 上凭据文件同样是 "v10" 前缀，
 * 但密钥来自钥匙串，用的是 Chromium OSCrypt 的 macOS 方案：
 *   key  = PBKDF2-HMAC-SHA1(钥匙串密码, "saltysalt", 1003 轮, 16 字节)
 *   算法 = AES-128-CBC，IV = 16 个空格（0x20），PKCS7 填充
 *   密文 = auth.v1.dat 去掉 "v10" 前缀后的全部字节（不嵌 nonce，与
 *         Windows 的 v10+nonce+GCM 同前缀不同格式，别混）
 *
 * 两个版本的钥匙串条目名不同（注意：叫 "Qoder Safe Storage" 的条目是别的
 * app 的，别读错）：
 *   CN 版   → "Qoder CN App Safe Storage" / "Qoder CN App Key"
 *   国际版  → "Qoder App Safe Storage"     / "Qoder App Key"
 *
 * 每次运行都重新解密，不缓存：token 定期过期（CN 约 7 天、国际版约 30 天），
 * 由桌面端负责刷新写入 auth.v1.dat；缓存 token 会在过期后静默 401。
 *
 * 只输出 token 本身（stdout）；诊断信息走 stderr，绝不打印 token。
 */
const { execFileSync } = require('child_process');
const fs = require('fs');
const crypto = require('crypto');
const os = require('os');
const path = require('path');

const EDITIONS = {
  cn: {
    service: 'Qoder CN App Safe Storage',
    account: 'Qoder CN App Key',
    authFile: 'com.qodercn.app.stable/auth.v1.dat',
    appName: 'Qoder CN',
  },
  intl: {
    service: 'Qoder App Safe Storage',
    account: 'Qoder App Key',
    authFile: 'com.qoder.app.stable/auth.v1.dat',
    appName: 'Qoder 国际版',
  },
};

function fail(message) {
  process.stderr.write('TOKEN_ERROR: ' + message + '\n');
  process.exit(1);
}

const edition = (process.argv[2] || 'cn').toLowerCase();
const config = EDITIONS[edition];
if (!config) {
  fail('未知版本参数：' + process.argv[2] + '（可用：cn / intl）');
}
// --info 模式：不输出 token，输出 "到期时间\t账号"（安装器预检用）
const wantInfo = process.argv.includes('--info');
// --uid 模式：只输出账号 uid。设备指纹由它稳定派生，不需要读 token，
// 也不会把令牌暴露给调用方。
const wantUid = process.argv.includes('--uid');

try {
  const password = execFileSync('security',
    ['find-generic-password', '-s', config.service, '-a', config.account, '-w'],
    { encoding: 'utf8' }).trim();
  if (!password) {
    fail('钥匙串中未找到 ' + config.service + '（' + config.appName + ' 可能未登录）');
  }

  const key = crypto.pbkdf2Sync(password, 'saltysalt', 1003, 16, 'sha1');

  const authPath = path.join(os.homedir(), 'Library/Application Support', config.authFile);
  const raw = fs.readFileSync(authPath);
  if (raw.slice(0, 3).toString() !== 'v10') {
    fail(config.appName + ' 的 auth.v1.dat 格式未知（无 v10 前缀，客户端可能已升级）');
  }

  const decipher = crypto.createDecipheriv('aes-128-cbc', key, Buffer.alloc(16, 0x20));
  const session = JSON.parse(
    Buffer.concat([decipher.update(raw.slice(3)), decipher.final()]).toString('utf8'));

  if (!session.token) {
    fail('会话 JSON 中没有 token 字段');
  }

  // 本地过期检查：给明确错误，而不是等服务端 401
  const expiresAt = session.expiresAt ? Date.parse(session.expiresAt) : NaN;
  if (Number.isFinite(expiresAt) && expiresAt <= Date.now()) {
    fail(config.appName + ' 登录态已于 ' + session.expiresAt + ' 过期，请打开桌面端刷新');
  }

  if (wantUid) {
    const uid = (session.user && session.user.id) || '';
    if (!uid) {
      fail('会话 JSON 中没有 user.id，无法派生设备指纹');
    }
    process.stdout.write(String(uid));
  } else if (wantInfo) {
    const who = (session.user && (session.user.name || session.user.email)) || '?';
    process.stdout.write((session.expiresAt || '?') + '\t' + who);
  } else {
    process.stdout.write(session.token);
  }
} catch (err) {
  fail(err && err.message ? err.message : String(err));
}
