"""Padlet 電子聯絡簿監控：有新貼文或內容被修改時，傳 Telegram 通知。

排程規則（台灣時間）：
  - 上課日（依台灣政府行事曆，含補班日）12:50 後才檢查
  - 當天的聯絡簿（標題是今天日期，例如 10/19）有內容且已傳送後，當天就不再檢查

怎麼讀聯絡簿（2026/12 換過）：
  Padlet 在 12/23 前後把 /exports/ 整組拿掉了——RSS、csv、pdf 全部回 404，
  連網頁 HTML 裡 rel="alternate" 自己宣告的那條 RSS 網址也 404。不是我們的
  網址過期，是那個功能沒了，所以換網址、換帳號登入都沒有用。
  改走網頁自己在用的那支 API：先抓 padlet 公開網頁，讀出它預載貼文用的
  <link id="wishes-preload" href="/api/10/wishes?...">，再去打那個網址。
  這樣 Padlet 哪天把 /api/10/ 改版，我們也會自動跟上，不用改程式。
  代價：那是沒有公開文件的內部 API，可能說變就變。真的壞掉時 read_feed()
  會發 Telegram 通知，不會像這次一樣悶聲紅一整天。

環境變數：
  FEED_URL         Padlet 公開網頁網址，例如 https://padlet.com/<帳號>/<padlet 代號>
                   （以前是 RSS 網址含 token，現在不用 token 了）
  TG_BOT_TOKEN     Telegram Bot token
  TG_CHAT_ID       你的 Telegram chat id
參數：
  --test           直接把最新一篇傳出去（測試用）
  --manual         手動執行：忽略時間、假日與「今日已完成」的限制
"""
import datetime
import hashlib
import html
import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request

STATE_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "state.json")
TW = datetime.timezone(datetime.timedelta(hours=8))
START_TIME = datetime.time(12, 50)
CALENDAR_URL = "https://cdn.jsdelivr.net/gh/ruyut/TaiwanCalendar/data/{year}.json"
# 貼文 id 的算法跟著資料來源走。換來源時改這個字串，舊 state 會重新建檔、
# 不會把整本聯絡簿當成新貼文發一遍。
SOURCE = "padlet-api"
# 雜湊算法的版本。改算法時 +1：舊的雜湊整張對不上，這一輪要默默換掉，
# 不能當成「老師改了貼文」發一輪通知。
DIGEST_VERSION = 2
WISHES_RE = re.compile(r'id="wishes-preload"[^>]*href="([^"]+)"')
MAX_PAGES = 20


