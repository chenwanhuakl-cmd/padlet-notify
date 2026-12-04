"""把 iPAS 公告試題 PDF 轉成題庫 JSON（ipas/data/exams.json）。

用法：python ipas/tools/parse_exams.py
需要 pdftotext（Git for Windows 的 ucrt64 有附）。來源 PDF 放在 ipas/source/（不進 git）。

公告試題是兩欄版面：左欄「答案 + 題號」（例如「C 4.」），右欄題目。用 pdftotext -layout
讀出來後：
  * 答案：每行開頭的「字母 題號.」一律收起來。
  * 題目：依「題幹 → (A) → (B) → (C) → (D)」的順序切。難的是 (D) 換行時，下一行是 (D)
    的後半段還是下一題的題幹？有兩種判斷法，兩種都試，取切出剛好 50 題、選項完整的那個：
      marker：有些考卷的題號跟題幹在同一行，那一行就是新題目的開頭。
      width ：有些考卷題號另成一欄，只能看 (D) 那行有沒有寫滿整行，寫滿才算換行接續。
"""

import json
import os
import re
import subprocess
import sys
import unicodedata

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC = os.path.join(ROOT, "source")
OUT = os.path.join(ROOT, "data", "exams.json")

TOKEN = re.compile(r"^\s*([A-D])\s*(\d{1,2})\.(?!\d)")
HEADER = re.compile(r"公告試題|第[一二]科：|考試日期|第\s*\d+\s*頁，共|^\s*答案\s*$|^\s*答案?\s*題\s*目\s*$|^\s*題\s*目\s*$|一、選擇題")


def pdf_text(path):
    return subprocess.run(["pdftotext", "-enc", "UTF-8", "-layout", path, "-"],
                          capture_output=True, check=True).stdout.decode("utf-8")


def width(s):
    return sum(2 if unicodedata.east_asian_width(c) in "WF" else 1 for c in s)


def exam_meta(name):
    m = re.match(r"(\d{3})年第?([一二三四\d])(?:梯次|次)", name)
    rounds = {"一": 1, "二": 2, "三": 3, "四": 4}
    return {"year": int(m.group(1)), "round": int(rounds.get(m.group(2), m.group(2))),
            "level": "中級" if "中級" in name else "初級",
            "subject": 1 if "第一科" in name else 2}


def normalize(text):
    text = text.translate(str.maketrans("ＡＢＣＤ（）", "ABCD()"))
    text = re.sub(r"\(([A-D])「\)", r"(\1)「", text)  # PDF 偶爾把引號擠進括號：(A「)
    return text


def read_lines(text):
    """回傳 (answers{題號: 字母}, [(行文字, 是否題目開頭)])"""
    answers, lines = {}, []
    for raw in normalize(text).replace("\f", "\n").split("\n"):
        m = TOKEN.match(raw)
        start = False
        if m:
            answers.setdefault(int(m.group(2)), m.group(1))
            raw = raw[m.end():]
            start = bool(raw.strip())
        if HEADER.search(raw):
            # 頁首跟題目擠在同一行時（少見），只丟掉頁首那一行
            continue
        s = raw.strip()
        if s:
            lines.append((s, start))
    return answers, lines


def split_questions(lines, mode):
    full_w = max(width(s) for s, _ in lines)
    qs, cur, part, prev = [], None, None, ""
    nxt = "A"
    for s, start in lines:
        m = re.match(r"^\(([A-D])\)", s)
        if m and cur is not None and m.group(1) == nxt and part is not None:
            part = nxt
            cur["options"][part] = s[m.end():]
            nxt = chr(ord(nxt) + 1) if nxt != "D" else "-"
        else:
            new_q = cur is None
            if part == "D":
                if mode == "marker":
                    new_q = start
                else:
                    new_q = width(prev) < full_w - 4
            if new_q:
                cur = {"stem": s, "options": {}}
                qs.append(cur)
                part, nxt = "stem", "A"
            elif part == "stem":
                cur["stem"] += "\n" + s
            else:
                cur["options"][part] += "\n" + s
        prev = s
    return qs


