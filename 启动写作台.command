#!/bin/bash
# 文墨 · 公文写作台（macOS 双击启动）
# 真正的启动逻辑在 run.py，这里只负责找到 python 并转交。
cd "$(dirname "${BASH_SOURCE[0]}")" || exit 1

PY="$(command -v python3 || command -v python)"
if [ -z "$PY" ]; then
  echo "没找到 python3。先装一个：https://www.python.org/downloads/"
  read -r -p "按回车关闭…" _
  exit 1
fi

exec "$PY" run.py
