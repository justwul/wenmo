#!/bin/bash
# 公文写作台 · 启动脚本
#
# 数据（稿件、词库、备份、Key）默认放在数据目录，与代码分离：
#   1. 环境变量 GONGWEN_DATA_DIR
#   2. 应用目录下的 data/（当里面已有 station.db 时沿用）
#   3. ~/.gongwen-station
#
# 端口默认 7801，可用环境变量 PORT 覆盖，或写进 <数据目录>/config.json 的 "port"。
set -e

DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$DIR"

PY="$DIR/.venv/bin/python"

if [ ! -x "$PY" ]; then
  echo "未找到虚拟环境，正在创建…"
  python3 -m venv .venv
  ./.venv/bin/pip install -q --upgrade pip
  ./.venv/bin/pip install -q -r requirements.txt
fi

DATA_DIR="$("$PY" -c 'import paths; print(paths.DATA_DIR)')"
PORT="$("$PY" -c 'import paths; print(paths.port())')"
mkdir -p "$DATA_DIR"

if lsof -nP -iTCP:"$PORT" -sTCP:LISTEN >/dev/null 2>&1; then
  echo "端口 $PORT 已被占用，尝试复用已有服务："
  echo "  http://127.0.0.1:$PORT"
  open "http://127.0.0.1:$PORT" 2>/dev/null || true
  exit 0
fi

echo "公文写作台"
echo "  代码：$DIR"
echo "  数据：$DATA_DIR"
echo "  地址：http://127.0.0.1:$PORT"
echo

PORT="$PORT" nohup "$PY" server.py > "$DATA_DIR/server.log" 2>&1 &
SRV=$!
echo "$SRV" > "$DATA_DIR/server.pid"

for i in $(seq 1 40); do
  if curl -s "http://127.0.0.1:$PORT/api/meta" >/dev/null 2>&1; then
    echo "已就绪（pid $SRV）"
    open "http://127.0.0.1:$PORT" 2>/dev/null || true
    exit 0
  fi
  sleep 0.25
done

echo "启动超时，最近日志："
tail -30 "$DATA_DIR/server.log"
exit 1
