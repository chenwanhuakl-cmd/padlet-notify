"""把兩份 state.json 合併成一份，給 workflow 存檔用。

為什麼需要：發課的那一輪和收作答的那一輪會同時在跑，兩邊都改了 state.json。
git 做文字合併一定衝突，Save state 就整個失敗，這一輪的進度被丟掉——可是
課早就發到 Telegram 了。下一輪看到 last_sent_date 還是昨天，就把整天的課
再發一次。

用法：python tools/merge_state.py 遠端的.json 這一輪的.json 要寫出去的.json

合併原則：兩邊都有的東西，取「事情做得比較多」的那一邊。
  進度（tg_offset、next_lesson、review_tries）取大的；
  日期字串取晚的；
  作答紀錄取先按的那一次（跟 collect 裡「只算第一次」的規則一致）；
  SRS 取 box 比較高的（畢業的不要被打回去重練）。
"""

import json
import sys


def earlier_answer(a, b):
    """同一題在兩邊都有作答紀錄：以先按的那次為準，跟 collect 的規則一致。"""
    return a if a.get("at", "") <= b.get("at", "") else b


def merge(a, b, path=()):
    """a = 遠端已經有的，b = 這一輪算出來的。"""
    key = path[0] if path else None
    if isinstance(a, dict) and isinstance(b, dict):
        # 整筆取捨的特例：這些值內部有關聯，逐欄位挑會拼出一筆不存在的紀錄
        if len(path) == 2 and key in ("answers", "review_answers"):
            return earlier_answer(a, b)
        if len(path) == 2 and key == "sent":
            return a if a.get("date", "") > b.get("date", "") else b
        if len(path) == 2 and key == "srs":
            return a if a.get("box", 0) >= b.get("box", 0) else b
        if path == ("last_collect",):
            return a if a.get("at", "") >= b.get("at", "") else b
        if path == ("nums",):
            # 整批題目的流水號。逐欄位合併會把上一批的號碼留在這一批裡，
            # 「第 5 題」就會指到昨天那題。整筆取發得比較晚的那一批。
            return max((a, b), key=lambda x: x.get("at", ""))
        if path == ("progress_note",):
            # date 和 done 綁在一起：逐欄位取大的會把昨天的題數配上今天的日期，
            # 今天就要答超過那個數字才會再回報進度。整筆取日期新的（同日取多的）。
            return max((a, b), key=lambda x: (x.get("date", ""), x.get("done", 0)))
        out = dict(a)
        for k, v in b.items():
            out[k] = merge(a[k], v, path + (k,)) if k in a else v
        return out
    if isinstance(a, bool) or isinstance(b, bool):
        return b
    if isinstance(a, int) and isinstance(b, int):
        return max(a, b)  # tg_offset、next_lesson、review_tries、missing_notified
    if isinstance(a, str) and isinstance(b, str):
        return max(a, b)  # 日期字串，晚的為準
    return b if b is not None else a


def main():
    remote, mine, out = sys.argv[1:4]
    with open(remote, encoding="utf-8") as f:
        a = json.load(f)
    with open(mine, encoding="utf-8") as f:
        b = json.load(f)
    with open(out, "w", encoding="utf-8", newline="\n") as f:
        json.dump(merge(a, b), f, ensure_ascii=False, indent=1)


if __name__ == "__main__":
    main()
