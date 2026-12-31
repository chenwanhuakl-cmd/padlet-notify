#!/usr/bin/env python3
"""檢查多益題庫有沒有做壞。每次補題之後跑一次，workflow 發題前也會跑。

用法：python toeic/tools/check_bank.py

會擋下來的錯（exit 1）：
  題號或 seq 重複、正解不在選項裡、選項不是 ABCD 四個、選項內容重複、
  沒寫解析、Part 5 題幹忘了挖空、Part 6/7 找不到文章、
  Part 6 文章裡的 ---(n)--- 跟題目的格號對不上。

只警告不擋的（exit 0）：
  正解集中在某幾個字母（差太多的話光猜那個字母就有假的高分）、
  同一篇文章裡四題正解都一樣、連續三題以上同一個字母。
"""

import collections
import json
import os
import re
import sys

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
LETTERS = "ABCD"


def load(name):
    """公開題庫 ＋ 私有題庫（書上的原題，workflow 抓到 toeic/private/）。

    quiz.py 發題時用的是兩份合起來的，所以這裡也要合起來驗——
    只驗公開那份的話，書的題做壞了會一路發到她手機上。
    """
    out = []
    for base, origin in ((os.path.join(HERE, "data"), "public"),
                         (os.path.join(HERE, "private", "data"), "book")):
        f = os.path.join(base, name)
        if os.path.exists(f):
            with open(f, encoding="utf-8") as fh:
                for x in json.load(fh):
                    x["_origin"] = origin
                    out.append(x)
    return out


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    qs = load("questions.json")
    passages = {p["id"]: p for p in load("passages.json")}
    bad, warn = [], []

    # seq 號段：1-999 給書上的題（排前面），1000 以上是自己寫的。
    # 排錯邊的話書的題會沉到後面，要等一百多題才輪到，等於白掃。
    for q in qs:
        n, want = q["seq"], ("< 1000" if q["_origin"] == "book" else ">= 1000")
        if (q["_origin"] == "book") != (n < 1000):
            bad.append(f"{q['id']} 是{'書上的' if q['_origin'] == 'book' else '自己寫的'}題，"
                       f"seq 應該 {want}，實際 {n}")

    # 題幹重複：書本身就會把同一題放在自我診斷和章節裡各一次（第1章就有），
    # 之後掃到別章一定還會遇到。重複的話她會在兩週內答到同一句話，SRS 也亂掉。
    norm = collections.defaultdict(list)
    for q in qs:
        k = re.sub(r"[^a-z]", "", q["stem"].lower())
        if q["part"] == 5 and k:
            norm[k].append(q["id"])
    for k, ids in norm.items():
        if len(ids) > 1:
            bad.append(f"題幹一字不差地重複：{'、'.join(ids)}")

    for key in ("id", "seq"):
        for v, n in collections.Counter(q[key] for q in qs).items():
            if n > 1:
                bad.append(f"{key} 重複：{v}（{n} 次）")

    for q in qs:
        qid = q["id"]
        if sorted(q["options"]) != list(LETTERS):
            bad.append(f"{qid} 選項不是 ABCD：{sorted(q['options'])}")
            continue
        if q["answer"] not in q["options"]:
            bad.append(f"{qid} 正解 {q['answer']} 不在選項裡")
        if len(set(q["options"].values())) != 4:
            bad.append(f"{qid} 有兩個選項內容一模一樣")
        if not q.get("explain"):
            bad.append(f"{qid} 沒寫解析")
        if q["part"] == 5:
            if q.get("passage"):
                bad.append(f"{qid} 是 Part 5，不該掛文章")
            if "-------" not in q["stem"]:
                bad.append(f"{qid} 是 Part 5，題幹沒有 ------- 空格")
        else:
            if not q.get("passage"):
                bad.append(f"{qid} 是 Part {q['part']}，少了文章")
            elif q["passage"] not in passages:
                bad.append(f"{qid} 找不到文章 {q['passage']}")

    # Part 6：文章裡挖的空和題目的格號要一一對應
    for pid, p in passages.items():
        if p["part"] != 6:
            continue
        marks = sorted(int(m) for m in re.findall(r"---\((\d+)\)---", p["text"]))
        mine = sorted(int(m.group(1))
                      for q in qs if q.get("passage") == pid
                      for m in [re.search(r"\((\d+)\)", q["stem"])] if m)
        if marks != mine:
            bad.append(f"{pid} 文章空格 {marks} 與題目格號 {mine} 對不上")
    used = {p["id"] for q in qs if q.get("passage") for p in [passages[q["passage"]]]
            } if not bad else set()
    for pid in passages:
        if used and pid not in used:
            warn.append(f"文章 {pid} 沒有任何題目用到")

    dist = collections.Counter(q["answer"] for q in qs)
    if qs:
        hi, lo = max(dist.values(), default=0), min(dist.get(k, 0) for k in LETTERS)
        if hi > lo * 2 and hi - lo > 3:
            warn.append(f"正解分布不平均 {dict(sorted(dist.items()))}"
                        f"——光猜最多的那個字母就會有假的高分")

    for pid in passages:
        group = [q["answer"] for q in qs if q.get("passage") == pid]
        if len(group) > 1 and len(set(group)) == 1:
            warn.append(f"{pid} 整篇 {len(group)} 題正解都是 {group[0]}")

    order = [q["answer"] for q in sorted(qs, key=lambda q: q["seq"])]
    run = 1
    for i, (a, b) in enumerate(zip(order, order[1:]), 1):
        run = run + 1 if a == b else 1
        if run >= 3:
            warn.append(f"第 {i - 1}～{i + 1} 題正解連續三題都是 {b}")

    print(f"題目 {len(qs)} 題（Part 5：{sum(1 for q in qs if q['part'] == 5)}、"
          f"Part 6：{sum(1 for q in qs if q['part'] == 6)}、"
          f"Part 7：{sum(1 for q in qs if q['part'] == 7)}）、文章 {len(passages)} 篇")
    print(f"正解分布：{dict(sorted(dist.items()))}")
    for w in warn:
        print(f"⚠️  {w}")
    if bad:
        for b in bad:
            print(f"❌ {b}")
        sys.exit(f"題庫有 {len(bad)} 個問題，先修好再發題")
    print("✅ 題庫檢查通過")


if __name__ == "__main__":
    main()
