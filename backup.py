"""数据库备份：用 SQLite 原生备份 API，正确处理 WAL。

教训（2026-12-01）：WAL 模式下直接 `cp station.db` 会拷到一个空壳，
因为最新数据还在 -wal 文件里没合并。那次把测试数据cp丢了。
正确做法是 sqlite3 的 backup()，或先 WAL checkpoint 再拷。
"""
import os
import sqlite3

import paths
import sys
from datetime import datetime

BASE = paths.APP_DIR
DB = paths.DB_PATH
OUT = paths.BACKUP_DIR


def backup(tag=""):
    os.makedirs(OUT, exist_ok=True)
    ts = datetime.now().strftime("%Y%m%d-%H%M%S")
    name = f"station-{ts}{('-' + tag) if tag else ''}.db"
    dst = os.path.join(OUT, name)
    src = sqlite3.connect(DB)
    try:
        # 先做 checkpoint，把 -wal 内容并进主库
        try:
            src.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        except sqlite3.Error:
            pass
        out = sqlite3.connect(dst)
        with out:
            src.backup(out)          # 原生备份，事务安全
        out.close()
    finally:
        src.close()
    # 校验
    c = sqlite3.connect(dst)
    n = c.execute("SELECT COUNT(*) FROM version").fetchone()[0]
    m = c.execute("SELECT COUNT(*) FROM legacy_file").fetchone()[0]
    c.close()
    size = os.path.getsize(dst)
    print(f"✓ {dst}  ({size/1024:.0f} KB)  版本 {n} / 旧稿 {m}")
    return dst


def prune(keep=20):
    """只留最近 N 份。"""
    files = sorted(
        (os.path.join(OUT, f) for f in os.listdir(OUT) if f.endswith(".db")),
        key=os.path.getmtime, reverse=True)
    for f in files[keep:]:
        os.unlink(f)
        print(f"  清理旧备份 {os.path.basename(f)}")


if __name__ == "__main__":
    tag = sys.argv[1] if len(sys.argv) > 1 else ""
    backup(tag)
    prune()
