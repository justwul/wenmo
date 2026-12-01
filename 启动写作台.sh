#!/usr/bin/env bash
# 文墨 · 公文写作台（Linux 启动）
cd "$(dirname "$(readlink -f "$0")")" || exit 1

PY="$(command -v python3 || command -v python)"
if [ -z "$PY" ]; then
  echo "没找到 python3。先装：sudo apt install python3 python3-venv"
  exit 1
fi

exec "$PY" run.py
