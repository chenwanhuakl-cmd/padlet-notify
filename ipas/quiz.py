"""iPAS AI 應用規劃師（中級）每日一課 Telegram 機器人

每個上班日早上發一課重點，加上幾題考古題（按鈕作答、記錄對錯）。
  * 課程內容：ipas/data/lessons.json（依序一天一課，body 為 null 代表還沒寫）
  * 題庫：ipas/data/exams.json（由 ipas/tools/parse_exams.py 從公告試題產生）
  * 進度與作答紀錄：ipas/state.json

出題規則：
  * 每課自己的題目（lessons.json 的 questions，附解析）先發。
  * 中級題目一定要刷完：中級科目1／科目2 階段，每天另外補「加練題」，
    數量 = 這個科目還沒發、也沒排進後面課程的題目 ÷ 這個階段剩下的課數（無條件進位），
    所以中間停發幾天也會在階段結束前發完。
  * 截圖題：data/fig/<題號>.jpg 是從公告試題切下的整題截圖，有截圖的題目先傳圖、
    再傳作答按鈕。包括看圖題、題組題（附共同題幹，題庫文字沒有題幹）、含多行程式碼
    的題目。沒有截圖的看圖題不出（題庫文字缺圖）。
  * 複習題：第一輪答錯或根本沒按的題目，隔 2 天起排進每天的題目裡重出；複習答對
    之後再隔 5 天、12 天各確認一次，都對就畢業不再出現，中間答錯就打回 2 天後重來。
  * 課程全部發完之後進入複習模式：每天一批題，複習題優先，不夠的用還沒發過的初級題補。

作答有兩種方式：
  * 按 A～D 按鈕。方便，但 Telegram 會把沒及時回應的按鈕事件丟掉——每小時才收一次件，
    按完超過一兩分鐘就收不到了（12/24 按 7 題只進來 2 題；先生那邊更慘，一天 20 題
    常常只收到 0～2 題）。
  * 左滑回覆那則題目、打一個選項字母。文字訊息會在 Telegram 留 24 小時，不會掉。
    回覆哪一則就算哪一題，不用管題號；複習題重發的那一則也分得開。
  兩種都只算第一次作答。

作答：題目下面有 A～D 按鈕，按下去會記錄（只算第一次）；下次程式執行時才會把結果
  與解析寫回那則訊息。想馬上對答案可以點題目下方的遮罩。
  複習題一律發新訊息（按鈕放在幾天前的舊訊息上會失效），同一題每次複習各自計分。

Telegram 用獨立的 bot（IPAS_BOT_TOKEN）：ipluso 會用 getUpdates 讀自己 bot 的訊息，
  共用同一個 bot 會互相把按鈕事件吃掉。

環境變數：
  IPAS_BOT_TOKEN   考照專用 Telegram Bot token
  TG_CHAT_ID       你的 Telegram chat id（跟其他 bot 一樣）

參數：
  （無）      每日執行：先收作答，若今天是上班日、還沒發過、時間在 09～14 點，就發下一課
  --collect   只收作答、更新訊息
  --force     不管日期／時段／是否發過，直接發下一課（手動補發用）
  --probe     只印出 Telegram 佇列裡還有什麼（不收走），用來查「按了沒反應」
  在 Telegram 打「進度」會回報目前統計和還有哪幾天的題沒作答。
  收到作答的那一輪還會自己回報當天進度：沒按完就提醒還剩幾題，按完就報成績。
  只有在「這一輪真的收到新作答」時才發，沒人作答的那十幾輪完全安靜。

  --catchup [日期]
              把還沒作答的題目用新訊息重發一次，隔幾天才補看課程時用。
              不給日期就補發兩天以前的（最近兩天的原訊息還在眼前，按鈕也有效）；
              給日期就只補那一天的，格式 12/15、12-15、1215、2026-12-15 都認。
              在 Telegram 跟 bot 說「補答」或「補答 12/15」也會觸發，下次收件就補發。
  --dry       本機測試：只印出訊息，不呼叫 Telegram、不存檔
"""

import collections
import datetime
import html
import json
import math
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

