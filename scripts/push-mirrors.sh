#!/bin/bash
# 把子目录子树推送到各自的 GitHub 镜像仓库（保持云端 Actions 运行）。
# 首次运行会重写镜像 main 历史（force-with-lease），之后为增量推送。
set -eu

cd "$(dirname "$0")/.."

ensure_remote() {
  local name="$1" url="$2"
  git remote get-url "$name" >/dev/null 2>&1 || git remote add "$name" "$url"
}

ensure_remote dailycheckin-fork https://github.com/Golden0Voyager/dailycheckin.git

push_prefix() {
  local prefix="$1" remote="$2"
  echo "== subtree push: $prefix -> $remote"
  local split
  split="$(git subtree split --prefix="$prefix" main)"
  git push --force-with-lease "$remote" "$split:main"
}

push_prefix dailycheckin dailycheckin-fork
# rq-checkin 的独立仓库已删除（404），其云端执行走 dailycheckin 仓库的
# rq-checkin.yml workflow（dailycheckin/rq_checkin.py），无需单独镜像。
echo "done"
