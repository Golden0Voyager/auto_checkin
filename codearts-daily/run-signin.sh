#!/bin/bash
# CodeArts 每日福利 · launchd 入口
# 凭据：同目录 .codearts_env（单行 JSON，0600）；续期后的新凭据由上游脚本
# 自动写入 codearts_credentials.json（STORE_FILE），env 只需放登录那一份。
set -u

DIR="$(cd "$(dirname "$0")" && pwd)"
PY="$DIR/.venv/bin/python"

if [ ! -x "$PY" ]; then
  PY="/opt/homebrew/bin/python3"
fi
if [ ! -x "$PY" ]; then
  echo '{"result":"ERROR","report":"找不到可用的 Python 3（.venv 未创建）","needs_attention":true}'
  exit 1
fi

ENV_FILE="$DIR/.codearts_env"
if [ ! -f "$ENV_FILE" ]; then
  echo '{"result":"NEED_RELOGIN","report":"缺少 .codearts_env，请先跑 codearts_login.py 登录并写入","needs_attention":true}'
  exit 1
fi

export PYTHONIOENCODING=utf-8
CODEARTS_CREDENTIALS="$(cat "$ENV_FILE")"
export CODEARTS_CREDENTIALS
exec "$PY" "$DIR/codearts_daily.py" --no-notify