TW = datetime.timezone(datetime.timedelta(hours=8))
HERE = os.path.dirname(os.path.abspath(__file__))
STATE_FILE = os.path.join(HERE, "state.json")
LESSONS_FILE = os.path.join(HERE, "data", "lessons.json")
EXAMS_FILE = os.path.join(HERE, "data", "exams.json")
HOLIDAYS_FILE = os.path.join(HERE, "data", "holidays.json")
FIG_DIR = os.path.join(HERE, "data", "fig")
SEND_FROM_HOUR, SEND_TO_HOUR = 9, 14  # 排程遲到太久就不發，留到下一個上班日
LOW_STOCK = 3  # 寫好的課只剩這麼多天時提醒補內容
PHASE_SUBJECT = {"中級科目1": 1, "中級科目2": 2}
SRS_WRONG_DAYS, SRS_RIGHT_DAYS = 2, [5, 12]  # 答錯 2 天後再出；答對依序 5、12 天後確認，之後畢業
REVIEW_PER_DAY = 4   # 課程進行中，每天附幾題複習
REVIEW_BACKOFF_MAX = 14  # 複習題連續發出去沒人按，間隔逐次加倍，最多拉到幾天
POST_PER_DAY = 10    # 課程發完後每天的題數（複習題優先，不夠的用初級新題補）
COLLECT_ROUNDS = 10  # 一次執行最多向 Telegram 撈幾批更新（一批最多 100 筆）
CATCHUP_MAX = 20     # 一次最多補發幾題
CATCHUP_SKIP_DAYS = 2  # 最近幾天發的不補發（原訊息還在眼前，按鈕也還有效）
CATCHUP_WORDS = {"補答", "補題", "catchup", "/catchup"}
STATUS_WORDS = {"進度", "狀態", "status", "/status"}
MSGS_KEEP = 800  # 「訊息編號 → 題號」對照表留幾筆（一天約 10 筆，夠回頭補答兩個月前的）
# 全形數字字母轉半形：中文輸入法很容易打出「１Ａ ２Ｃ」
FULLWIDTH = str.maketrans({chr(0xFF10 + i): str(i) for i in range(10)}
                          | {chr(0xFF21 + i): chr(65 + i) for i in range(26)}
                          | {chr(0xFF41 + i): chr(97 + i) for i in range(26)}
                          | {"\u3000": " "})
# 「1A 2C 3D」一次回完整批：左滑回覆一題，畫面就跳到最底，
# 題目一多就要一直往上滑找下一題。
BULK_RE = re.compile(r"(\d{1,3})\s*[.、,，:：\-]?\s*([A-Za-z])")
TG_TRIES = 4  # Telegram 連不上時重試幾次（GitHub runner 偶發 connection reset）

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
    url = f"https://api.telegram.org/bot{os.environ['IPAS_BOT_TOKEN']}/{method}"
    data = json.dumps(params).encode("utf-8")
    # GitHub 的 runner 連 api.telegram.org 偶爾會被 reset（12/24 15:05 那次就是
    # TLS 交握到一半斷掉）。直接讓它炸掉的話整輪收件就停在那裡、Telegram 還會跳
    # 一則「執行失敗」。這種斷線都是暫時的，等一下重打就好。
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
            hint = "（IPAS_BOT_TOKEN 不對：檢查 GitHub Secret 名稱、token 有沒有貼完整、前後有沒有空白）"
        elif "chat not found" in desc or "bot can't initiate" in desc or "blocked" in desc:
            hint = "（請先在 Telegram 打開新 bot 按「開始」或傳一則訊息；TG_CHAT_ID 也要是你本人的 id）"
        raise RuntimeError(f"Telegram {method} 失敗：{desc}{hint}")