def fetch(url, data=None):
    req = urllib.request.Request(url, data=data, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return r.read()


def is_school_day(today):
    """依台灣政府行事曆判斷是否上班（上課）日；抓不到行事曆時，以週一到週五為準。"""
    try:
        days = json.loads(fetch(CALENDAR_URL.format(year=today.year)))
        for d in days:
            if d["date"] == today.strftime("%Y%m%d"):
                if d["isHoliday"] and d.get("description"):
                    print("今天放假：", d["description"])
                return not d["isHoliday"]
    except Exception as e:
        print("無法取得行事曆，改用週一到週五判斷：", e)
    return today.weekday() < 5


def html_to_text(s):
    s = re.sub(r"<br\s*/?>", "\n", s or "")
    s = re.sub(r"</p>|</li>|</div>", "\n", s)
    s = re.sub(r"<[^>]+>", "", s)
    s = html.unescape(s).replace("\xa0", " ")
    lines = [ln.rstrip() for ln in s.splitlines()]
    return "\n".join(ln for ln in lines if ln.strip()).strip()


def wishes_url(padlet_url):
    """從 padlet 公開網頁挖出它自己拿貼文用的 API 網址。"""
    page = fetch(padlet_url).decode("utf-8", "replace")
    m = WISHES_RE.search(page)
    if not m:
        raise RuntimeError(
            "這個網頁裡找不到貼文的載入位址。FEED_URL 要放 padlet 的網頁網址，"
            "例如 https://padlet.com/帳號/padlet-代號")
    return urllib.parse.urljoin(padlet_url, html.unescape(m.group(1)))


def load_items(padlet_url):
    api = wishes_url(padlet_url)
    items = []
    for _ in range(MAX_PAGES):
        d = json.loads(fetch(api))
        for w in d.get("data", []):
            a = w.get("attributes", {})
            # 排程中、草稿、被隱藏的不要當成貼文
            if not a.get("published") or a.get("is_content_hidden"):
                continue
            items.append({
                "id": a.get("hashid") or str(w.get("id") or ""),
                "title": (a.get("subject") or a.get("headline") or "").strip(),
                "text": html_to_text(a.get("body")),
                "image": a.get("attachment") or "",
                "link": a.get("permalink") or padlet_url,
                "at": a.get("created_at") or "",
            })
        nxt = (d.get("meta") or {}).get("next")
        if not nxt:
            break
        # next 可能是整條網址，也可能只是 page_start 要帶的值
        api = (urllib.parse.urljoin(api, nxt) if str(nxt).startswith(("http", "/"))
               else re.sub(r"page_start=[^&]*", "page_start=" + urllib.parse.quote(str(nxt)), api))
    # API 給的順序是看板上的排版順序，不是時間。排成舊→新，
    # 這樣 --test 拿 items[-1] 還是最新那篇，通知也會照時間先後送。
    items.sort(key=lambda it: it["at"])
    return items


def stable_image(url):
    """附件網址的 ?expiry_token=... 是會過期換新的簽章，不是內容的一部分。

    12/28 就是這樣一次發了九則舊通知：全班 88 則貼文裡剛好 9 則有附圖，
    padlet 同時換掉那 9 個 token，整排雜湊就全變了，看起來像老師改了九篇。
    只留路徑，換圖（檔名不同）還是抓得到，換 token 不會誤判。
    """
    p = urllib.parse.urlsplit(url or "")
    return f"{p.scheme}://{p.netloc}{p.path}" if p.netloc else (url or "")


def digest(item):
    return hashlib.sha256(
        (item["title"] + "\n" + item["text"] + "\n" + stable_image(item["image"])
         ).encode()).hexdigest()


DATE_RE = re.compile(r"(?<!\d)(\d{1,2})\s*(?:[/／.\-]|月)\s*(\d{1,2})(?!\d)")


def card_date(item):
    """從標題找日期（例如 10/19、10／19、10.19、10月19日、115/10/19），
    標題沒有日期時改看內文第一行。回傳 (月, 日) 或 None。"""
    first_line = item["text"].split("\n", 1)[0]
    for s in (item["title"], first_line):
        for m in DATE_RE.finditer(s):
            month, day = int(m.group(1)), int(m.group(2))
            if 1 <= month <= 12 and 1 <= day <= 31:
                return month, day
    return None


def is_today_card(item, today):
    return card_date(item) == (today.month, today.day)


def notify(text):
    data = urllib.parse.urlencode({
        "chat_id": os.environ["TG_CHAT_ID"],
        "text": text[:4000],
        "disable_web_page_preview": "true",
    }).encode()
    fetch(f"https://api.telegram.org/bot{os.environ['TG_BOT_TOKEN']}/sendMessage", data)


def send(item, label):
    msg = f"📚 聯絡簿{label}：{item['title']}\n\n{item['text'] or '(無文字內容)'}"
    if item["image"]:
        msg += "\n\n🖼 有附圖，請點下方連結查看"
    msg += f"\n\n{item['link']}"
    notify(msg)


def save_state(state):
    with open(STATE_FILE, "w", encoding="utf-8") as f:
        json.dump(state, f, indent=0, sort_keys=True)


def read_feed(state, today, first_run=False):
    """抓 RSS。網址失效時回 None，並通知一次（不是每 10 分鐘紅一次就算了）。

    這個排程一天跑 60 次，整輪 raise 只會在 Actions 頁面堆一牆紅字，
    人不去翻就不知道——12/23 失效，隔天才發現。改成：
      4xx（網址／權限問題，不會自己好）→ 通知一次、正常結束，等人去換網址。
      其他（逾時、5xx）→ 照舊讓這一輪失敗，下一輪自己會再試。
    """
    try:
        items = load_items(os.environ["FEED_URL"])
    except urllib.error.HTTPError as e:
        if not 400 <= e.code < 500 or first_run:
            # first_run 還沒有 state 檔，這裡寫下去會變成一份只有 feed_error 的
            # 殘缺狀態，等網址修好那一輪就會把現有貼文全部當成新的發一遍。
            raise
        if state.get("feed_error") != today.isoformat():
            notify(f"⚠️ 聯絡簿抓不到了：HTTP {e.code}。\n\n"
                   f"FEED_URL 現在要放 padlet 的「網頁網址」"
                   f"（像 https://padlet.com/帳號/padlet-代號），不是舊的 RSS 網址。\n"
                   f"先在瀏覽器開一次那個網址確認打得開，再到 GitHub → Settings → "
                   f"Secrets and variables → Actions 更新 FEED_URL，就會自己恢復。\n\n"
                   f"（在修好之前每天只提醒這一次，不會一直吵。）")
            state["feed_error"] = today.isoformat()
            save_state(state)
        print(f"聯絡簿抓不到（HTTP {e.code}），等換網址。已通知。")
        return None
    if state.pop("feed_error", None):
        notify("✅ 聯絡簿又抓得到了，繼續監控。")
    return items


def main():
    now = datetime.datetime.now(TW)
    today = now.date()
    manual = "--manual" in sys.argv or "--test" in sys.argv

    first_run = not os.path.exists(STATE_FILE)
    state = {} if first_run else json.load(open(STATE_FILE, encoding="utf-8"))
    if state and "posts" not in state:  # 舊版格式
        state = {"posts": state}
    # 換過資料來源：貼文 id 的算法跟著變，舊的雜湊表整張對不上。
    # 這一輪只重建索引，不然會把整本聯絡簿當成新貼文發一遍。
    # 跟 first_run 分開記：first_run 是「連 state 檔都沒有」，那種情況
    # read_feed 不能寫檔（會寫出殘缺狀態），這裡已經有檔了，可以寫。
    # 只有雜湊算法改版：貼文 id 沒變，認得出來的就默默換成新雜湊，
    # 不發「更新」；真正沒看過的 id 照常通知。比整輪 rebaseline 溫和。
    redigest = bool(state) and state.get("source") == SOURCE \
        and state.get("digest") != DIGEST_VERSION
    if redigest:
        print(f"雜湊算法改版（→ v{DIGEST_VERSION}），已知貼文只換雜湊、不發通知")
    rebaseline = bool(state) and state.get("source") != SOURCE
    if rebaseline:
        print(f"資料來源換成 {SOURCE}，這一輪只重建索引、不發通知")
    fresh = first_run or rebaseline
    posts = state.get("posts", {})

    if not manual:
        if state.get("done") == today.isoformat():
            print("今天的聯絡簿已經傳過了，不再檢查")
            return
        if now.time() < START_TIME:
            print("還沒到 12:50，不檢查")
            return
        if not is_school_day(today):
            print("今天不用上課，不檢查")
            return

    items = read_feed(state, today, first_run)
    if items is None:
        return
    # 除錯用：只印日期，不印內容
    dates = sorted({d for d in map(card_date, items) if d})
    print(f"共 {len(items)} 篇，有日期的卡片 {len(dates)} 篇，"
          f"最近日期：{'%d/%d' % dates[-1] if dates else '無'}，今天：{today.month}/{today.day}")

    if "--test" in sys.argv:
        send(items[-1], "（測試）")
        print("已傳送測試訊息：", items[-1]["title"])
        return

    new_posts = {}
    today_sent = False
    for item in items:
        # 只存雜湊值，不存內容（避免聯絡簿內容外流）
        key = hashlib.sha256(item["id"].encode()).hexdigest()[:16]
        h = digest(item)
        new_posts[key] = h
        has_content = bool(item["text"] or item["image"])

        if is_today_card(item, today) and has_content:
            # 今天的聯絡簿：不論是剛發還是老師之前就先填好，都傳一次
            if not fresh or manual:
                send(item, "（今日）")
                print("已通知今日聯絡簿：", item["title"])
                today_sent = True
            continue

        if fresh or posts.get(key) == h or not has_content:
            continue  # 沒變動，或是老師先建的空白卡片
        if redigest and key in posts:
            continue  # 改版那一輪：認得的貼文只換雜湊
        label = "更新" if key in posts else "新貼文"
        send(item, label)
        print("已通知：", label, item["title"])

    new_state = {"posts": new_posts, "source": SOURCE, "digest": DIGEST_VERSION}
    if today_sent:
        new_state["done"] = today.isoformat()
    elif state.get("done"):
        new_state["done"] = state["done"]
    if new_state != state:
        save_state(new_state)
    if fresh:
        print(f"已記錄 {len(items)} 篇現有貼文（這一輪不發通知）")


if __name__ == "__main__":
    main()
