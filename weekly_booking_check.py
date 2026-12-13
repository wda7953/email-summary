"""每週排課核對 orchestrator：讀名單＋行事曆 → 比對 → 發 LINE。

視窗＝執行當天起 8 天（含當天）；可用 CHECK_START=YYYY-MM-DD 覆蓋（測試/校準）。
"""
import json
import os
from datetime import datetime, timedelta

import pytz
import requests

from app_sheet import fetch_students
from booking_calendars import fetch_calendar_events
from booking_check import (
    SKIP_STUDENTS, active_students, extract_name, match, self_check, build_message,
)

TZ = pytz.timezone("Asia/Taipei")


def window():
    ov = os.environ.get("CHECK_START", "").strip()
    if ov:
        start = TZ.localize(datetime(int(ov[:4]), int(ov[5:7]), int(ov[8:10])))
    else:
        now = datetime.now(TZ)
        start = TZ.localize(datetime(now.year, now.month, now.day))
    return start, start + timedelta(days=8)   # end 不含當日 → 涵蓋含當天共 8 天


def load_aliases():
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "booking_aliases.json")
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except FileNotFoundError:
        return {}


def load_skip():
    """讀跳過核對的學員清單（booking_skip_students.json），資料化維護，不用改 code。
    用途：每週六固定上課、但行事曆記成一塊「Olan 3:30–7:30」區塊、沒寫個別名字，
    核對抓不到名字會誤報漏排，故跳過（仁哥／六哥／蔡如斐／淑華姊／順哥）。
    暫時停課但還有堂數的人不放這裡，放 paused_students.json（見 load_paused）。
    檔案不存在時退回 booking_check.SKIP_STUDENTS 當保底。"""
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "booking_skip_students.json")
    try:
        with open(path, encoding="utf-8") as f:
            return set(json.load(f))
    except FileNotFoundError:
        return SKIP_STUDENTS


def load_paused():
    """讀暫停學員清單（paused_students.json）：還有剩餘堂數、只是暫時停課的在線學員，
    核對時一併跳過、不報漏排；復課時把名字刪掉即可。檔案不存在時回空集合。
    與 load_skip()（週六 Olan 區塊固定班）語意分開，方便日後追誰在暫停。"""
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "paused_students.json")
    try:
        with open(path, encoding="utf-8") as f:
            return set(json.load(f))
    except FileNotFoundError:
        return set()


def load_pairs():
    """讀名字共用組清單（booking_pairs.json），給 App 沒登記 partner_id 的組合用
    （如 小叔叔↔媽媽 擇一有排即可）。檔案不存在時回空 list（不影響其他判斷）。"""
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "booking_pairs.json")
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except FileNotFoundError:
        return []


def send_line(msg):
    resp = requests.post(
        "https://api.line.me/v2/bot/message/push",
        headers={"Authorization": f"Bearer {os.environ['LINE_CHANNEL_ACCESS_TOKEN']}",
                 "Content-Type": "application/json"},
        json={"to": os.environ["LINE_USER_ID"], "messages": [{"type": "text", "text": msg}]},
        timeout=10,
    )
    print("LINE push:", resp.status_code)


def main():
    start, end = window()
    print(f"核對視窗：{start.date()} ~ {(end - timedelta(days=1)).date()}")

    try:
        paused = load_paused()
        active = active_students(fetch_students(), skip=load_skip() | paused)
        raw_events = fetch_calendar_events(start, end)
        aliases = load_aliases()
        pairs = load_pairs()
    except Exception as ex:
        # 讀名單／行事曆／設定檔（含 booking_aliases.json、booking_pairs.json 壞掉）
        # 失敗都要發得出 LINE，不然就是「沒收到通知」而不是「收到失敗通知」——後者才有用。
        send_line(f"⚠️ 排課核對執行失敗，請查 GitHub Actions log：\n{ex}")
        raise

    # DEBUG 實驗(查完移除)：測武士行事曆不同視窗寬度能否展開 12/16 鄭鄭的 override
    import booking_calendars as _bc
    from datetime import datetime as _dt
    _cal = _bc._icloud_cal("武士")
    def _probe(label, s, e):
        hits = []
        for ev in _cal.search(start=s, end=e, event=True, expand=True):
            try:
                su = str(ev.icalendar_component.get("SUMMARY", ""))
                if "鄭" in su:
                    ds = ev.icalendar_component.get("DTSTART")
                    hits.append((su, getattr(ds, "dt", None)))
            except Exception:
                pass
        print(f"DEBUG probe {label}: 鄭事件={hits}")
    _mk = lambda y, mo, da: TZ.localize(_dt(y, mo, da, 0, 0))
    _probe("8天 12/13-12/21", _mk(2026,12,13), _mk(2026,12,21))
    _probe("7天 12/13-12/20", _mk(2026,12,13), _mk(2026,12,20))
    _probe("1天 12/16-12/17", _mk(2026,12,16), _mk(2026,12,17))
    _probe("3天 12/15-12/18", _mk(2026,12,15), _mk(2026,12,18))
    _probe("7天 12/16-12/23", _mk(2026,12,16), _mk(2026,12,23))
    _probe("整月 12/01-12/31", _mk(2026,12,1), _mk(2026,12,31))
    print("DEBUG 實驗結束，本次不發 LINE")
    return

    calendar_names = [nm for (summary, kind) in raw_events
                      if (nm := extract_name(summary, kind))]

    warnings = self_check(len(active), len(raw_events), len(calendar_names))
    result = match(active, calendar_names, aliases, pairs=pairs)
    msg = build_message(start, result, warnings, paused=paused)
    print(msg)
    send_line(msg)


if __name__ == "__main__":
    main()
