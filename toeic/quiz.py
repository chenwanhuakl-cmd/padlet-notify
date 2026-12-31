#!/usr/bin/env python3
"""多益（TOEIC）閱讀陪練 bot。

每隔幾天發一批原創模擬題到 Telegram，按鈕作答，答完把對錯和解析寫回那則訊息；
答錯的題照間隔複習（SRS）再出一次。題型只做閱讀：
  Part 5  單句填空（文法、詞性、慣用搭配）
  Part 6  段落填空（一篇短文挖四個空）
  Part 7  閱讀理解（一篇文章問二～四題）
聽力（Part 2/3/4）之後要加的話，走 sendVoice + TTS，資料結構已經留好 part 欄位。

題目全部是原創：市售題本和官方試題有版權，不能搬。

執行方式（workflow 會帶旗標）：
  python toeic/quiz.py              到了日子就發一輪，順便收作答
  python toeic/quiz.py --collect    只收作答，不發題
  python toeic/quiz.py --force      不管隔幾天，立刻發下一輪
  python toeic/quiz.py --catchup [日期]   重發沒作答的題
  python toeic/quiz.py --probe      只看 Telegram 佇列，不收走
  python toeic/quiz.py --dry        什麼都不送，印在畫面上

在 Telegram 聊天室裡可以打：
  進度   統計、答對率對應的分數帶、最常錯的考點
  錯題   錯題本，照考點分組
  單字   生字本
  補答   重發沒作答的題（「補答 12/26」只補那一天）
  刪單字 xxx   把已經會了的字從生字本移掉

左滑回覆一則題目：
  打一個字母     → 作答
  打英文單字     → 記生字（可以一次多個，空格或逗號隔開）
這是兩件獨立的事，同一題先回 C 再回單字、或顛倒過來，都可以。
Part 6／7 的文章那一則也可以回覆，一律當成記生字（文章沒有選項）。
"""

import collections
import datetime
import html
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request

TW = datetime.timezone(datetime.timedelta(hours=8))
HERE = os.path.dirname(os.path.abspath(__file__))
STATE_FILE = os.path.join(HERE, "state.json")
QUESTIONS_FILE = os.path.join(HERE, "data", "questions.json")
PASSAGES_FILE = os.path.join(HERE, "data", "passages.json")
GLOSSARY_FILE = os.path.join(HERE, "data", "glossary.json")
CONFIG_FILE = os.path.join(HERE, "data", "config.json")
# 書上的原題放在私有 repo（chenwanhuakl-cmd/toeic-bank），發題前由 workflow 用
# 唯讀部署金鑰抓到這裡。市售書有版權，不能進公開的 padlet-notify。
PRIVATE_DIR = os.path.join(HERE, "private", "data")
PRIVATE_QUESTIONS = os.path.join(PRIVATE_DIR, "questions.json")
PRIVATE_PASSAGES = os.path.join(PRIVATE_DIR, "passages.json")

TOKEN_ENV, CHAT_ENV = "TOEIC_BOT_TOKEN", "TG_CHAT_ID"
SEND_FROM_HOUR, SEND_TO_HOUR = 19, 24  # 晚上才發，不要跟早上的 iPAS 每日一課撞在一起
# 逾期時放寬到這個鐘點。GitHub 免費排程不可靠（實測一天只跑到約兩次、時間隨機），
# 只守 19:00～24:00 這 5 小時的話，一輪可能遲好幾天都發不出去。
LATE_FROM_HOUR = 12
SRS_WRONG_DAYS, SRS_RIGHT_DAYS = 3, [7, 16]  # 答錯 3 天後再出；答對依序 7、16 天後確認，之後畢業
REVIEW_BACKOFF_MAX = 21  # 複習題連續發出去沒人按，間隔逐次加倍，最多拉到幾天
COLLECT_ROUNDS = 10  # 一次執行最多向 Telegram 撈幾批更新（一批最多 100 筆）
CATCHUP_MAX = 20     # 一次最多補發幾題
CATCHUP_SKIP_DAYS = 1  # 最近幾天發的不補發（原訊息還在眼前，按鈕也還有效）
CATCHUP_WORDS = ("補答", "補題", "catchup", "/catchup")
STATUS_WORDS = {"進度", "狀態", "status", "/status"}
WRONG_WORDS = {"錯題", "錯的", "wrong", "/wrong"}
VOCAB_WORDS = {"單字", "生字", "vocab", "/vocab"}
DROP_WORDS = ("刪單字", "刪生字", "會了", "/dropvocab")
# 回覆題目時打這些字不算生字——多半是她在講話，不是在標單字
STOPWORDS = {
    "the", "a", "an", "is", "are", "was", "were", "be", "been", "being", "am",
    "to", "of", "in", "on", "at", "for", "and", "or", "but", "it", "its",
    "this", "that", "these", "those", "i", "you", "he", "she", "they", "we",
    "my", "your", "his", "her", "their", "our", "me", "him", "them", "us",
    "do", "does", "did", "don", "doesn", "didn", "not", "no", "yes", "nope",
    "what", "which", "who", "whom", "how", "why", "when", "where", "all",
    "can", "cant", "will", "would", "should", "could", "may", "might", "must",
    "have", "has", "had", "so", "if", "as", "by", "with", "from", "up", "out",
    "about", "into", "than", "then", "there", "here", "too", "very", "just",
    "know", "knows", "mean", "means", "meaning", "word", "words", "sorry",
    "ok", "okay", "thanks", "thank", "yeah", "hmm", "um", "idk", "wtf",
}
MIN_WORD = 2     # 幾個字母以上才算一個單字
VOCAB_MAX = 12   # 一則訊息最多記幾個，貼到整段文章時擋一下
PHRASE_MAX = 4   # 一個詞組最多幾個英文字，再多就當成整句話、退回逐字處理
CJK_RE = re.compile(r"[\u3400-\u9fff\u3040-\u30ff]")  # 她自己寫的中文從哪裡開始
SEP_RE = re.compile(r"[,，、;；\n]+")                     # 她自己分的條目
MSGS_KEEP = 800  # 「訊息編號 → 題號」對照表留幾筆
# 全形數字字母轉半形：中文輸入法很容易打出「１Ａ ２Ｃ」
FULLWIDTH = str.maketrans({chr(0xFF10 + i): str(i) for i in range(10)}
                          | {chr(0xFF21 + i): chr(65 + i) for i in range(26)}
                          | {chr(0xFF41 + i): chr(97 + i) for i in range(26)}
                          | {"\u3000": " "})
# 「1A 2C 3D」一次回完整批：左滑回覆一題，畫面就跳到最底，
# 題目一多就要一直往上滑找下一題。
BULK_RE = re.compile(r"(\d{1,3})\s*[.、,，:：\-]?\s*([A-Za-z])")
TG_TRIES = 4     # Telegram 連不上時重試幾次（GitHub runner 偶發 connection reset）
LOW_STOCK = 3    # 沒發過的新題剩不到幾輪的量時，提醒補題

PART_NAME = {5: "單句填空", 6: "段落填空", 7: "閱讀理解"}

DRY = "--dry" in sys.argv


