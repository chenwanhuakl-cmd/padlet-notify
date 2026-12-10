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
  * 4/10 之後的複習模式（答錯重練 + 剩下的初級題）之後再加。

作答：題目下面有 A～D 按鈕，按下去會記錄（只算第一次）；下次程式執行時才會把結果
  與解析寫回那則訊息。想馬上對答案可以點題目下方的遮罩。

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
  --dry       本機測試：只印出訊息，不呼叫 Telegram、不存檔
"""

import datetime
import html
import json
import math
import os
import sys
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
    req = urllib.request.Request(url, data=data, headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            res = json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        res = json.loads(e.read().decode("utf-8") or "{}")
    if not res.get("ok"):
        desc = res.get("description", "")
        hint = ""
        if res.get("error_code") in (401, 404):
            hint = "（IPAS_BOT_TOKEN 不對：檢查 GitHub Secret 名稱、token 有沒有貼完整、前後有沒有空白）"
        elif "chat not found" in desc or "bot can't initiate" in desc or "blocked" in desc:
            hint = "（請先在 Telegram 打開新 bot 按「開始」或傳一則訊息；TG_CHAT_ID 也要是你本人的 id）"
        raise RuntimeError(f"Telegram {method} 失敗：{desc}{hint}")
    return res["result"]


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
    req = urllib.request.Request(url, data=body, headers={"Content-Type": f"multipart/form-data; boundary={boundary}"})
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            res = json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        res = json.loads(e.read().decode("utf-8") or "{}")
    if not res.get("ok"):
        raise RuntimeError(f"Telegram sendPhoto 失敗：{res.get('description', '')}")
    return res["result"]["message_id"]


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
# 收作答
# ----------------------------------------------------------------------
def result_text(q, choice, explain):
    ok = choice == q["answer"]
    lines = [question_text(q, None, None), "",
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
        return
    off = state.get("tg_offset", 0)
    kinds = ["callback_query", "message"]  # 一併收走訊息，佇列才不會卡著沒確認的東西
    # getWebhookInfo 完全不碰佇列，拿它當對照組
    pending = tg("getWebhookInfo", {}).get("pending_update_count", 0)
    updates = tg("getUpdates", {"offset": off, "timeout": 0, "allowed_updates": kinds})
    if pending and not updates:
        print(f"Telegram 說有 {pending} 筆待收，但 offset={off} 撈不到 → offset 壞掉，改從頭收")
        off = 0
        updates = tg("getUpdates", {"offset": 0, "timeout": 0, "allowed_updates": kinds})
    print(f"收到 {len(updates)} 筆更新（offset={off}，Telegram 說待收 {pending}）")
    # 心跳：就算這次什麼都沒收到也要讓 state 有變動，否則 workflow 沒東西可 commit，
    # 從 git log 就分不出「收件沒跑」和「跑了但佇列是空的」。確認穩定後可以拿掉。
    state["last_collect"] = {
        "at": datetime.datetime.now(TW).strftime("%Y-%m-%d %H:%M"),
        "pending": pending,
        "got": len(updates),
        "offset_in": off,
    }
    for u in updates:
        state["tg_offset"] = u["update_id"] + 1
        cb = u.get("callback_query")
        if not cb:
            continue
        # TG_CHAT_ID 是「聊天室」id；私訊時它等於按的人 id，但群組裡不是。兩個都比。
        who = str(cb.get("from", {}).get("id"))
        chat = str((cb.get("message") or {}).get("chat", {}).get("id"))
        if os.environ["TG_CHAT_ID"] not in (who, chat):
            print(f"  略過 update {u['update_id']}：按的人/聊天室都不是設定的 TG_CHAT_ID")
            continue
        kind, qid, choice = (cb.get("data", "").split(":") + ["", "", ""])[:3]
        if kind != "a" or qid not in bank:
            print(f"  略過 update {u['update_id']}：認不得的按鈕內容 {cb.get('data')!r}")
            continue
        q = bank[qid]
        answers = state.setdefault("answers", {})
        first = qid not in answers
        if first:
            # 記收到的時間，不要用 cb["message"]["date"]（那是題目發出去的時間）。
            # 補按幾天前的舊題時，用訊息時間會把作答記成那一天，複習排程會直接歪掉。
            # 題目何時發出已經記在 state["sent"][qid]["date"] 了。
            answers[qid] = {"choice": choice, "ok": choice == q["answer"],
                            "at": datetime.datetime.now(TW).isoformat(timespec="seconds")}
        print(f"  {qid} 選 {choice}｜{'新紀錄' if first else '之前已作答'}")
        try:  # 按鈕事件太舊就不能回覆了，沒關係
            tg("answerCallbackQuery", {"callback_query_id": cb["id"],
                                       "text": "已記錄" if first else "這題已經作答過了"})
        except RuntimeError:
            pass
        if first:
            msg = cb["message"]
            try:
                tg("editMessageText", {"chat_id": msg["chat"]["id"], "message_id": msg["message_id"],
                                       "text": result_text(q, choice, explains.get(qid)), "parse_mode": "HTML"})
            except RuntimeError as e:
                print("更新訊息失敗：", e)


# ----------------------------------------------------------------------
# 出題
# ----------------------------------------------------------------------
def question_text(q, idx, total):
    head = f"📝 練習 {idx}/{total}｜" if idx else "📝 "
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


def stats_line(state, bank):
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
    if answers:
        right = sum(a["ok"] for a in answers.values())
        lines.append(f"累計答對 {right}/{len(answers)}（{right * 100 // len(answers)}%）")
    mid = [q for q in bank.values() if q["level"] == "中級"]
    mid_sent = sum(1 for q in mid if q["id"] in sent)
    lines.append(f"中級題庫進度 {mid_sent}/{len(mid)}")
    return "\n".join(lines)


def send_lesson(state, lessons, bank, today):
    no = state.get("next_lesson", 1)
    lesson = next((l for l in lessons if l["no"] == no), None)
    if lesson is None:
        print("課程都發完了（複習模式還沒做）")
        return False
    if not lesson.get("body"):
        if state.get("missing_notified") != no:
            send(f"⚠️ 第 {no} 課「{html.escape(lesson['title'])}」的內容還沒寫好，今天先暫停。\n"
                 f"請 Claude 補下一批課程內容。")
            state["missing_notified"] = no
        return False

    qs = [bank[x["id"]] for x in lesson["questions"] if x["id"] in bank]
    qs += pick_extras(lesson, lessons, state, bank)

    ready = sum(1 for l in lessons if l["no"] > no and l.get("body"))
    phase = [l["no"] for l in lessons if l["phase"] == lesson["phase"]]
    head = [f"📘 <b>iPAS 中級每日一課</b>",
            f"{lesson['phase']} {phase.index(no) + 1}/{len(phase)}｜總進度 {no}/{len(lessons)}",
            f"<b>{html.escape(lesson['title'])}</b>",
            f"📖 {html.escape(lesson['ref'])}"]
    footer = ["\n━━━━━━━━━━", stats_line(state, bank)]
    if qs:
        footer.append(f"今天的練習：{len(qs)} 題 👇")
    unwritten = any(not l.get("body") for l in lessons if l["no"] > no)
    if ready < LOW_STOCK and unwritten:
        footer.append(f"⚠️ 寫好的課程只剩 {ready} 課，記得請 Claude 補下一批")
    send("\n".join(head) + "\n\n" + lesson["body"] + "\n".join(footer))

    sent = state.setdefault("sent", {})
    for i, q in enumerate(qs, 1):
        if fig_path(q):
            send_photo(fig_path(q), f"練習 {i}/{len(qs)}｜{source_label(q)}")
        keyboard = [[{"text": k, "callback_data": f"a:{q['id']}:{k}"} for k in q["options"]]]
        text = question_text(q, i, len(qs)) + f"\n\n答案：<tg-spoiler>{q['answer']}</tg-spoiler>（先按按鈕作答再看）"
        mid = send(text, keyboard)
        sent[q["id"]] = {"date": today.isoformat(), "msg": mid, "lesson": no}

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
        collect(state, bank, explains)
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
        send_lesson(state, lessons, bank, today)
    finally:
        save_state(state)


if __name__ == "__main__":
    main()
