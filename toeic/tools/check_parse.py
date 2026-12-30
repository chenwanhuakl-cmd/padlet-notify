"""檢查「左滑標生字」那則訊息的解析。

這段規則很容易在改別的東西時被弄壞，而且壞掉不會報錯——只會默默把
conveyor belt 拆成 conveyor ＋ belt，然後回「還沒寫說明的：belt」。
所以放進 CI，發題前先跑。
"""
import os
import sys

sys.stdout.reconfigure(encoding="utf-8")  # Windows 本機跑的時候 cp950 吐不出中文和 emoji

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
os.environ.setdefault("DRY", "1")
import quiz  # noqa: E402

CASES = [
    # 一個字
    ("distribution",                       [("distribution", "")]),
    ("flummox",                            [("flummox", "")]),
    # 逗號分條目：詞組不可以再拆
    ("maintenance, conveyor belt, resume",
     [("maintenance", ""), ("conveyor belt", ""), ("resume", "")]),
    ("conveyor belt、overflow lot",
     [("conveyor belt", ""), ("overflow lot", "")]),
    # 自己寫的中文掛在尾巴或開頭 → 整串英文算一個詞組，中文收起來當意思
    ("resurfacing work 重鋪工程",            [("resurfacing work", "重鋪工程")]),
    ("overflow lot 備用停車場",               [("overflow lot", "備用停車場")]),
    ("備用停車場 overflow lot",               [("overflow lot", "備用停車場")]),
    # 中文夾在中間是連接詞，不是解釋
    ("relocation 跟 transition",           [("relocation", ""), ("transition", "")]),
    # 沒有分隔也沒有中文 → 照舊逐字（她本來就這樣一次標好幾個）
    ("patience cooperation invoice",
     [("patience", ""), ("cooperation", ""), ("invoice", "")]),
    # 作答的字母不可以被當成生字
    ("C", []), ("a", []), ("1A 2C 3D", []), ("B 這題不太確定", []),
    # 純中文沒有英文字 → 什麼都不記
    ("這段看不懂", []),
]

bad = 0
for text, want in CASES:
    got = quiz.extract_terms(text)
    if got != want:
        bad += 1
        print(f"❌ {text!r}\n   得到 {got}\n   預期 {want}")

# 整句話不要整句變成一個生字
long = quiz.extract_terms("I really do not understand this whole sentence at all")
if len(long) < 2 or any(" " in w for w, _ in long):
    bad += 1
    print(f"❌ 整句話應該退回逐字處理，得到 {long}")

print(f"生字解析檢查：{len(CASES) + 1} 項，{'全部通過 ✅' if not bad else f'{bad} 項失敗'}")
sys.exit(1 if bad else 0)