def split_raw(path):
    """另一種讀法（不加 -layout）：有些考卷這樣讀，答案會集中在每頁「答案」區、題號留在題幹前。
    回傳 (answers{題號: 字母}, [題目])，題目格式同 split_questions。"""
    text = normalize(subprocess.run(["pdftotext", "-enc", "UTF-8", path, "-"],
                                    capture_output=True, check=True).stdout.decode("utf-8"))
    letter = r"(?<![\w(（])([A-D])(?![\w)）])"
    seq, full = [], ""
    for page in text.split("\f"):
        body = re.sub(r"第\s*\d+\s*頁，共\s*\d+\s*頁", " ", page)
        body = re.sub(r"\d{3}\s*年第.{1,3}(?:次|梯次)[^\n]*", " ", body)
        body = re.sub(r"第[一二]科：\S+", " ", body)
        body = re.sub(r"考試日期：[^\n]*", " ", body).replace("一、選擇題", " ")
        head, sep, rest = body.partition("題目")
        if not sep:
            rest, head = body, ""
        page_ans = re.findall(letter, head.split("答案", 1)[-1])

        def take_inline(m):
            page_ans.append(m.group(1))
            return " " + m.group(2) + "."
        rest = re.sub(r"(?<![\w(（])([A-D])\s+(\d{1,2})\.", take_inline, rest)
        seq.extend(page_ans)
        full += " " + rest
    qs, pos, n, marks = [], 0, 1, []
    while True:
        m = re.compile(r"(?:^|\s)%d\.\s*(?=\S)" % n).search(full, pos)
        if not m:
            break
        marks.append((m.start(), m.end()))
        pos, n = m.end(), n + 1
    for i, (s, e) in enumerate(marks):
        body = full[e:marks[i + 1][0] if i + 1 < len(marks) else len(full)]
        parts = re.split(r"\(([A-D])\)", body)
        qs.append({"stem": parts[0], "options": {parts[k]: parts[k + 1] for k in range(1, len(parts) - 1, 2)}})
    return dict(enumerate(seq, 1)), qs


def tidy(s):
    s = s.replace("\n", " ")
    s = re.sub(r"\s+", " ", s)
    cjk = r"[　-〿一-鿿＀-￯「」『』（）【】]"
    s = re.sub(rf"(?<={cjk}) (?={cjk})", "", s)
    return s.strip().rstrip("；;").strip()


# 正常題幹的開頭；切錯時上一題 (D) 的尾巴會黏在下一題題幹前面（例如「新技術整合某物流公司…」）
STEM_START = re.compile(r"^\s*(某|下列|關於|在|若|一[家位個]|隨著|企業|當|許多|為|依|根據|以下|針對|假設|如果|有|"
                        r"使用|透過|面對|近年|現|ChatGPT|AI|[A-Za-z(（「])")


FIGURE = re.compile(r"附圖|下圖|上圖|如圖|參考圖|圖表|下表|如下表|上述結果|請回答後續|程式碼如下|以下程式")


def good(qs, mode):
    if len(qs) != 50 or not all(sorted(q["options"]) == ["A", "B", "C", "D"] for q in qs):
        return False
    if mode == "width":  # 只有 width 會把 (D) 的尾巴切到下一題，raw / marker 是靠題號切的
        return sum(not STEM_START.match(tidy(q["stem"])) for q in qs) <= 5
    return True


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    bank, problems = [], []
    for name in sorted(os.listdir(SRC)):
        if "試題" not in name or not name.endswith(".pdf"):
            continue
        meta = exam_meta(name)
        path = os.path.join(SRC, name)
        tag = f"{meta['year']}-{meta['round']}-{meta['level']}-{meta['subject']}"
        lay_ans, lines = read_lines(pdf_text(path))
        raw_ans, raw_qs = split_raw(path)
        tries = {"marker": (lay_ans, split_questions(lines, "marker")),
                 "width": (lay_ans, split_questions(lines, "width")),
                 "raw": (raw_ans, raw_qs)}
        full = list(range(1, 51))
        mode = next((m for m, (a, q) in tries.items() if good(q, m) and sorted(a) == full), None)
        if mode is None:
            problems.append(f"{tag}: 切不乾淨，先跳過（" + "，".join(
                f"{m} {len(q)}題/{len(a)}答" for m, (a, q) in tries.items()) + "）")
            print(f"{tag}: 跳過")
            continue
        answers, qs = tries[mode]
        for num, q in enumerate(qs, 1):
            bank.append({
                "id": f"{meta['year']}{meta['round']}{'M' if meta['level'] == '中級' else 'B'}{meta['subject']}-{num:02d}",
                **meta, "no": num, "answer": answers.get(num),
                "stem": tidy(q["stem"]), "options": {k: tidy(v) for k, v in sorted(q["options"].items())},
            })
            # 要看圖或屬於題組的題目，Telegram 上看不到圖，每日推送不挑
            text = bank[-1]["stem"] + "".join(bank[-1]["options"].values())
            if FIGURE.search(text) or len(bank[-1]["stem"]) < 15:
                bank[-1]["figure"] = True
        print(f"{tag}: {len(qs)} 題（{mode}）/ {len(answers)} 個答案")
    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    with open(OUT, "w", encoding="utf-8") as f:
        json.dump(bank, f, ensure_ascii=False, indent=1)
    print(f"共 {len(bank)} 題 → {OUT}")
    for p in problems:
        print("⚠", p)


if __name__ == "__main__":
    main()