def send_photo(path, caption):
    """上傳本機圖片（sendPhoto 要用 multipart/form-data）。"""
    if DRY:
        print(f"\n===== sendPhoto =====\n[圖] {os.path.basename(path)}  {caption}")
        return 0
    boundary = "----ipas" + os.urandom(8).hex()
    fields = {"chat_id": os.environ.get("TG_CHAT_ID", "0"), "caption": caption}
    body = b""
    for k, v in fields.items():
        body += f'--{boundary}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode("utf-8")
    with open(path, "rb") as f:
        body += (f'--{boundary}\r\nContent-Disposition: form-data; name="photo"; '
                 f'filename="{os.path.basename(path)}"\r\nContent-Type: image/jpeg\r\n\r\n').encode("utf-8")
        body += f.read() + f"\r\n--{boundary}--\r\n".encode("utf-8")
    url = f"https://api.telegram.org/bot{os.environ['IPAS_BOT_TOKEN']}/sendPhoto"
    for attempt in range(1, TG_TRIES + 1):
        last = attempt == TG_TRIES
        req = urllib.request.Request(
            url, data=body,
            headers={"Content-Type": f"multipart/form-data; boundary={boundary}"})
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                res = json.loads(r.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            res = json.loads(e.read().decode("utf-8", "replace") or "{}")
        except (urllib.error.URLError, TimeoutError, OSError, json.JSONDecodeError) as e:
            if last:
                raise RuntimeError(f"Telegram sendPhoto 連不上：{type(e).__name__} {e}") from e
            print(f"  sendPhoto 連線失敗（{type(e).__name__}），{2 ** attempt} 秒後重試")
            time.sleep(2 ** attempt)
            continue
        if res.get("ok"):
            return res["result"]["message_id"]
        code = res.get("error_code")
        if code and code >= 500 and not last:
            print(f"  sendPhoto 伺服器回 {code}，{2 ** attempt} 秒後重試")
            time.sleep(2 ** attempt)
            continue
        raise RuntimeError(f"Telegram sendPhoto 失敗：{res.get('description', '')}")


def send(text, keyboard=None):
    params = {"chat_id": os.environ.get("TG_CHAT_ID", "0"), "text": text,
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


def is_workday(day):
    holidays = set(load_json(HOLIDAYS_FILE, {}).get("holidays", []))
    return day.weekday() < 5 and day.isoformat() not in holidays


def fig_path(q):
    """整題截圖的路徑（看圖題、題組題、含多行程式碼的題目）；沒有截圖就回 None。"""
    path = os.path.join(FIG_DIR, f"{q['id']}.jpg")
    return path if os.path.exists(path) else None


def usable(q):
    return not q.get("figure") or fig_path(q) is not None


def source_label(q):
    return f"{q['year']}年第{q['round']}次 {q['level']} 科目{q['subject']} 第{q['no']}題"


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
        q = bank.get(qid)
        if q is None or not usable(q):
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
    """這題距離上次出現要隔幾天才准再出。

    基本是 SRS_WRONG_DAYS（扣一天，否則答錯的題目會被多擋一天，實際變成隔 3 天）。
    連續發出去都沒人按的，間隔逐次加倍：沒讀到那一課的題目不該每兩天洗一次版，
    它會自己退到十四天一次，另外靠統計列的「累積 N 題沒作答」和「補答」處理。
    """
    tries = state.get("review_tries", {}).get(qid, 0)
    return min(SRS_WRONG_DAYS * 2 ** max(tries - 1, 0), REVIEW_BACKOFF_MAX)


def pick_review(state, bank, today, n=REVIEW_PER_DAY):
    """今天要複習的題目。"""
    out = []
    for q in due_wrong(state, bank, today):
        gap = datetime.timedelta(days=review_gap(state, q["id"]) - 1)
        if last_seen(state, q["id"]) < (today - gap).isoformat():
            out.append(q)
            if len(out) >= n:
                break
    return out


def pick_post_new(state, bank, n):
    """課程發完後拿來補的初級題：沒發過的，依考試新到舊。"""
    sent = state.get("sent", {})
    pool = [q for q in bank.values()
            if q["level"] == "初級" and usable(q) and q["id"] not in sent]
    pool.sort(key=lambda q: (-q["year"], -q["round"], q["subject"], q["no"]))
    return pool[:max(n, 0)]


# ----------------------------------------------------------------------
# 收作答
# ----------------------------------------------------------------------
def result_text(q, choice, explain, tag="📝 練習"):
    ok = choice == q["answer"]
    lines = [question_text(q, None, None, tag), "",
             f"{'✅ 答對' if ok else '❌ 答錯'}：你選 {choice}，正解 <b>{q['answer']}</b>"]
    if explain:
        lines.append(f"💡 {html.escape(explain)}")
    elif not fig_path(q):
        lines.append(f"（{q['answer']}）{html.escape(q['options'][q['answer']])}")
    return "\n".join(lines)


def probe(state):
    """只看不收走：按鈕事件到底有沒有進到 Telegram。"""
    me = tg("getMe", {})
    print(f"bot = @{me.get('username')}（id={me.get('id')}）")
    hook = tg("getWebhookInfo", {})
    print(f"webhook 網址 = {hook.get('url') or '（沒設，正常）'}")
    print(f"Telegram 說還有 {hook.get('pending_update_count')} 筆更新沒被取走")
    if hook.get("last_error_message"):
        print(f"webhook 最後錯誤：{hook['last_error_message']}")
    print(f"state 的 tg_offset = {state.get('tg_offset')}")
    # 負數 offset 會保留最後 10 筆、但把更早的視為已確認，診斷用可以接受
    tail = tg("getUpdates", {"offset": -10, "timeout": 0,
                             "allowed_updates": ["callback_query", "message"]})
    print(f"佇列裡列得出 {len(tail)} 筆（最後 10 筆不會被收走）：")
    for u in tail:
        cb = u.get("callback_query")
        if cb:
            who = cb.get("from", {}).get("id")
            chat = (cb.get("message") or {}).get("chat", {}).get("id")
            what = f"按鈕 {cb.get('data')}（按的人 id={who}，聊天室 id={chat}）"
        else:
            what = "訊息 " + str((u.get("message") or {}).get("text"))[:30]
        print(f"  update_id={u['update_id']}  {what}")
    if not tail:
        print("  （空的。pending 若也是 0，就是按鈕事件根本沒送到 Telegram）")
    print(f"設定的 TG_CHAT_ID = {os.environ.get('TG_CHAT_ID')}"
          "　← 顯示 *** 代表跟上面某個 id 相同（GitHub 會遮蔽 Secret）")


def collect(state, bank, explains):
    """讀按鈕事件，記錄第一次作答，並把結果寫回題目訊息。"""
    if DRY:
        return {"catchup": None, "status": False, "new": 0}
    off = state.get("tg_offset", 0)
    off_in = off
    # 不要設 allowed_updates：沒列到的型別 Telegram 會直接丟掉不給，
    # 但 pending_update_count 照算，於是變成「說有 N 筆卻一筆也撈不到」的假警報，
    # 而且那些被丟掉的到底是什麼永遠看不到。全部收下來，認不得的印出型別。
    # getWebhookInfo 完全不碰佇列，拿它當對照組
    pending = tg("getWebhookInfo", {}).get("pending_update_count", 0)
    # catchup：None = 沒要求，字串 = 要補答（內容是指定的日期，可為空字串）
    req = {"catchup": None, "status": False, "new": 0}
    got = 0
    before = answered_count(state)
    # getUpdates 一次不保證把佇列清空（一口氣按十幾題就會分好幾批回來），
    # 所以要撈到撈不出東西為止。只撈一批的話每跑一次只消化一小撮，
    # 使用者按完整批題目後會以為系統漏掉他的作答。
    for _ in range(COLLECT_ROUNDS):
        updates = tg("getUpdates", {"offset": off, "timeout": 0, "limit": 100})
        if not updates and pending and not got and off:
            print(f"Telegram 說有 {pending} 筆待收，但 offset={off} 撈不到 → offset 壞掉，改從頭收")
            off = 0
            continue
        if not updates:
            break
        got += len(updates)
        handle(state, updates, bank, explains, req)
        off = updates[-1]["update_id"] + 1
    # 「收到幾筆更新」跟「新增幾筆作答」是兩回事：重複按同一題也算一筆更新。
    # 12/22 那次就是對同一題按了三次，光看 got 會以為系統吃掉了別題的按鍵。
    req["new"] = answered_count(state) - before
    print(f"收到 {got} 筆更新、新增 {req['new']} 筆作答"
          f"（offset={off_in}，Telegram 說待收 {pending}）")
    # 有東西才記一筆，沒事的那幾十次不要寫——state 沒變動 workflow 就不會 commit，
    # 每小時收一次才不會洗出一堆空 commit。收件到底有沒有跑，看 Actions 的執行紀錄。
    if got or pending:
        state["last_collect"] = {
            "at": datetime.datetime.now(TW).strftime("%Y-%m-%d %H:%M"),
            "pending": pending,
            "got": got,
            "offset_in": off_in,
        }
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


def answer_bulk(state, bank, explains, msg, pairs):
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
        write_result(q, choice, explains, os.environ.get("TG_CHAT_ID", "0"),
                     slot["msg"], slot["review"])
        (right if choice == q["answer"] else wrong).append((n, choice, q))
        print(f"  第 {n} 題 {slot['qid']} 選 {choice}")

    done = len(right) + len(wrong)
    lines = [f"📥 收到 {done} 題" + (f"，答對 <b>{len(right)}</b>／答錯 {len(wrong)}" if done else "")]
    for n, choice, q in wrong:
        lines.append(f"\n❌ <b>第 {n} 題</b>　你選 {choice}，正解 <b>{q['answer']}</b>")
        exp = explains.get(q["id"]) or f"（{q['answer']}）{q['options'][q['answer']]}"
        lines.append("　💡 " + html.escape(exp[:160]) + ("…" if len(exp) > 160 else ""))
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
    return (f"✍️ <b>今天 {n} 題</b>（第 1～{n} 題）\n\n"
            f"<b>可以一次回完</b>：全部看完之後直接傳一則訊息（不用左滑）\n"
            f"<code>1A 2C 3D …</code>\n"
            f"空格、逗號、換行都可以分隔，順序不拘，只回其中幾題也沒關係。\n\n"
            f"<i>一題一題來也行：左滑回覆那則題目打一個字母。</i>")


def remember_msg(state, mid, qid):
    """記住「哪則訊息是哪一題」，讓回覆那則訊息就能作答。只留最近的，不要無限長。"""
    msgs = state.setdefault("msgs", {})
    msgs[str(mid)] = qid
    if len(msgs) > MSGS_KEEP:
        for old in sorted(msgs, key=int)[:len(msgs) - MSGS_KEEP]:
            del msgs[old]


def record_answer(state, q, choice, review, message_id):
    """記一筆作答，回傳「是不是第一次」。按鈕和「回覆題目打字母」共用這一條路。"""
    qid = q["id"]
    answers = state.setdefault("answers", {})
    ok = choice == q["answer"]
    # 記收到的時間，不要用訊息自己的 date（那是題目發出去的時間）。
    # 補答幾天前的舊題時，用訊息時間會把作答記成那一天，複習排程會直接歪掉。
    # 題目何時發出已經記在 state["sent"][qid]["date"] 了。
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


def write_result(q, choice, explains, chat_id, message_id, review):
    """把對錯和解析寫回那則題目訊息。"""
    try:
        tg("editMessageText", {
            "chat_id": chat_id, "message_id": message_id,
            "text": result_text(q, choice, explains.get(q["id"]),
                                "🔁 複習" if review else "📝 練習"),
            "parse_mode": "HTML"})
    except RuntimeError as e:
        print("更新訊息失敗：", e)


def answer_by_reply(state, bank, explains, msg):
    """回覆某則題目訊息、內容是一個選項字母 → 當成那一題的作答。

    按鈕事件會被 Telegram 丟掉（按完超過一兩分鐘才收件就收不到了），
    文字訊息不會：它會在伺服器上留 24 小時。所以左滑回覆打一個字母，
    是目前唯一保證不漏的作答方式。
    """
    target = str(msg["reply_to_message"]["message_id"])
    qid = state.get("msgs", {}).get(target)
    if not qid or qid not in bank:
        return False
    q = bank[qid]
    choice = re.sub(r"[^A-Za-z]", "", msg.get("text") or "").upper()
    if choice not in q["options"]:
        send(f"「{html.escape((msg.get('text') or '')[:20])}」不是這題的選項，"
             f"這題可以回 {'／'.join(sorted(q['options']))}。")
        return True
    # 第一輪的題目，sent 裡記的就是那則訊息；對不上代表是複習／補答發的那一則
    review = str(state.get("sent", {}).get(qid, {}).get("msg")) != target
    first = record_answer(state, q, choice, review, target)
    print(f"  {qid} 回覆 {choice}｜{'複習' if review else '第一輪'}"
          f"｜{'新紀錄' if first else '之前已作答'}")
    if first:
        write_result(q, choice, explains, msg["chat"]["id"], int(target), review)
    return True


def handle(state, updates, bank, explains, req):
    """處理一批更新。聊天室裡打的指令記到 req 裡，由 main 決定怎麼回應。"""
    for u in updates:
        state["tg_offset"] = u["update_id"] + 1
        msg = u.get("message")
        if msg:
            # 在聊天室打「補答」或「補答 12/15」就重發沒作答的題目，不用跑去 GitHub。
            # 用前綴比對：中文輸入法常打出全形空白，也有人直接寫「補答12/15」。
            text = (msg.get("text") or "").strip()
            if str(msg.get("chat", {}).get("id")) != os.environ["TG_CHAT_ID"]:
                continue
            if msg.get("reply_to_message") and answer_by_reply(state, bank, explains, msg):
                continue
            word = next((w for w in CATCHUP_WORDS if text.lower().startswith(w)), None)
            if word:
                req["catchup"] = text[len(word):].strip()
                print(f"  收到「{text}」→ 這次執行會補發"
                      + (f"{req['catchup']} 的題目" if req["catchup"] else "沒作答的題目"))
            elif text.lower() in STATUS_WORDS:
                req["status"] = True
                print(f"  收到「{text}」→ 回報目前進度")
            else:
                pairs = parse_bulk(text)
                if pairs and num_map(state):
                    print(f"  收到整批作答 {pairs}")
                    answer_bulk(state, bank, explains, msg, pairs)
            continue
        cb = u.get("callback_query")
        if not cb:
            print(f"  略過 update {u['update_id']}：型別 "
                  + "、".join(k for k in u if k != "update_id"))
            continue
        # TG_CHAT_ID 是「聊天室」id；私訊時它等於按的人 id，但群組裡不是。兩個都比。
        who = str(cb.get("from", {}).get("id"))
        chat = str((cb.get("message") or {}).get("chat", {}).get("id"))
        if os.environ["TG_CHAT_ID"] not in (who, chat):
            print(f"  略過 update {u['update_id']}：按的人/聊天室都不是設定的 TG_CHAT_ID")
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
            write_result(q, choice, explains, cb["message"]["chat"]["id"],
                         cb["message"]["message_id"], review)


# ----------------------------------------------------------------------
# 出題
# ----------------------------------------------------------------------
def question_text(q, idx, total, tag="📝 練習", no=None):
    if no:            # 有流水號就只印流水號，兩套編號並存只會讓人對錯題
        head = f"{tag} <b>第 {no} 題</b>｜"
    elif idx:
        head = f"{tag} {idx}/{total}｜"
    else:
        head = f"{tag.split()[0]} "
    lines = [f"{head}<i>{source_label(q)}</i>", ""]
    if fig_path(q):
        lines.append("👆 題目和選項在上面的圖")
        return "\n".join(lines)
    lines += [html.escape(q["stem"]), ""]
    lines += [f"({k}) {html.escape(v)}" for k, v in q["options"].items()]
    return "\n".join(lines)


def pick_extras(lesson, lessons, state, bank):
    """中級階段的加練題：讓這個科目的中級題在階段結束前發完。"""
    subject = PHASE_SUBJECT.get(lesson["phase"])
    if subject is None:
        return []
    reserved = {x["id"] for l in lessons if l["no"] >= lesson["no"] for x in l["questions"]}
    sent = state.get("sent", {})
    pool = [q for q in bank.values()
            if q["level"] == "中級" and q["subject"] == subject and usable(q)
            and q["id"] not in sent and q["id"] not in reserved]
    left = sum(1 for l in lessons if l["phase"] == lesson["phase"] and l["no"] >= lesson["no"])
    n = math.ceil(len(pool) / max(left, 1))
    # 依考試新→舊、題號順序，讓同一天的題目來自同一份考卷比較好對照
    pool.sort(key=lambda q: (-q["year"], -q["round"], q["no"]))
    return pool[:n]


# ----------------------------------------------------------------------
# 電腦上看課文用的 markdown
# ----------------------------------------------------------------------
DIGEST = []


def md_text(s):
    """Telegram 的 HTML 轉回純文字。markdown 不吃 <b>／<i>／<tg-spoiler>。"""
    s = re.sub(r"<br\s*/?>", "\n", s or "")
    return html.unescape(re.sub(r"<[^>]+>", "", s))


def digest_lesson(lesson, no, total):
    DIGEST.append(f"## 第 {no}/{total} 課　{lesson['title']}\n\n"
                  f"📖 {lesson.get('ref', '')}\n\n{md_text(lesson['body'])}")


def digest_question(q, no):
    """一題的 markdown。答案包在 <details> 裡，GitHub 會摺疊起來，
    不會一眼看到正解；要對答案時點一下才展開。"""
    opts = "\n".join(f"- ({k}) {v}" for k, v in q["options"].items())
    back = [f"**正解 {q['answer']}**"]
    if q.get("explain"):
        back.append(f"💡 {md_text(q['explain'])}")
    DIGEST.append(f"### 第 {no} 題｜{source_label(q)}\n\n{md_text(q['stem'])}\n\n{opts}\n\n"
                  "<details><summary>看答案與解析</summary>\n\n"
                  + "\n\n".join(back) + "\n\n</details>")


def write_digest(today):
    """把今天的課文和題目另外寫一份 markdown 進 repo。

    公司網路擋 Telegram 但 GitHub 通：在電腦上用瀏覽器看課文（字大、
    長篇不用在手機上捲），作答還是回手機按。today.md 永遠是最新一天，
    daily/ 留著以前的。
    """
    if not DIGEST or DRY:
        return
    body = (f"# iPAS 中級每日一課　{today:%Y-%m-%d}\n\n"
            "> 在電腦上看課文，用手機作答。\n"
            "> 手機上一則訊息打「1A 2C 3B」就能一次回完整批。\n\n"
            + "\n\n".join(DIGEST) + "\n")
    os.makedirs(os.path.join(HERE, "daily"), exist_ok=True)
    for path in (os.path.join(HERE, "today.md"),
                 os.path.join(HERE, "daily", f"{today:%Y-%m-%d}.md")):
        with open(path, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(body)
    print(f"已寫出 today.md（{len(DIGEST)} 段）")


def send_questions(state, qs, today, review=False, lesson=None, tag=None, count_try=True):
    """發一批題目。複習題用 r: 按鈕（每則訊息各自計分），第一輪用 a:（每題只算一次）。"""
    tag = tag or ("🔁 複習" if review else "📝 練習")
    name = tag.split()[1]
    for i, q in enumerate(qs, 1):
        no = next_no(state)
        if fig_path(q):
            send_photo(fig_path(q), f"{name} 第 {no} 題｜{source_label(q)}")
        keyboard = [[{"text": k, "callback_data": f"{'r' if review else 'a'}:{q['id']}:{k}"}
                     for k in q["options"]]]
        # 按鈕方便，但 Telegram 會把沒及時回應的按鈕事件丟掉（每小時才收一次件，
        # 按完一兩分鐘就收不到了）。回覆這則訊息打字母是文字訊息，留 24 小時不會掉。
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
            state.setdefault("sent", {})[q["id"]] = {"date": today.isoformat(), "msg": mid,
                                                     "lesson": lesson}


def stats_line(state, bank, today):
    answers = state.get("answers", {})
    sent = state.get("sent", {})
    last = state.get("last_sent_date")
    lines = []
    if last:
        prev = [qid for qid, s in sent.items() if s["date"] == last]
        done = [qid for qid in prev if qid in answers]
        right = sum(answers[qid]["ok"] for qid in done)
        line = f"上次 {len(prev)} 題：答 {len(done)} 題、對 {right} 題"
        if len(done) < len(prev):
            line += f"（還有 {len(prev) - len(done)} 題沒按）"
        lines.append(line)
    # 漏掉的題目只會愈積愈多，每天提醒一次，順便告訴他怎麼補
    miss = [qid for qid in sent if qid in bank and qid not in answers]
    if miss:
        lines.append(f"📩 累積 {len(miss)} 題沒作答　→ 在這裡打「補答」就重發給你")
    if answers:
        right = sum(a["ok"] for a in answers.values())
        lines.append(f"累計答對 {right}/{len(answers)}（{right * 100 // len(answers)}%）")
    rev = state.get("review_answers", {})
    if rev:
        right = sum(a["ok"] for a in rev.values())
        lines.append(f"複習作答 {len(rev)} 題、答對 {right}（{right * 100 // len(rev)}%）")
    # 往後推 60 天來數，連還沒到期的錯題一起算進「待練」；
    # 從沒作答的已經在上面那行報過了，不要重複計入
    waiting = sum(1 for q in due_wrong(state, bank, today + datetime.timedelta(days=60))
                  if q["id"] in answers)
    if waiting:
        lines.append(f"錯題待練 {waiting} 題")
    mid = [q for q in bank.values() if q["level"] == "中級"]
    mid_sent = sum(1 for q in mid if q["id"] in sent)
    lines.append(f"中級題庫進度 {mid_sent}/{len(mid)}")
    return "\n".join(lines)


def send_after_course(state, bank, today):
    """課程全部發完之後：每天一批題，複習題優先，不夠的用沒發過的初級題補。"""
    review = pick_review(state, bank, today, POST_PER_DAY)
    new = pick_post_new(state, bank, POST_PER_DAY - len(review))
    if not review and not new:
        print("課程發完、複習題也清空了，今天沒東西可發")
        return False
    left = len(pick_post_new(state, bank, 10 ** 6)) - len(new)
    head = ["🔁 <b>iPAS 複習模式</b>",
            f"今天：複習 {len(review)} 題、初級新題 {len(new)} 題",
            f"初級題庫還剩 {left} 題沒發"]
    send("\n".join(head) + "\n━━━━━━━━━━\n" + stats_line(state, bank, today))
    send_questions(state, review, today, review=True)
    send_questions(state, new, today)
    state["last_sent_date"] = today.isoformat()
    return True


def status_text(state, bank, today):
    """在聊天室打「進度」時回的內容：還有沒有漏掉的題，漏在哪幾天。"""
    sent, answers = state.get("sent", {}), state.get("answers", {})
    miss = [qid for qid in sent if qid in bank and qid not in answers]
    lines = ["📊 <b>目前進度</b>", stats_line(state, bank, today)]
    if miss:
        by = collections.Counter(sent[qid]["date"] for qid in miss)
        lines.append("\n還沒作答的：")
        lines += [f"　{d[5:].replace('-', '/')}　{n} 題" for d, n in sorted(by.items())]
        lines.append("\n打「補答」重發兩天以前的，或「補答 12/15」指定某一天。")
    else:
        lines.append("\n✅ 發出去的題目全部都作答過了。")
    return "\n".join(lines)


def answered_count(state):
    """作答總筆數。複習題一併算，不然複習期收到的作答會被當成沒進展。"""
    return len(state.get("answers", {})) + len(state.get("review_answers", {}))


def progress_note(state, bank, today):
    """剛收到新作答的那一輪才叫：今天的題沒按完就提醒，按完就報成績。回 None 代表不用發。

    每小時收一次，按下去到有回應最久要等一小時，中間畫面上只有一個轉圈圈——
    「排隊中」和「根本沒送出去」長得一模一樣。12/22 就因此對同一題按了三次，
    另外三題的按鍵始終沒進到 Telegram 卻看不出來。所以只要這一輪真的收到
    東西，就主動回報一次還剩幾題，哪幾下沒進來馬上就知道。
    """
    sent, answers = state.get("sent", {}), state.get("answers", {})
    todays = [qid for qid in sent if qid in bank and sent[qid]["date"] == today.isoformat()]
    done = [qid for qid in todays if qid in answers]
    if not done:
        return None
    # 補答舊題也會讓 collect 收到新作答，但今天的進度沒變，不要重複報一樣的話
    seen = state.get("progress_note", {})
    if seen.get("date") == today.isoformat() and seen.get("done", 0) >= len(done):
        return None
    state["progress_note"] = {"date": today.isoformat(), "done": len(done)}
    right = sum(answers[qid]["ok"] for qid in done)
    left = len(todays) - len(done)
    if not left:
        return f"✅ 今天 {len(todays)} 題全部答完，答對 {right}/{len(done)}。"
    return (f"📬 今天 {len(todays)} 題，已答 {len(done)}、<b>還有 {left} 題沒按</b>，"
            f"答對 {right}/{len(done)}。\n"
            f"沒進來的那幾題，<b>左滑回覆那則題目、打一個字母</b>就行（按鈕常常會掉，"
            f"回覆不會）。題目要等下一輪收件才變成解析，當下沒反應是正常的。")


def parse_day(text, today):
    """把「12/15」「12-15」「1215」「2026-12-15」轉成日期；認不得回 None。"""
    t = re.sub(r"[年月.\-]", "/", text.strip()).replace("日", "").strip("/")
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


def send_catchup(state, bank, today, want=""):
    """把還沒作答的題目用新訊息重發一遍。

    舊訊息上的按鈕按了收不到時（隔幾天才補看課程最容易遇到），用這個補。
    重發的是新訊息，按鈕一定有效；按下去會照複習題的規則計分並排進 SRS。
    """
    day = parse_day(want, today) if want else None
    if want and day is None:
        send(f"看不懂「{html.escape(want[:20])}」是哪一天。"
             f"打「補答」補兩天以前的，或「補答 12/15」只補那一天的。")
        return
    sent, answers = state.get("sent", {}), state.get("answers", {})
    miss = [qid for qid in sent if qid in bank and qid not in answers and usable(bank[qid])]
    if day:
        # 指定了日期就照辦，連今天的也補（他說讀完了就是讀完了）
        old = [qid for qid in miss if sent[qid]["date"] == day.isoformat()]
        if not old:
            total = sum(1 for qid in sent if sent[qid]["date"] == day.isoformat())
            send(f"{day.month}/{day.day} 那天發的 {total} 題都作答過了，沒有要補的。"
                 if total else f"{day.month}/{day.day} 那天沒發過題目。")
            return
    else:
        # 最近兩天的課可能還沒讀到，重發只會在聊天室多出一份看不懂的題目。
        # 那幾則原訊息就在上面，按鈕一樣有效，等讀到了再按就好。
        fresh = (today - datetime.timedelta(days=CATCHUP_SKIP_DAYS)).isoformat()
        old = [qid for qid in miss if sent[qid]["date"] < fresh]
    if not old:
        send(f"✅ 沒有需要補發的題目。" +
             (f"\n（還有 {len(miss)} 題沒作答，但都是最近兩天發的，直接按原訊息的按鈕就行）"
              if miss else ""))
        return
    old.sort(key=lambda qid: sent[qid]["date"], reverse=True)  # 新的先補，印象比較深
    qs = [bank[qid] for qid in old[:CATCHUP_MAX]]
    left = len(old) - len(qs)
    when = f"{day.month}/{day.day} 那天有" if day else "有"
    head = f"📩 <b>補答</b>：{when} {len(old)} 題沒作答，先重發 {len(qs)} 題（新訊息的按鈕才有效）。"
    if left:
        head += f"\n剩下 {left} 題，再補答一次就會接著發。"
    if not day and len(miss) > len(old):
        head += f"\n最近兩天的 {len(miss) - len(old)} 題沒重發，讀到那課再按原訊息的按鈕就好；" \
                f"想現在就補可以打「補答 {today.month}/{today.day}」。"
    send(head)
    send_questions(state, qs, today, review=True, tag="📩 補答", count_try=False)


def send_lesson(state, lessons, bank, today):
    no = state.get("next_lesson", 1)
    lesson = next((l for l in lessons if l["no"] == no), None)
    if lesson is None:
        return send_after_course(state, bank, today)
    if not lesson.get("body"):
        if state.get("missing_notified") != no:
            send(f"⚠️ 第 {no} 課「{html.escape(lesson['title'])}」的內容還沒寫好，今天先暫停。\n"
                 f"請 Claude 補下一批課程內容。")
            state["missing_notified"] = no
        return False

    qs = [bank[x["id"]] for x in lesson["questions"] if x["id"] in bank]
    qs += pick_extras(lesson, lessons, state, bank)
    review = pick_review(state, bank, today)

    ready = sum(1 for l in lessons if l["no"] > no and l.get("body"))
    phase = [l["no"] for l in lessons if l["phase"] == lesson["phase"]]
    head = [f"📘 <b>iPAS 中級每日一課</b>",
            f"{lesson['phase']} {phase.index(no) + 1}/{len(phase)}｜總進度 {no}/{len(lessons)}",
            f"<b>{html.escape(lesson['title'])}</b>",
            f"📖 {html.escape(lesson['ref'])}"]
    footer = ["\n━━━━━━━━━━", stats_line(state, bank, today)]
    if qs or review:
        bits = [f"{len(qs)} 題"] if qs else []
        bits += [f"複習 {len(review)} 題"] if review else []
        footer.append("今天的練習：" + "＋".join(bits) + " 👇")
    unwritten = any(not l.get("body") for l in lessons if l["no"] > no)
    if ready < LOW_STOCK and unwritten:
        footer.append(f"⚠️ 寫好的課程只剩 {ready} 課，記得請 Claude 補下一批")
    send("\n".join(head) + "\n\n" + lesson["body"] + "\n".join(footer))
    digest_lesson(lesson, no, len(lessons))

    send_questions(state, qs, today, lesson=no)
    send_questions(state, review, today, review=True)

    state["next_lesson"] = no + 1
    state["last_sent_date"] = today.isoformat()
    return True


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    if not DRY:
        for key in ("IPAS_BOT_TOKEN", "TG_CHAT_ID"):
            os.environ[key] = os.environ.get(key, "").strip()
            if not os.environ[key]:
                sys.exit(f"缺少 {key}：請到 GitHub repo → Settings → Secrets and variables → Actions "
                         f"→ Repository secrets 新增 {key}")
    now = datetime.datetime.now(TW)
    today = now.date()
    state = load_json(STATE_FILE, {})
    lessons = load_json(LESSONS_FILE, {})["lessons"]
    bank = {q["id"]: q for q in load_json(EXAMS_FILE, [])}
    explains = {x["id"]: x["explain"] for l in lessons for x in l["questions"] if x.get("explain")}

    try:
        if "--probe" in sys.argv:
            probe(state)
            return
        seed_msgs(state)
        req = collect(state, bank, explains)
        if req["status"]:
            send(status_text(state, bank, today))
        elif req["new"]:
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
            send_catchup(state, bank, today, want)
            if num_map(state):
                send(f"補發的這 {len(num_map(state))} 題一樣可以一次回完："
                     f"<code>1A 2C 3D</code>（編號看每題開頭）。")
            return
        if req["status"]:
            return
        if "--collect" in sys.argv:
            return
        force = "--force" in sys.argv
        if not force:
            if not is_workday(today):
                print("今天不是上班日")
                return
            if state.get("last_sent_date") == today.isoformat():
                print("今天已經發過了")
                return
            if not (SEND_FROM_HOUR <= now.hour < SEND_TO_HOUR):
                print(f"現在 {now:%H:%M}，超過發送時段，留到下一個上班日")
                return
        start_numbering(state)
        if send_lesson(state, lessons, bank, today) and num_map(state):
            send(bulk_hint(state))
    finally:
        save_state(state)
        write_digest(today)


if __name__ == "__main__":
    main()