# ----------------------------------------------------------------------
# Telegram
# ----------------------------------------------------------------------
def tg(method, params):
    if DRY:
        if method in ("sendMessage", "editMessageText"):
            print(f"\n===== {method} =====\n{params.get('text')}")
            if params.get("reply_markup"):
                print("[按鈕]", " ".join(b["text"] for b in params["reply_markup"]["inline_keyboard"][0]))
        return {"message_id": 0}
    url = f"https://api.telegram.org/bot{os.environ[TOKEN_ENV]}/{method}"
    data = json.dumps(params).encode("utf-8")
    # GitHub 的 runner 連 api.telegram.org 偶爾會在 TLS 交握中被 reset。
    # 直接讓它炸掉的話整輪就停在那裡，但其實等一下重打就通了。
    for attempt in range(1, TG_TRIES + 1):
        last = attempt == TG_TRIES
        req = urllib.request.Request(url, data=data,
                                     headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                res = json.loads(r.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            raw = e.read().decode("utf-8", "replace")
            try:
                res = json.loads(raw or "{}")
            except json.JSONDecodeError:
                # Telegram 前端出問題時回的是 HTML，不是 JSON
                res = {"ok": False, "error_code": e.code, "description": raw.strip()[:200]}
        except (urllib.error.URLError, TimeoutError, OSError, json.JSONDecodeError) as e:
            if last:
                raise RuntimeError(f"Telegram {method} 連不上：{type(e).__name__} {e}") from e
            print(f"  {method} 連線失敗（{type(e).__name__}），{2 ** attempt} 秒後重試")
            time.sleep(2 ** attempt)
            continue

        if res.get("ok"):
            return res["result"]

        code, desc = res.get("error_code"), res.get("description", "")
        if code == 429 and not last:
            wait = int(res.get("parameters", {}).get("retry_after", 5)) + 1
            print(f"  {method} 被限流，等 {wait} 秒再試")
            time.sleep(wait)
            continue
        if code and code >= 500 and not last:
            print(f"  {method} 伺服器回 {code}，{2 ** attempt} 秒後重試")
            time.sleep(2 ** attempt)
            continue

        hint = ""
        if code in (401, 404):
            hint = f"（{TOKEN_ENV} 不對：檢查 GitHub Secret 名稱、token 有沒有貼完整、前後有沒有空白）"
        elif "chat not found" in desc or "initiate" in desc or "blocked" in desc:
            hint = f"（請先在 Telegram 對這個 bot 按一次「開始」；{CHAT_ENV} 要是你本人的 id）"
        raise RuntimeError(f"Telegram {method} 失敗：{desc}{hint}")


def send(text, keyboard=None):
    if not DRY:
        time.sleep(0.4)  # 一輪連發十幾則，別撞到 Telegram 的頻率限制
    params = {"chat_id": os.environ.get(CHAT_ENV, "0"), "text": text,
              "parse_mode": "HTML", "disable_web_page_preview": True}
    if keyboard:
        params["reply_markup"] = {"inline_keyboard": keyboard}
    return tg("sendMessage", params)["message_id"]


# ----------------------------------------------------------------------
# 資料
# ----------------------------------------------------------------------
def load_json(path, default):
    if not os.path.exists(path):
        return default
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def save_state(state):
    if DRY:
        return
    with open(STATE_FILE, "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False, indent=1)


def source_label(q):
    """題目上方那一行。不能帶考點：先告訴她「這題考未來完成式」等於先給答案，
    整題就白出了。考點只在作答後的解析裡出現。"""
    return f"Part {q['part']} {PART_NAME.get(q['part'], '')}"


# ----------------------------------------------------------------------
# 排程：每幾天一輪，考前自動改成每天
# ----------------------------------------------------------------------
def exam_date(cfg):
    d = cfg.get("exam_date")
    return datetime.date.fromisoformat(d) if d else None


def load_bank(state, today):
    """題庫＝公開那份（自己寫的）＋私有那份（書上的原題）。

    私有那份由 workflow 抓到 toeic/private/。抓不到就只用公開的，不要整個停掉——
    題照發總比一題都沒有好。但要講出來，不然會默默發錯一批。
    """
    bank = {q["id"]: q for q in load_json(QUESTIONS_FILE, [])}
    passages = {p["id"]: p for p in load_json(PASSAGES_FILE, [])}
    book_q = load_json(PRIVATE_QUESTIONS, [])
    bank.update({q["id"]: q for q in book_q})
    passages.update({p["id"]: p for p in load_json(PRIVATE_PASSAGES, [])})
    print(f"題庫：公開 {len(bank) - len(book_q)} 題＋書上 {len(book_q)} 題")
    if os.environ.get("TOEIC_BANK_REQUIRED") == "1" and not book_q:
        warn_no_bank(state, today)
    return bank, passages


def warn_no_bank(state, today):
    """私有題庫該在卻沒抓到。一天只講一次，不要每小時吵一次。"""
    print("⚠️ 抓不到私有題庫（toeic-bank），這一輪只會用公開那份")
    if state.get("bank_note") == today.isoformat():
        return
    state["bank_note"] = today.isoformat()
    send("⚠️ 書上那份題庫這次沒抓到，今天發的會是我自己寫的那批。"
         "<b>題照練就好</b>，我會去看是不是部署金鑰出問題。")


def round_days(cfg, today):
    """這陣子幾天發一輪。考前 sprint_days 天內自動改成每天。"""
    exam = exam_date(cfg)
    if exam and today >= exam - datetime.timedelta(days=cfg.get("sprint_days", 21)):
        return 1
    return cfg.get("round_days", 2)


def due_today(state, cfg, today):
    last = state.get("last_sent_date")
    if not last:
        return True
    return (today - datetime.date.fromisoformat(last)).days >= round_days(cfg, today)


def send_floor_hour(state, cfg, today):
    """幾點以後可以發。平常守晚上 19:00，但已經逾期就放寬到 12:00。

    這一輪本來該在 last_sent_date + round_days 那天發。GitHub 的免費排程會大量
    丟棄執行（實測一天只真的跑到約兩次、鐘點隨機），每次落在 19～24 點的機率
    只有兩成左右，所以守死晚上時段會讓整輪遲好幾天。逾期就讓它白天也能補發。
    真正的解法是外部排程（cron-job.org）打 repository_dispatch，像 iPAS 那樣。
    """
    last = state.get("last_sent_date")
    if not last:
        return SEND_FROM_HOUR
    late = (today - datetime.date.fromisoformat(last)).days - round_days(cfg, today)
    return LATE_FROM_HOUR if late >= 1 else SEND_FROM_HOUR


def days_left(cfg, today):
    exam = exam_date(cfg)
    return (exam - today).days if exam else None


# ----------------------------------------------------------------------
# 複習排程
# ----------------------------------------------------------------------
def srs_update(state, qid, ok, day):
    """複習作答後排下一次出現的日子。"""
    srs = state.setdefault("srs", {})
    d = datetime.date.fromisoformat(day)
    if not ok:
        srs[qid] = {"box": 0, "due": (d + datetime.timedelta(days=SRS_WRONG_DAYS)).isoformat()}
        return
    box = srs.get(qid, {}).get("box", 0) + 1
    # 間隔表用完 = 連續確認夠多次，due 設 None 代表畢業，以後不再排進複習
    due = None if box > len(SRS_RIGHT_DAYS) else \
        (d + datetime.timedelta(days=SRS_RIGHT_DAYS[box - 1])).isoformat()
    srs[qid] = {"box": box, "due": due}


def last_seen(state, qid):
    """這題最後一次出現在聊天室的日期（第一輪發題或複習都算）。"""
    return max(state.get("reviewed", {}).get(qid, ""),
               state.get("sent", {}).get(qid, {}).get("date", ""))


def due_wrong(state, bank, today):
    """到期該再練的題，最早到期的在前。還沒發過的題目不算。"""
    srs, answers, sent = state.get("srs", {}), state.get("answers", {}), state.get("sent", {})
    out = []
    for qid, s in sent.items():
        if qid not in bank:
            continue
        if qid in srs:
            due = srs[qid]["due"]  # None = 已畢業
        elif qid not in answers or not answers[qid]["ok"]:
            due = s["date"]  # 第一輪答錯或沒按：還沒進 SRS，直接排隊
        else:
            continue  # 第一輪就答對的不排複習
        if due and due <= today.isoformat():
            out.append((due, last_seen(state, qid), qid))
    return [bank[qid] for _, _, qid in sorted(out)]


def review_gap(state, qid):
    """這題距離上次出現要隔幾天才准再出。連續發出去沒人按的，間隔逐次加倍。"""
    tries = state.get("review_tries", {}).get(qid, 0)
    return min(SRS_WRONG_DAYS * 2 ** max(tries - 1, 0), REVIEW_BACKOFF_MAX)


def pick_review(state, bank, today, n):
    out = []
    for q in due_wrong(state, bank, today):
        gap = datetime.timedelta(days=review_gap(state, q["id"]) - 1)
        if last_seen(state, q["id"]) < (today - gap).isoformat():
            out.append(q)
            if len(out) >= n:
                break
    return out


def pick_new(state, bank, n):
    """沒發過的新題。照 seq 出：題庫是刻意排成「幾題 Part 5 ＋一整篇 Part 6／7」交錯的，
    照 id 排序的話會把 Part 5 全部發完才輪到閱讀，每一輪的題型就不平均了。

    Part 6／7 同一篇文章的題目要一起出，不然只看到孤零零一題沒有上下文。
    所以以「篇」為單位湊，湊到超過 n 就停（寧可多一兩題也不要把一篇切兩半）。
    """
    sent = state.get("sent", {})
    pool = [q for q in bank.values() if q["id"] not in sent]
    pool.sort(key=lambda q: (q.get("seq", 0), q["id"]))
    out, used = [], set()
    for q in pool:
        if len(out) >= n:
            break
        pid = q.get("passage")
        if not pid:
            out.append(q)
            continue
        if pid in used:
            continue
        used.add(pid)
        out += [x for x in pool if x.get("passage") == pid]
    return out


def unsent_count(state, bank):
    sent = state.get("sent", {})
    return sum(1 for qid in bank if qid not in sent)


# ----------------------------------------------------------------------
# 題目與結果的文字
# ----------------------------------------------------------------------
# ----------------------------------------------------------------------
# 電腦上看題目用的 markdown
# ----------------------------------------------------------------------
DIGEST = []


def md_text(s):
    """Telegram 的 HTML 轉回純文字。markdown 不吃 <b>／<i>／<tg-spoiler>。"""
    s = re.sub(r"<br\s*/?>", "\n", s or "")
    return html.unescape(re.sub(r"<[^>]+>", "", s))


def digest_passage(p):
    DIGEST.append(f"## 📄 Part {p['part']}　{p.get('title', '')}\n\n"
                  f"```\n{p['text']}\n```")


def digest_question(q, no):
    """一題的 markdown。答案包在 <details> 裡，GitHub 會摺疊起來，
    不會一眼看到正解；要對答案時點一下才展開。"""
    opts = "\n".join(f"- ({k}) {v}" for k, v in q["options"].items())
    back = [f"**正解 {q['answer']}**"]
    if q.get("explain"):
        t = f"【{q['tag']}】" if q.get("tag") else ""
        back.append(f"💡 {t}{q['explain']}")
    if q.get("zh"):
        back.append(f"🔤 {q['zh']}")
    DIGEST.append(f"### 第 {no} 題｜{source_label(q)}\n\n{md_text(q['stem'])}\n\n{opts}\n\n"
                  "<details><summary>看答案與解析</summary>\n\n"
                  + "\n\n".join(back) + "\n\n</details>")


def write_digest(today):
    """把這一輪的內容另外寫一份 markdown 進 repo。

    公司網路擋 Telegram 但 GitHub 通：在電腦上用瀏覽器看題目（字大、
    長文章不用在手機上捲），作答還是回手機按。today.md 永遠是最新一輪，
    daily/ 留著以前的。
    """
    if not DIGEST or DRY:
        return
    body = (f"# 多益閱讀　{today:%Y-%m-%d}\n\n"
            "> 在電腦上看題目，用手機作答。\n"
            "> 手機上一則訊息打「1A 2C 3B」就能一次回完整批。\n\n"
            + "\n\n".join(DIGEST) + "\n")
    os.makedirs(os.path.join(HERE, "daily"), exist_ok=True)
    for path in (os.path.join(HERE, "today.md"),
                 os.path.join(HERE, "daily", f"{today:%Y-%m-%d}.md")):
        with open(path, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(body)
    print(f"已寫出 today.md（{len(DIGEST)} 段）")


def passage_text(p):
    head = f"📄 <b>Part {p['part']}　{html.escape(p.get('title', ''))}</b>"
    return f"{head}\n\n<pre>{html.escape(p['text'])}</pre>"


def question_text(q, idx, total, tag="📝 練習", no=None):
    if no:            # 有流水號就只印流水號，兩套編號並存只會讓人對錯題
        head = f"{tag} <b>第 {no} 題</b>｜"
    elif idx:
        head = f"{tag} {idx}/{total}｜"
    else:
        head = f"{tag.split()[0]} "
    lines = [f"{head}<i>{source_label(q)}</i>", "", html.escape(q["stem"]), ""]
    lines += [f"({k}) {html.escape(v)}" for k, v in q["options"].items()]
    return "\n".join(lines)


def result_text(q, choice, tag="📝 練習"):
    ok = choice == q["answer"]
    lines = [question_text(q, None, None, tag), "",
             f"{'✅ 答對' if ok else '❌ 答錯'}：你選 {choice}，正解 <b>{q['answer']}</b>"]
    if q.get("explain"):
        tag = f"【{html.escape(q['tag'])}】" if q.get("tag") else ""
        lines.append(f"💡 {tag}{html.escape(q['explain'])}")
    if q.get("zh"):
        lines.append(f"🔤 {html.escape(q['zh'])}")
    return "\n".join(lines)


# ----------------------------------------------------------------------
# 收作答
# ----------------------------------------------------------------------
def probe(state):
    """只看不收走：按鈕事件到底有沒有進到 Telegram。"""
    me = tg("getMe", {})
    print(f"bot = @{me.get('username')}（id={me.get('id')}）")
    hook = tg("getWebhookInfo", {})
    print(f"webhook 網址 = {hook.get('url') or '（沒設，正常）'}")
    print(f"Telegram 說還有 {hook.get('pending_update_count')} 筆更新沒被取走")
    print(f"state 的 tg_offset = {state.get('tg_offset')}")
    tail = tg("getUpdates", {"offset": -10, "timeout": 0})
    print(f"佇列裡列得出 {len(tail)} 筆（最後 10 筆不會被收走）：")
    for u in tail:
        cb = u.get("callback_query")
        what = (f"按鈕 {cb.get('data')}" if cb
                else "訊息 " + str((u.get("message") or {}).get("text"))[:30])
        print(f"  update_id={u['update_id']}  {what}")
    print(f"設定的 {CHAT_ENV} = {os.environ.get(CHAT_ENV)}"
          "　← 顯示 *** 代表跟上面某個 id 相同（GitHub 會遮蔽 Secret）")


def answered_count(state):
    """作答總筆數。複習題一併算，不然複習期收到的作答會被當成沒進展。"""
    return len(state.get("answers", {})) + len(state.get("review_answers", {}))


def collect(state, bank, passages, glossary):
    """讀按鈕事件與文字訊息，記錄第一次作答，並把結果寫回題目訊息。"""
    if DRY:
        return {"catchup": None, "status": False, "wrong": False,
                "vocab": False, "drop": None, "new": 0}
    off = state.get("tg_offset", 0)
    off_in = off
    # 不要設 allowed_updates：沒列到的型別 Telegram 會直接丟掉不給，
    # 但 pending_update_count 照算，於是變成「說有 N 筆卻一筆也撈不到」的假警報。
    pending = tg("getWebhookInfo", {}).get("pending_update_count", 0)
    req = {"catchup": None, "status": False, "wrong": False,
           "vocab": False, "drop": None, "new": 0}
    got = 0
    before = answered_count(state)
    # getUpdates 一次不保證把佇列清空（一口氣按十幾題就會分好幾批回來），要撈到空為止
    for _ in range(COLLECT_ROUNDS):
        updates = tg("getUpdates", {"offset": off, "timeout": 0, "limit": 100})
        if not updates and pending and not got and off:
            print(f"Telegram 說有 {pending} 筆待收，但 offset={off} 撈不到 → offset 壞掉，改從頭收")
            off = 0
            continue
        if not updates:
            break
        got += len(updates)
        handle(state, updates, bank, passages, glossary, req)
        off = updates[-1]["update_id"] + 1
    req["new"] = answered_count(state) - before
    print(f"收到 {got} 筆更新、新增 {req['new']} 筆作答"
          f"（offset={off_in}，Telegram 說待收 {pending}）")
    if got or pending:
        state["last_collect"] = {
            "at": datetime.datetime.now(TW).strftime("%Y-%m-%d %H:%M"),
            "pending": pending, "got": got, "offset_in": off_in}
    miss = sum(1 for qid in state.get("sent", {}) if qid not in state.get("answers", {}))
    print(f"目前已發 {len(state.get('sent', {}))} 題、已答 {len(state.get('answers', {}))} 題"
          f"、還沒作答 {miss} 題")
    return req


def seed_msgs(state):
    """把既有的 sent 補進對照表，讓「回覆作答」對以前發過的題目也有效。"""
    msgs = state.setdefault("msgs", {})
    for qid, s in state.get("sent", {}).items():
        if s.get("msg") and str(s["msg"]) not in msgs:
            msgs[str(s["msg"])] = qid
    trim_msgs(msgs)
    trim_msgs(state.setdefault("pmsgs", {}))


def trim_msgs(msgs):
    if len(msgs) > MSGS_KEEP:
        for old in sorted(msgs, key=int)[:len(msgs) - MSGS_KEEP]:
            del msgs[old]


_NEW_BATCH = []   # start_numbering 按下的旗標，第一題真的發出去才生效


def start_numbering(state):
    """宣告「接下來是新的一批」。真正清空要等到第一題發出去。

    先清的話，沒題目可發的那一天（課表寫完了、複習題也清空）會把上一批的
    編號一起清掉，他就不能再用「1A 2C」回上一批剩下的題了。
    """
    _NEW_BATCH.append(True)


def num_map(state):
    return state.get("nums", {}).get("q", {})


def next_no(state):
    return 1 if _NEW_BATCH else len(num_map(state)) + 1


def keep_num(state, n, qid, mid, review):
    if _NEW_BATCH:
        _NEW_BATCH.clear()
        # 包一層 at：發題和收作答的 job 可能同時在跑，合併 state 時要分得出
        # 哪一批比較新，不然「第 5 題」會指到上一批那一題。
        state["nums"] = {"at": datetime.datetime.now(TW).isoformat(timespec="seconds"),
                         "q": {}}
    state.setdefault("nums", {"at": "", "q": {}}).setdefault("q", {})[str(n)] = {
        "qid": qid, "msg": mid, "review": review}


def parse_bulk(text):
    """把「1A 2C 3D」拆成 [(題號, 選項)]。空格／逗號／句點／換行／全形都可以分隔。"""
    return [(int(n), v.upper()) for n, v in BULK_RE.findall(text.translate(FULLWIDTH))]


def answer_bulk(state, bank, msg, pairs):
    """一則訊息回完整批。答錯的直接在回覆裡列出正解，才不用再往上滑。"""
    nums = num_map(state)
    right, wrong, again, bad, miss = [], [], [], [], []
    seen = set()
    for n, choice in pairs:
        if n in seen:      # 同一題寫兩次，以第一次為準
            continue
        seen.add(n)
        slot = nums.get(str(n))
        if not slot or slot["qid"] not in bank:
            miss.append(n)
            continue
        q = bank[slot["qid"]]
        if choice not in q["options"]:
            bad.append((n, choice))
            continue
        if not record_answer(state, q, choice, slot["review"], slot["msg"]):
            again.append(n)
            continue
        write_result(q, choice, msg["chat"]["id"], slot["msg"], slot["review"])
        (right if choice == q["answer"] else wrong).append((n, choice, q))
        print(f"  第 {n} 題 {slot['qid']} 選 {choice}")

    done = len(right) + len(wrong)
    lines = [f"📥 收到 {done} 題" + (f"，答對 <b>{len(right)}</b>／答錯 {len(wrong)}" if done else "")]
    for n, choice, q in wrong:
        lines.append(f"\n❌ <b>第 {n} 題</b>　你選 {choice}，正解 <b>{q['answer']}</b>")
        tag = f"【{html.escape(q['tag'])}】" if q.get("tag") else ""
        exp = q.get("explain") or f"（{q['answer']}）{q['options'][q['answer']]}"
        lines.append("　💡 " + tag + html.escape(exp[:160]) + ("…" if len(exp) > 160 else ""))
    if wrong:
        lines.append("\n完整解析已經填回上面那幾則題目。")
    if again:
        lines.append(f"\n（第 {'、'.join(map(str, again))} 題之前就作答過了，這次不覆蓋）")
    if bad:
        lines.append("\n（看不懂："
                     + "、".join(f"第 {n} 題寫「{html.escape(v[:4])}」" for n, v in bad) + "）")
    if miss:
        lines.append(f"\n（沒有第 {'、'.join(map(str, miss))} 題。編號是最近一批發給你的那些）")
    left = [n for n in nums if nums[n]["qid"] not in state.get("answers", {})]
    if left:
        lines.append(f"\n這一批還有 {len(left)} 題沒答：第 "
                     + "、".join(sorted(left, key=int)) + " 題")
    send("\n".join(lines))


def bulk_hint(state):
    n = len(num_map(state))
    return (f"✍️ <b>這一輪 {n} 題</b>（第 1～{n} 題）\n\n"
            f"<b>可以一次回完</b>：全部看完之後直接傳一則訊息（不用左滑）\n"
            f"<code>1A 2C 3D …</code>\n"
            f"空格、逗號、換行都可以分隔，順序不拘，只回其中幾題也沒關係。\n\n"
            f"<i>一題一題來也行：左滑回覆那則題目打一個字母。"
            f"回覆題目或文章打英文單字則是記生字，兩者不衝突。</i>")


def remember_msg(state, mid, qid):
    """記住「哪則訊息是哪一題」，讓回覆那則訊息就能作答。"""
    msgs = state.setdefault("msgs", {})
    msgs[str(mid)] = qid
    trim_msgs(msgs)


def remember_passage(state, mid, pid):
    """記住「哪則訊息是哪一篇文章」。Part 6／7 的生字多半在文章裡，
    她會很自然地回覆文章那一則，不是回覆題目。"""
    pmsgs = state.setdefault("pmsgs", {})
    pmsgs[str(mid)] = pid
    trim_msgs(pmsgs)


def record_answer(state, q, choice, review, message_id):
    """記一筆作答，回傳「是不是第一次」。按鈕和「回覆題目打字母」共用這一條路。"""
    qid = q["id"]
    answers = state.setdefault("answers", {})
    ok = choice == q["answer"]
    # 記收到的時間，不要用訊息自己的 date（那是題目發出去的時間）。
    # 補答幾天前的舊題時，用訊息時間會把作答記成那一天，複習排程會直接歪掉。
    now = datetime.datetime.now(TW).isoformat(timespec="seconds")
    if review:
        # 複習題：同一題會重複出現，所以用「題號@訊息編號」各自計一次
        key = f"{qid}@{message_id}"
        reviews = state.setdefault("review_answers", {})
        first = key not in reviews
        if first:
            reviews[key] = {"choice": choice, "ok": ok, "at": now}
            if qid not in answers:  # 第一輪沒按、這次才補按的
                answers[qid] = {"choice": choice, "ok": ok, "at": now}
            elif ok and not answers[qid]["ok"]:
                answers[qid]["fixed"] = now  # 以前錯、複習答對
            srs_update(state, qid, ok, now[:10])
            state.get("review_tries", {}).pop(qid, None)  # 有人答了，間隔歸零
    else:
        first = qid not in answers
        if first:
            answers[qid] = {"choice": choice, "ok": ok, "at": now}
            state.get("review_tries", {}).pop(qid, None)
    return first


def write_result(q, choice, chat_id, message_id, review):
    """把對錯和解析寫回那則題目訊息。"""
    try:
        tg("editMessageText", {
            "chat_id": chat_id, "message_id": message_id,
            "text": result_text(q, choice, "🔁 複習" if review else "📝 練習"),
            "parse_mode": "HTML"})
    except RuntimeError as e:
        print("更新訊息失敗：", e)


def split_gloss(item):
    """一個條目拆成（英文的部分, 她自己寫的中文）。

    中文要整串掛在頭或尾才算她寫的意思（resurfacing work 重鋪工程）。
    夾在英文中間的是連接詞——「relocation 跟 transition」的「跟」不是解釋，
    那是兩個字，後面 norm_term 會把它當成空白切開。
    """
    s = item.strip()
    m = re.search(r"[A-Za-z](?![\s\S]*[A-Za-z])", s)  # 最後一個英文字母
    if not m:
        return "", s
    head = re.match(r"^[^A-Za-z]*", s).group(0)       # 最前面那段非英文
    tail = s[m.end():]
    zh = " ".join(x.strip() for x in (head, tail) if CJK_RE.search(x))
    return s[len(head):m.end()].strip(), zh.strip()


def norm_term(s):
    """英文部分正規化：只留字母、連字號、撇號，空白收成一個，轉小寫。"""
    s = re.sub(r"[^A-Za-z'\- ]+", " ", s)
    s = re.sub(r"(?<![A-Za-z])['\-]+|['\-]+(?![A-Za-z])", " ", s)
    return re.sub(r"\s+", " ", s).strip().lower()


def extract_terms(text):
    """從一則訊息挑出她標的生字，回 [(字或詞組, 她自己寫的中文)]。

    她實際會這樣打：
        distribution
        maintenance, conveyor belt, resume
        resurfacing work 重鋪工程

    規則：
    - 有逗號／頓號／換行 → 那是她自己分的條目，一條就算一個詞，不可以再拆。
      舊的寫法是「非字母就切」，conveyor belt 會變成 conveyor ＋ belt，
      然後回「還沒寫說明的：belt」——她根本沒說 belt 不會。
    - 沒有分隔符號但寫了中文 → 中文是她給的意思，前面那串英文整個算一個詞組。
    - 沒有分隔符號也沒有中文、而且不只一個字 → 分不出是一個詞組還是好幾個字，
      照舊逐字處理（她本來就可以用空格一次標好幾個）。
    """
    text = text or ""
    delimited = bool(SEP_RE.search(text))
    out, seen = [], set()
    for item in SEP_RE.split(text):
        eng, zh = split_gloss(item)
        term = norm_term(eng)
        if not term:
            continue
        words = term.split()
        # 超過 PHRASE_MAX 個字多半是她打了一整句話，不要整句當成一個生字
        whole = len(words) <= PHRASE_MAX and (len(words) == 1 or delimited or zh)
        picks = [term] if whole else words
        for w in picks:
            if len(w) < MIN_WORD or w in seen:
                continue
            if " " not in w and w in STOPWORDS:
                continue
            seen.add(w)
            out.append((w, zh if w == term else ""))
            if len(out) >= VOCAB_MAX:
                return out
    return out


def extract_words(text):
    """只要字、不要中文註解的場合（刪單字）。"""
    return [w for w, _ in extract_terms(text)]


def question_context(q, passages):
    """這個字出現在哪句話裡。生字單獨記沒有用，要連句子一起留著。"""
    if q.get("passage") and q["passage"] in passages:
        m = re.search(r"\((\d+)\)", q["stem"])
        if m:  # Part 6：去文章裡找挖空的那一行
            text = passages[q["passage"]]["text"]
            mark = f"---({m.group(1)})---"
            for para in text.split("\n\n"):
                if mark in para:
                    return re.sub(r"\s+", " ", para).strip()
        return re.sub(r"\s+", " ", q["stem"]).strip()
    return re.sub(r"\s+", " ", q["stem"]).strip()


def passage_context(passage, word):
    """這個字出現在文章的哪一段。找不到就回整篇的第一段，至少有個上下文。"""
    paras = [x for x in passage["text"].split("\n\n") if x.strip()]
    pat = re.compile(r"\b" + re.escape(word) + r"\w*", re.I)
    for para in paras:
        if pat.search(para):
            return re.sub(r"\s+", " ", para).strip()
    return re.sub(r"\s+", " ", paras[0]).strip() if paras else ""


def record_vocab(state, terms, src, context_for):
    """把生字記進生字本，回傳 [(字, 是不是第一次標, 她自己寫的中文)]。

    terms 是 extract_terms 的結果 [(字或詞組, 中文)]。
    src 是來源的 id（題號或文章編號），context_for(word) 給這個字的上下文句子。
    """
    vocab = state.setdefault("vocab", {})
    today = datetime.datetime.now(TW).date().isoformat()
    out = []
    for w, zh in terms:
        v = vocab.get(w)
        if v is None:
            v = vocab[w] = {"first": today, "count": 1, "from": [src],
                            "context": context_for(w), "done": []}
            first = True
        else:
            v["count"] = v.get("count", 1) + 1
            v["last"] = today
            if src not in v.setdefault("from", []):
                v["from"].append(src)
            if not v.get("context"):
                v["context"] = context_for(w)
            first = False
        if zh and not v.get("mine"):
            v["mine"] = zh  # 字庫還沒收這個詞的時候，先用她自己寫的意思
        out.append((w, first, v.get("mine", "")))
    return out


def gloss_lookup(w, glossary):
    """查字庫。查不到就把字尾還原再試一次——她標的常常是變化形
    （arrives、notified、responsibilities），字庫裡收的是原形。
    回 (字庫裡的那個字, 詞條)，都查不到回 (None, None)。"""
    if w in glossary:
        return w, glossary[w]
    c = []
    if w.endswith("ies"):
        c.append(w[:-3] + "y")
    if w.endswith("ied"):
        c.append(w[:-3] + "y")
    if w.endswith("es"):
        c += [w[:-2], w[:-1]]
    if w.endswith("s"):
        c.append(w[:-1])
    if w.endswith("ed"):
        c += [w[:-2], w[:-1]]
    if w.endswith("ing"):
        c += [w[:-3], w[:-3] + "e"]
    if w.endswith("ally"):
        c.append(w[:-4])
    if w.endswith("ly"):
        c.append(w[:-2])
    for x in list(c):  # 雙寫子音：shipped → ship、running → run
        if len(x) > 3 and x[-1] == x[-2] and x[-1] not in "aeiou":
            c.append(x[:-1])
    for x in c:
        if len(x) >= MIN_WORD and x in glossary:
            return x, glossary[x]
    return None, None


def gloss_line(w, glossary, mine=""):
    base, g = gloss_lookup(w, glossary)
    if not g:
        # 字庫還沒收，但她自己寫了意思——那就用她的，不要回「還沒寫說明」
        return (f"<b>{html.escape(w)}</b>　{html.escape(mine)}　<i>（你寫的）</i>"
                if mine else None)
    shown = f"{w} → {base}" if base != w else w
    bits = [f"<b>{html.escape(shown)}</b>"]
    if g.get("pos"):
        bits.append(f"<i>{html.escape(g['pos'])}</i>")
    bits.append(html.escape(g.get("zh", "")))
    line = "　".join(b for b in bits if b)
    if g.get("note"):
        line += f"\n　　{html.escape(g['note'])}"
    return line


def vocab_reply(recorded, glossary):
    """標完生字當下回的訊息。查得到的直接給意思，查不到的老實說。"""
    lines = [f"📒 記下 {len(recorded)} 個生字。"]
    unknown = []
    for w, _, mine in recorded:
        line = gloss_line(w, glossary, mine)
        lines.append("\n" + line) if line else unknown.append(w)
    again = [w for w, first, _ in recorded if not first]
    if unknown:
        lines.append("\n還沒寫說明的：<b>" + "、".join(html.escape(w) for w in unknown) +
                     "</b>\n我下次補題時會一起處理。")
    if again:
        lines.append(f"\n（<b>{'、'.join(html.escape(w) for w in again)}</b> 你之前標過了，"
                     f"會優先拿來出題）")
    lines.append("\n打「單字」看整本，「刪單字 xxx」移掉記錯的。")
    return "\n".join(lines)


def drop_vocab(state, text):
    """「刪單字 patience cooperation」把記錯或已經會了的拿掉。"""
    vocab = state.get("vocab", {})
    # 整串剛好就是生字本裡的一個詞組（conveyor belt）就刪那一條，不要拆成兩個字
    whole = norm_term(text)
    words = [whole] if whole in vocab else extract_words(text)
    if not words:
        send("要刪哪個字？例如打「刪單字 patience」。")
        return
    gone = [w for w in words if vocab.pop(w, None) is not None]
    miss = [w for w in words if w not in gone]
    bits = []
    if gone:
        bits.append("已移除：<b>" + "、".join(html.escape(w) for w in gone) + "</b>")
    if miss:
        bits.append("生字本裡沒有：" + "、".join(html.escape(w) for w in miss))
    send("\n".join(bits))


def vocab_done(bank):
    """哪些生字已經被寫成新題目了。直接看題庫的 from_vocab，不另外記在 state——
    state 由 bot 寫、題庫由 Claude 寫，分兩邊記一定會不同步。"""
    out = collections.defaultdict(list)
    for q in bank.values():
        for w in q.get("from_vocab", []):
            out[w].append(q["id"])
    return out


def vocab_text(state, bank, glossary):
    """打「單字」時回的生字本。"""
    vocab = state.get("vocab", {})
    if not vocab:
        return ("📒 生字本是空的。\n\n看到不認得的字，<b>左滑回覆那則題目、"
                "把字打上去</b>就會記起來。一次多個用逗號隔開；"
                "詞組像 <code>conveyor belt</code> 也可以，"
                "後面還能接你自己寫的中文。")
    # 標過很多次的、還沒出過題的排前面
    done = vocab_done(bank)
    items = sorted(vocab.items(),
                   key=lambda kv: (len(done.get(kv[0], [])), -kv[1].get("count", 1), kv[0]))
    waiting = [w for w, _ in items if not done.get(w)]
    lines = [f"📒 <b>生字本</b>　共 {len(vocab)} 個",
             f"已經出過題的 {len(vocab) - len(waiting)} 個、等著出題的 {len(waiting)} 個"]
    for w, v in items:
        mine = done.get(w, [])
        mark = f"　<i>已出過 {len(mine)} 題</i>" if mine else ""
        star = "⭐" if v.get("count", 1) > 1 else "・"
        lines.append(f"\n{star} " + (gloss_line(w, glossary, v.get("mine", ""))
                                      or f"<b>{html.escape(w)}</b>"
                                      + "　<i>（說明待補）</i>") + mark)
        ctx = v.get("context", "")
        if ctx:
            lines.append(f"　　<i>{html.escape(ctx[:90])}{'…' if len(ctx) > 90 else ''}</i>")
    lines.append("\n⭐ = 標過不只一次。這些字我會寫成新的 Part 5 題目，"
                 "讓它們在句子裡回來，不是背單字卡。")
    lines.append("已經會了就打「刪單字 xxx」。")
    return "\n".join(lines)


def answer_by_reply(state, bank, passages, glossary, msg):
    """回覆題目或文章那則訊息時做什麼。

    回「一個字母」＝作答；回「英文單字」＝記生字。兩者是分開的兩則訊息，
    同一題先回 C 再回單字（或顛倒）都可以，標幾次都行。

    按鈕事件會被 Telegram 丟掉（按完超過一兩分鐘才收件就收不到了），
    文字訊息不會：它會在伺服器上留 24 小時。所以左滑回覆打一個字母，
    是目前唯一保證不漏的作答方式。
    """
    target = str(msg["reply_to_message"]["message_id"])
    raw = (msg.get("text") or "").strip()
    terms = extract_terms(raw)
    qid = state.get("msgs", {}).get(target)
    pid = state.get("pmsgs", {}).get(target)

    # 回覆的是 Part 6／7 的文章：文章沒有選項，一律當成標生字
    if qid is None and pid is not None:
        if pid not in passages:
            return False
        if not terms:
            send("這是文章那一則，沒有選項可以選。\n"
                 "要標生字就把英文字打上來（一次多個用逗號隔開；"
                 "詞組像 conveyor belt 也可以，後面還能接你自己寫的中文）；"
                 "要作答請回覆下面的題目。")
            return True
        recorded = record_vocab(state, terms, pid,
                                lambda w: passage_context(passages[pid], w))
        print(f"  {pid} 文章標生字 {[t[0] for t in recorded]}")
        send(vocab_reply(recorded, glossary))
        return True

    if not qid or qid not in bank:
        return False
    q = bank[qid]
    if terms:
        ctx = question_context(q, passages)
        recorded = record_vocab(state, terms, qid, lambda w: ctx)
        print(f"  {qid} 標生字 {[t[0] for t in recorded]}")
        send(vocab_reply(recorded, glossary))
        return True
    choice = re.sub(r"[^A-Za-z]", "", raw).upper()
    if choice not in q["options"]:
        send(f"「{html.escape(raw[:20])}」不是這題的選項，"
             f"這題可以回 {'／'.join(sorted(q['options']))}；"
             f"想記生字的話把英文單字打上來就好。")
        return True
    # 第一輪的題目，sent 裡記的就是那則訊息；對不上代表是複習／補答發的那一則
    review = str(state.get("sent", {}).get(qid, {}).get("msg")) != target
    first = record_answer(state, q, choice, review, target)
    print(f"  {qid} 回覆 {choice}｜{'複習' if review else '第一輪'}"
          f"｜{'新紀錄' if first else '之前已作答'}")
    if first:
        write_result(q, choice, msg["chat"]["id"], int(target), review)
    return True


def handle(state, updates, bank, passages, glossary, req):
    """處理一批更新。聊天室裡打的指令記到 req 裡，由 main 決定怎麼回應。"""
    for u in updates:
        state["tg_offset"] = u["update_id"] + 1
        msg = u.get("message")
        if msg:
            text = (msg.get("text") or "").strip()
            if str(msg.get("chat", {}).get("id")) != os.environ[CHAT_ENV]:
                continue
            if msg.get("reply_to_message") and \
                    answer_by_reply(state, bank, passages, glossary, msg):
                continue
            # 用前綴比對：中文輸入法常打出全形空白，也有人直接寫「補答12/15」
            word = next((w for w in CATCHUP_WORDS if text.lower().startswith(w)), None)
            if word:
                req["catchup"] = text[len(word):].strip()
                print(f"  收到「{text}」→ 這次執行會補發"
                      + (f"{req['catchup']} 的題目" if req["catchup"] else "沒作答的題目"))
            elif text.lower() in STATUS_WORDS:
                req["status"] = True
                print(f"  收到「{text}」→ 回報目前進度")
            elif text.lower() in WRONG_WORDS:
                req["wrong"] = True
                print(f"  收到「{text}」→ 列出錯題本")
            elif text.lower() in VOCAB_WORDS:
                req["vocab"] = True
                print(f"  收到「{text}」→ 列出生字本")
            else:
                drop = next((w for w in DROP_WORDS if text.lower().startswith(w)), None)
                if drop:
                    req["drop"] = text[len(drop):].strip()
                    print(f"  收到「{text}」→ 刪生字")
                else:
                    pairs = parse_bulk(text)
                    if pairs and num_map(state):
                        print(f"  收到整批作答 {pairs}")
                        answer_bulk(state, bank, msg, pairs)
            continue
        cb = u.get("callback_query")
        if not cb:
            print(f"  略過 update {u['update_id']}：型別 "
                  + "、".join(k for k in u if k != "update_id"))
            continue
        # CHAT_ENV 是「聊天室」id；私訊時它等於按的人 id，但群組裡不是。兩個都比。
        who = str(cb.get("from", {}).get("id"))
        chat = str((cb.get("message") or {}).get("chat", {}).get("id"))
        if os.environ[CHAT_ENV] not in (who, chat):
            print(f"  略過 update {u['update_id']}：按的人/聊天室都不是設定的 {CHAT_ENV}")
            continue
        kind, qid, choice = (cb.get("data", "").split(":") + ["", "", ""])[:3]
        if kind not in ("a", "r") or qid not in bank:
            print(f"  略過 update {u['update_id']}：認不得的按鈕內容 {cb.get('data')!r}")
            continue
        q = bank[qid]
        review = kind == "r"
        first = record_answer(state, q, choice, review, cb["message"]["message_id"])
        print(f"  {qid} 選 {choice}｜{'複習' if review else '第一輪'}"
              f"｜{'新紀錄' if first else '之前已作答'}")
        try:  # 按鈕事件太舊就不能回覆了，沒關係
            tg("answerCallbackQuery", {"callback_query_id": cb["id"],
                                       "text": "已記錄" if first else "這題已經作答過了"})
        except RuntimeError:
            pass
        if first:
            write_result(q, choice, cb["message"]["chat"]["id"],
                         cb["message"]["message_id"], review)


# ----------------------------------------------------------------------
# 出題
# ----------------------------------------------------------------------
def send_questions(state, qs, passages, today, review=False, tag=None, count_try=True):
    """發一批題目。複習題用 r: 按鈕（每則訊息各自計分），第一輪用 a:（每題只算一次）。

    Part 6／7 的題目要先把文章發出去，同一篇只發一次。
    """
    if not qs:
        return
    tag = tag or ("🔁 複習" if review else "📝 練習")
    name = tag.split()[1]
    qs = sorted(qs, key=lambda q: (q.get("passage") or "", q["id"]))  # 同一篇的排在一起
    shown = set()
    for i, q in enumerate(qs, 1):
        pid = q.get("passage")
        if pid and pid not in shown:
            shown.add(pid)
            if pid in passages:
                remember_passage(state, send(passage_text(passages[pid])), pid)
                digest_passage(passages[pid])
            else:
                print(f"  ⚠️ {q['id']} 找不到文章 {pid}")
        keyboard = [[{"text": k, "callback_data": f"{'r' if review else 'a'}:{q['id']}:{k}"}
                     for k in q["options"]]]
        # 按鈕方便，但 Telegram 會把沒及時回應的按鈕事件丟掉（每小時才收一次件）。
        # 回覆這則訊息打字母是文字訊息，留 24 小時不會掉。
        no = next_no(state)
        text = question_text(q, i, len(qs), tag, no) + \
            f"\n\n答案：<tg-spoiler>{q['answer']}</tg-spoiler>（先作答再看）" \
            f"\n<i>要單獨回這題：左滑回覆打 {'／'.join(sorted(q['options']))}；" \
            f"也可以最後一則訊息打「{no}{sorted(q['options'])[0]}」一次回完</i>"
        mid = send(text, keyboard)
        remember_msg(state, mid, q["id"])
        keep_num(state, no, q["id"], mid, review)
        digest_question(q, no)
        if review:
            state.setdefault("reviewed", {})[q["id"]] = today.isoformat()
            if count_try:  # 排程發出去的才計次，補答是他自己要的不算
                tries = state.setdefault("review_tries", {})
                tries[q["id"]] = tries.get(q["id"], 0) + 1
        else:
            state.setdefault("sent", {})[q["id"]] = {"date": today.isoformat(), "msg": mid}
        if name == "練習":
            print(f"  發出 {q['id']}（{source_label(q)}）")


def stats_line(state, bank, today, cfg):
    answers = state.get("answers", {})
    sent = state.get("sent", {})
    last = state.get("last_sent_date")
    lines = []
    if last:
        prev = [qid for qid, s in sent.items() if s["date"] == last]
        done = [qid for qid in prev if qid in answers]
        right = sum(answers[qid]["ok"] for qid in done)
        line = f"上一輪 {len(prev)} 題：答 {len(done)} 題、對 {right} 題"
        if len(done) < len(prev):
            line += f"（還有 {len(prev) - len(done)} 題沒按）"
        lines.append(line)
    miss = [qid for qid in sent if qid in bank and qid not in answers]
    if miss:
        lines.append(f"📩 累積 {len(miss)} 題沒作答　→ 在這裡打「補答」就重發給你")
    if answers:
        right = sum(a["ok"] for a in answers.values())
        lines.append(f"累計答對 {right}/{len(answers)}（{right * 100 // len(answers)}%）")
        # 多益閱讀換算：答對率對應的大概分數帶，給個手感就好，不是正式換算表
        lines.append(f"　（閱讀答對率 {right * 100 // len(answers)}% ≒ {score_hint(right, len(answers))}）")
    rev = state.get("review_answers", {})
    if rev:
        right = sum(a["ok"] for a in rev.values())
        lines.append(f"複習作答 {len(rev)} 題、答對 {right}（{right * 100 // len(rev)}%）")
    waiting = sum(1 for q in due_wrong(state, bank, today + datetime.timedelta(days=60))
                  if q["id"] in answers)
    if waiting:
        lines.append(f"錯題待練 {waiting} 題")
    lines.append(f"題庫進度 {len(sent)}/{len(bank)}")
    left = days_left(cfg, today)
    if left is not None:
        lines.append(f"距離考試還有 {left} 天" if left >= 0 else "（考試日期已過，記得更新 config）")
    return "\n".join(lines)


def score_hint(right, total):
    """答對率 → 多益閱讀分數帶的粗略對應。只給手感，不是官方換算。"""
    if total < 10:
        return "題數還太少，看不出來"
    pct = right * 100 // total
    for cut, band in ((95, "閱讀 480 以上"), (90, "閱讀 440～480"), (85, "閱讀 400～440"),
                      (75, "閱讀 350～400"), (65, "閱讀 300～350"), (0, "閱讀 300 以下")):
        if pct >= cut:
            return band
    return ""


def by_part(bank, qids):
    c = collections.Counter(bank[qid]["part"] for qid in qids if qid in bank)
    return "、".join(f"Part {p} {n} 題" for p, n in sorted(c.items()))


def weak_tags(state, bank, n=5):
    """錯最多的考點，用來決定下一批題目要補什麼。"""
    wrong = collections.Counter()
    seen = collections.Counter()
    for qid, a in state.get("answers", {}).items():
        q = bank.get(qid)
        if not q or not q.get("tag"):
            continue
        seen[q["tag"]] += 1
        if not a["ok"]:
            wrong[q["tag"]] += 1
    out = [(w, seen[t], t) for t, w in wrong.items() if seen[t] >= 2]
    out.sort(reverse=True)
    return [f"{t} 錯 {w}/{s}" for w, s, t in out[:n]]


def status_text(state, bank, today, cfg):
    """在聊天室打「進度」時回的內容。"""
    sent, answers = state.get("sent", {}), state.get("answers", {})
    miss = [qid for qid in sent if qid in bank and qid not in answers]
    lines = ["📊 <b>多益進度</b>", stats_line(state, bank, today, cfg)]
    weak = weak_tags(state, bank)
    if weak:
        lines.append("\n最常錯的考點：\n　" + "\n　".join(weak) + "\n（打「錯題」看完整錯題本）")
    if miss:
        by = collections.Counter(sent[qid]["date"] for qid in miss)
        lines.append("\n還沒作答的：")
        lines += [f"　{d[5:].replace('-', '/')}　{n} 題" for d, n in sorted(by.items())]
        lines.append("\n打「補答」重發昨天以前的，或「補答 12/26」指定某一天。")
    else:
        lines.append("\n✅ 發出去的題目全部都作答過了。")
    vocab = state.get("vocab", {})
    if vocab:
        marked = vocab_done(bank)
        waiting = sum(1 for w in vocab if not marked.get(w))
        lines.append(f"\n📒 生字本 {len(vocab)} 個字（{waiting} 個還沒出過題）　→ 打「單字」看")
    nxt = state.get("last_sent_date")
    if nxt:
        d = datetime.date.fromisoformat(nxt) + datetime.timedelta(days=round_days(cfg, today))
        lines.append(f"下一輪：{d.month}/{d.day}" + ("（考前衝刺，改成每天）" if round_days(cfg, today) == 1 else ""))
    return "\n".join(lines)


def wrong_text(state, bank):
    """在聊天室打「錯題」時回的內容：到目前為止答錯過的題，照考點分組。

    錯過的題本來就會照間隔自動回鍋（SRS），這份清單是給她「想一次看完弱點在哪」用的，
    不會改變複習排程。複習時已經改對的會標起來，但仍然留著——同一個考點錯過一次，
    下次換個包裝還是容易再錯。
    """
    answers = state.get("answers", {})
    wrong = [(qid, a) for qid, a in answers.items() if not a["ok"] and qid in bank]
    if not wrong:
        return "✅ 目前還沒有答錯的題目。" if answers else "還沒有作答紀錄。"
    by_tag = collections.defaultdict(list)
    for qid, a in wrong:
        by_tag[bank[qid].get("tag") or "其他"].append((qid, a))
    lines = [f"📕 <b>錯題本</b>　共 {len(wrong)} 題"]
    for tag, items in sorted(by_tag.items(), key=lambda kv: (-len(kv[1]), kv[0])):
        lines.append(f"\n<b>{html.escape(tag)}</b>（{len(items)} 題）")
        for qid, a in sorted(items):
            q = bank[qid]
            stem = re.sub(r"\s+", " ", q["stem"]).strip()
            if len(stem) > 58:
                stem = stem[:58] + "…"
            fixed = "　<i>複習已改對</i>" if a.get("fixed") else ""
            lines.append(f"　· {html.escape(stem)}\n　　你選 {a['choice']}，"
                         f"正解 <b>{q['answer']}</b>{fixed}")
    lines.append("\n這些題會自己照間隔回鍋，不用特地重做。想現在就再練一次就打「補答」。")
    return "\n".join(lines)


def progress_note(state, bank, today):
    """剛收到新作答的那一輪才叫：這輪的題沒按完就提醒，按完就報成績。回 None 代表不用發。"""
    sent, answers = state.get("sent", {}), state.get("answers", {})
    last = state.get("last_sent_date")
    if not last:
        return None
    todays = [qid for qid in sent if qid in bank and sent[qid]["date"] == last]
    done = [qid for qid in todays if qid in answers]
    if not done:
        return None
    # 補答舊題也會讓 collect 收到新作答，但這輪的進度沒變，不要重複報一樣的話
    seen = state.get("progress_note", {})
    if seen.get("date") == last and seen.get("done", 0) >= len(done):
        return None
    state["progress_note"] = {"date": last, "done": len(done)}
    right = sum(answers[qid]["ok"] for qid in done)
    left = len(todays) - len(done)
    if not left:
        return (f"✅ 這一輪 {len(todays)} 題全部答完，答對 {right}/{len(done)}。\n"
                f"錯的會照間隔複習再出一次，不用自己記。")
    return (f"📬 這一輪 {len(todays)} 題，已答 {len(done)}、<b>還有 {left} 題沒按</b>，"
            f"答對 {right}/{len(done)}。\n"
            f"沒進來的那幾題，<b>左滑回覆那則題目、打一個字母</b>就行（按鈕常常會掉，"
            f"回覆不會）。題目要等下一輪收件才變成解析，當下沒反應是正常的。")


def parse_day(text, today):
    """把「12/15」「12-15」「1215」「2026-12-15」轉成日期；認不得回 None。"""
    t = re.sub(r"[\s\u3000]", "", text)
    t = re.sub(r"[年月.\-]", "/", t.strip()).replace("日", "").strip("/")
    m = re.fullmatch(r"(?:(\d{4})/)?(\d{1,2})/(\d{1,2})", t)
    if m:
        year, mon, day = m.group(1), int(m.group(2)), int(m.group(3))
    elif re.fullmatch(r"\d{4}", t):
        year, mon, day = None, int(t[:2]), int(t[2:])
    else:
        return None
    try:
        if year:
            return datetime.date(int(year), mon, day)
        d = datetime.date(today.year, mon, day)
        return d if d <= today else datetime.date(today.year - 1, mon, day)  # 一月補去年十二月
    except ValueError:
        return None


def send_catchup(state, bank, passages, today, want=""):
    """把還沒作答的題目用新訊息重發一遍。重發的按鈕一定有效。"""
    day = parse_day(want, today) if want else None
    if want and day is None:
        send(f"看不懂「{html.escape(want[:20])}」是哪一天。"
             f"打「補答」補昨天以前的，或「補答 12/26」只補那一天的。")
        return
    sent, answers = state.get("sent", {}), state.get("answers", {})
    miss = [qid for qid in sent if qid in bank and qid not in answers]
    if day:
        old = [qid for qid in miss if sent[qid]["date"] == day.isoformat()]
        if not old:
            total = sum(1 for qid in sent if sent[qid]["date"] == day.isoformat())
            send(f"{day.month}/{day.day} 那天發的 {total} 題都作答過了，沒有要補的。"
                 if total else f"{day.month}/{day.day} 那天沒發過題目。")
            return
    else:
        fresh = (today - datetime.timedelta(days=CATCHUP_SKIP_DAYS)).isoformat()
        old = [qid for qid in miss if sent[qid]["date"] < fresh]
    if not old:
        send("✅ 沒有需要補發的題目。" +
             (f"\n（還有 {len(miss)} 題沒作答，但都是今天發的，直接按原訊息的按鈕就行）"
              if miss else ""))
        return
    old.sort(key=lambda qid: sent[qid]["date"], reverse=True)  # 新的先補，印象比較深
    qs = [bank[qid] for qid in old[:CATCHUP_MAX]]
    left = len(old) - len(qs)
    when = f"{day.month}/{day.day} 那天有" if day else "有"
    head = f"📩 <b>補答</b>：{when} {len(old)} 題沒作答，先重發 {len(qs)} 題（新訊息的按鈕才有效）。"
    if left:
        head += f"\n剩下 {left} 題，再補答一次就會接著發。"
    send(head)
    send_questions(state, qs, passages, today, review=True, tag="📩 補答", count_try=False)


def send_round(state, bank, passages, today, cfg):
    """發一輪題目。"""
    n_new = cfg.get("new_per_round", 8)
    n_rev = cfg.get("review_per_round", 4)
    review = pick_review(state, bank, today, n_rev)
    new = pick_new(state, bank, n_new)
    if not new and not review:
        if state.get("empty_notified") != today.isoformat():
            send("📭 新題發完了，複習題也清空了。\n請 Claude 補下一批題目。")
            state["empty_notified"] = today.isoformat()
        print("沒題目可發")
        return False

    state["round_no"] = state.get("round_no", 0) + 1
    left = unsent_count(state, bank) - len(new)
    head = [f"🎧 <b>多益閱讀　第 {state['round_no']} 輪</b>"]
    bits = [f"新題 {len(new)} 題"] if new else []
    bits += [f"複習 {len(review)} 題"] if review else []
    head.append("今天：" + "＋".join(bits))
    if new:
        head.append(by_part(bank, [q["id"] for q in new]))
    send("\n".join(head) + "\n━━━━━━━━━━\n" + stats_line(state, bank, today, cfg))

    send_questions(state, new, passages, today)
    send_questions(state, review, passages, today, review=True)

    marked = vocab_done(bank)
    waiting = [w for w in state.get("vocab", {}) if not marked.get(w)]
    if len(waiting) >= 5:
        send(f"📒 生字本累積了 {len(waiting)} 個還沒出過題的字"
             f"（{'、'.join(html.escape(w) for w in waiting[:6])}"
             f"{'…' if len(waiting) > 6 else ''}）。\n"
             f"下次補題我會把它們寫成 Part 5 的句子，在句子裡複習比背單字卡有用。")

    # 題庫見底前先喊，不要等到發不出來那天才說
    rounds_left = left // max(n_new, 1)
    if rounds_left < LOW_STOCK:
        send(f"⚠️ 沒發過的新題只剩 {left} 題（約 {rounds_left} 輪），記得請 Claude 補題。")

    state["last_sent_date"] = today.isoformat()
    return True


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    if not DRY:
        for key in (TOKEN_ENV, CHAT_ENV):
            os.environ[key] = os.environ.get(key, "").strip()
            if not os.environ[key]:
                sys.exit(f"缺少 {key}：請到 GitHub repo → Settings → Secrets and variables "
                         f"→ Actions → Repository secrets 新增 {key}")
    now = datetime.datetime.now(TW)
    today = now.date()
    state = load_json(STATE_FILE, {})
    cfg = load_json(CONFIG_FILE, {})
    bank, passages = load_bank(state, today)
    glossary = load_json(GLOSSARY_FILE, {})

    try:
        if "--probe" in sys.argv:
            probe(state)
            return
        seed_msgs(state)
        req = collect(state, bank, passages, glossary)
        if req["status"]:
            send(status_text(state, bank, today, cfg))
        if req["wrong"]:
            send(wrong_text(state, bank))
        if req["vocab"]:
            send(vocab_text(state, bank, glossary))
        if req["drop"] is not None:
            drop_vocab(state, req["drop"])
        asked = req["status"] or req["wrong"] or req["vocab"] or req["drop"] is not None
        if not asked and req["new"]:
            # 剛按完東西的那一輪才回報；打過「進度」就不要再重複一次
            note = progress_note(state, bank, today)
            if note:
                send(note)
        want = req["catchup"]
        if "--catchup" in sys.argv:  # 命令列的 --catchup [日期] 優先
            i = sys.argv.index("--catchup") + 1
            want = sys.argv[i] if i < len(sys.argv) and not sys.argv[i].startswith("-") else ""
        if want is not None:
            start_numbering(state)
            send_catchup(state, bank, passages, today, want)
            if num_map(state):
                send(f"補發的這 {len(num_map(state))} 題一樣可以一次回完："
                     f"<code>1A 2C 3D</code>（編號看每題開頭）。")
            return
        if asked or "--collect" in sys.argv:
            return
        if "--force" not in sys.argv:
            if not due_today(state, cfg, today):
                nxt = datetime.date.fromisoformat(state["last_sent_date"]) + \
                    datetime.timedelta(days=round_days(cfg, today))
                print(f"還沒到下一輪（{nxt}），今天不發")
                return
            floor = send_floor_hour(state, cfg, today)
            if not (floor <= now.hour < SEND_TO_HOUR):
                print(f"現在 {now:%H:%M}，還沒到發題時段（{floor}:00 以後）")
                return
        start_numbering(state)
        if send_round(state, bank, passages, today, cfg) and num_map(state):
            send(bulk_hint(state))
    finally:
        save_state(state)
        write_digest(today)


if __name__ == "__main__":
    main()
