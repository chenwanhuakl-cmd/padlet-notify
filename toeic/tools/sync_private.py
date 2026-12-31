"""本機測試用：把私有題庫（另一個 repo）複製到 toeic/private/。

CI 上是用唯讀部署金鑰 checkout 到同一個位置，這支只是讓本機跑起來一樣。
toeic/private/ 已經在 .gitignore 裡，不會被推進公開 repo。
"""
import os
import shutil
import sys

sys.stdout.reconfigure(encoding="utf-8")
HERE = os.path.dirname(os.path.abspath(__file__))
SRC = os.environ.get("TOEIC_BANK_PATH") or os.path.abspath(
    os.path.join(HERE, "..", "..", "..", "toeic-bank"))
DST = os.path.join(HERE, "..", "private")

if not os.path.isdir(os.path.join(SRC, "data")):
    sys.exit(f"找不到私有題庫：{SRC}\n"
             f"用 TOEIC_BANK_PATH 指定路徑，或先 git clone toeic-bank。")
os.makedirs(os.path.join(DST, "data"), exist_ok=True)
for f in ("questions.json", "passages.json"):
    s = os.path.join(SRC, "data", f)
    if os.path.exists(s):
        shutil.copy2(s, os.path.join(DST, "data", f))
        print(f"  {f} ← {s}")
print("已同步到 toeic/private/")
