#!/bin/bash
# Qoder 每日 Credits 自动领取 · macOS 封装器（CN 版 + 国际版）
#
# 上游 qoder_signin.py 的自动登录态读取只支持 Windows（DPAPI 解密
# Local State）。macOS 上的对应方案：
#   1. 借 Qoder 自带的 Electron 二进制（Node 模式）解密 auth.v1.dat 拿 token
#      ——见 qoder-token.js，零外部依赖（不需要单独装 node）
#   2. 通过 QODER_TOKEN 环境变量交给 qoder_signin.py 执行领取
#
# 两个版本各自独立领取，失败互不影响：
#   CN 版    → openapi.qoder.com.cn（默认端点，脚本硬编码）
#   国际版   → openapi.qoder.sh（来自国际版会话 authenticationContext 字段）
# 某版本未安装则跳过；某版本解密/领取失败不影响另一版本，日志分行标注。
#
# 每次运行都重新解密：token 定期过期（CN 约 7 天、国际版约 30 天），桌面端
# 登录后会刷新写入 auth.v1.dat；缓存 token 会在过期后静默 401。
#
# 由 launchd 任务 qoder-daily-credits 调用（见 install-qoder-launchd.sh），
# 也可手动运行：bash ~/Code/auto_checkin/qoder-daily/qoder-claim-macos.sh
set -u

DIR="$(cd "$(dirname "$0")" && pwd)"
TOKENJS="$DIR/qoder-token.js"
PY="/opt/homebrew/bin/python3"
SCRIPT="$DIR/qoder_signin.py"
INTL_SCRIPT="$DIR/qoder-intl-claim.py"
STUB_CN="/Applications/Qoder CN.app/Contents/MacOS/Qoder CN"
STUB_INTL="/Applications/Qoder.app/Contents/MacOS/Qoder"
BASE_INTL="https://openapi.qoder.sh"

emit() { printf '[%s] %s\n' "$1" "$2"; }

# 任选一个可用的 Electron 运行时跑解密脚本（解密逻辑与用哪个 app 无关，
# 钥匙串是系统级的；CN 优先，只装了国际版也能跑）
RUNTIME=""
for stub in "$STUB_CN" "$STUB_INTL"; do
  if [ -x "$stub" ]; then RUNTIME="$stub"; break; fi
done
if [ -z "$RUNTIME" ]; then
  emit ERROR '{"result":"ERROR","report":"未找到 Qoder 桌面端（CN 或国际版），请先安装并登录","needs_attention":true}'
  exit 1
fi
[ -x "$PY" ] || PY="/usr/bin/python3"
if [ ! -f "$SCRIPT" ] || [ ! -f "$TOKENJS" ] || [ ! -f "$INTL_SCRIPT" ]; then
  emit ERROR '{"result":"ERROR","report":"仓库文件不完整（qoder_signin.py / qoder-token.js / qoder-intl-claim.py），请 git pull","needs_attention":true}'
  exit 1
fi

ATTEMPTED=0
SUCCESS=0

# claim_edition <cn|intl> <日志标签> <stub路径> <脚本路径> [base_url]
claim_edition() {
  local edition="$1" label="$2" stub="$3" target_script="$4" base="${5:-}"

  if [ ! -x "$stub" ]; then
    emit "$label" '{"result":"SKIP","report":"未安装该版本，跳过","needs_attention":false}'
    return 2
  fi
  ATTEMPTED=$((ATTEMPTED + 1))

  local token
  # 解密失败的 TOKEN_ERROR 走 stderr，由 launchd 收进 err.log
  if ! token="$(ELECTRON_RUN_AS_NODE=1 "$RUNTIME" "$TOKENJS" "$edition")" || [ -z "$token" ]; then
    emit "$label" '{"result":"AUTH_ERROR","report":"登录态解密失败（详见 err.log）；请打开对应桌面端确认已登录","needs_attention":true}'
    return 1
  fi

  local out rc=0
  local uid=""
  # 国际版：用账号 uid 稳定派生 cosy-* 设备指纹（不再需要抓包）。
  # qoder-token.js --uid 只输出 uid，不暴露令牌。
  if [ "$edition" = "intl" ]; then
    uid="$(ELECTRON_RUN_AS_NODE=1 "$RUNTIME" "$TOKENJS" "$edition" --uid 2>/dev/null || true)"
  fi
  if [ -n "$base" ]; then
    out="$(QODER_TOKEN="$token" QODER_BASE_URL="$base" QODER_INTL_UID="$uid" "$PY" "$target_script")" || rc=1
  else
    out="$(QODER_TOKEN="$token" "$PY" "$target_script" auto)" || rc=1
  fi
  emit "$label" "$out"
  if [ "$rc" -eq 0 ]; then
    SUCCESS=$((SUCCESS + 1))
  fi
  return "$rc"
}

claim_edition cn   "Qoder CN  " "$STUB_CN"   "$SCRIPT"
claim_edition intl "Qoder Intl" "$STUB_INTL" "$INTL_SCRIPT" "$BASE_INTL"

# 只要成功了一个就不算失败；全部失败（或没有可领的版本）才退出非零
if [ "$ATTEMPTED" -gt 0 ] && [ "$SUCCESS" -eq 0 ]; then
  exit 1
fi
exit 0
