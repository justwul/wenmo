"""公文写作台 · 词表初始化脚本（一次性，需手动执行）。

程序运行时**不会**往词库里补任何词。这个脚本只在你想要从头重建时用：

    ./.venv/bin/python scripts/init_words.py            # 只往空表里填
    ./.venv/bin/python scripts/init_words.py --force    # 清空后重建（危险）

词表从哪来（按优先级）：

1. `<数据目录>/seed/words.json` —— 你自己的词表，放这里就不会进版本库
2. 包内的 `seed/words.example.json` —— 只有公开政治术语与通用赛事名

格式就是导出备份的那个 JSON（「导出备份」按钮下载的文件可以直接改名丢进去）。
"""
import json
import os
import sys

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BASE)

import db      # noqa: E402
import paths   # noqa: E402
from tagger import LEXICON   # noqa: E402

USER_SEED = os.path.join(paths.SEED_DIR, "words.json")
EXAMPLE_SEED = os.path.join(BASE, "seed", "words.example.json")


def load_words():
    """读词表；返回 (items, 来源说明)。"""
    for path, label in ((USER_SEED, "你的词表"),
                        (EXAMPLE_SEED, "示例词表")):
        if not os.path.isfile(path):
            continue
        try:
            with open(path, encoding="utf-8") as f:
                data = json.load(f)
        except (OSError, ValueError) as exc:
            print(f"读不了 {path}：{exc}")
            continue
        items = data.get("items") if isinstance(data, dict) else data
        if isinstance(items, list) and items:
            return items, f"{label}（{path}）"
    return [], ""



def main(force=False):
    db.init_db()
    conn = db.get_conn()
    nw = conn.execute("SELECT COUNT(*) c FROM wordlist").fetchone()["c"]
    nl = conn.execute("SELECT COUNT(*) c FROM lexicon").fetchone()["c"]
    if not force and (nw or nl):
        print(f"词库非空（正负词 {nw} 条 / 打标词 {nl} 条），未做任何改动。")
        print("确实要重建，加 --force。")
        return

    words, source = load_words()
    if not words:
        print("没找到可用词表。把你的词表 JSON 放到：")
        print(f"  {USER_SEED}")
        print("或者照 seed/words.example.json 的格式准备一份。")
        return
    print(f"词表来源：{source}")

    if force:
        conn.execute("DELETE FROM wordlist")
        conn.execute("DELETE FROM lexicon")
        conn.commit()
        print("已清空原词库。")

    n = 0
    for item in words:
        kind = item.get("kind") or "pos"
        cat = (item.get("category") or "其他").strip() or "其他"
        text = (item.get("text") or "").strip()
        if not text:
            continue
        cur = conn.execute(
            "INSERT OR IGNORE INTO wordlist (text,kind,category,variants,note)"
            " VALUES (?,?,?,?,?)",
            (text, kind, cat,
             json.dumps(item.get("variants") or [], ensure_ascii=False),
             item.get("note") or ""))
        n += cur.rowcount
    m = 0
    for cat, ws in LEXICON.items():
        for w in ws:
            cur = conn.execute(
                "INSERT OR IGNORE INTO lexicon (category, word) VALUES (?,?)",
                (cat, w))
            m += cur.rowcount
    conn.commit()
    print(f"正负词库 +{n} 条，打标词表 +{m} 条。")


if __name__ == "__main__":
    main("--force" in sys.argv)
