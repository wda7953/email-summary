import os
import sys
from datetime import datetime, date, timedelta

import pytz

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import booking_calendars as c  # noqa: E402

_TZ = pytz.timezone("Asia/Taipei")


def test_uses_expand_not_date_search():
    src = open(c.__file__, encoding="utf-8").read()
    assert "expand=True" in src, "iCloud 讀取必須 expand=True 展開重複性事件"
    assert "date_search" not in src, "禁用 date_search（會漏算固定週課）"


def test_has_gcal_id():
    assert c.GCAL_ID.endswith("@group.calendar.google.com")


def test_is_roulie_studio_keeps_only_roulie_titles():
    assert c.is_roulie_studio("靜（柔力）900") is True
    assert c.is_roulie_studio("打掃") is False
    assert c.is_roulie_studio("陳麗卿 1200") is False


def test_is_roulie_gcal_keeps_roulie_or_olan_case_insensitive():
    assert c.is_roulie_gcal("小丘（柔力）900") is True
    assert c.is_roulie_gcal("Olan 個人時段") is True
    assert c.is_roulie_gcal("OLAN") is True
    assert c.is_roulie_gcal("陳麗卿 1200") is False


class _FakeDt:
    def __init__(self, dt):
        self.dt = dt


class _FakeEvent:
    def __init__(self, summary, dt):
        self.icalendar_component = {"SUMMARY": summary, "DTSTART": _FakeDt(dt)}


class _FakeCal:
    """模擬 iCloud recurrence override：只有查到當天才回事件（寬窗一次 expand 會漏掉）。"""
    def __init__(self, hit_day):
        self.hit_day = hit_day
        self.calls = []

    def search(self, start, end, event=True, expand=True):
        self.calls.append((start, end))
        d = start.astimezone(_TZ).date()
        if d == self.hit_day:
            dt = _TZ.localize(datetime(d.year, d.month, d.day, 15, 0))
            return [_FakeEvent("鄭鄭 500", dt)]
        return []


def test_icloud_fetch_queries_per_day_and_catches_override(monkeypatch):
    """被改過的週期課（只在單日查得到）必須逐日分段查才抓得到；防退回寬窗一次 expand。"""
    hit = date(2026, 12, 16)
    fake = _FakeCal(hit)
    monkeypatch.setattr(c, "_icloud_cal", lambda name_kw: fake)

    start = _TZ.localize(datetime(2026, 12, 13, 0, 0))
    end = start + timedelta(days=8)   # 12/13–12/20 視窗

    names = c._icloud_summaries("武士", start, end)
    assert "鄭鄭 500" in names, "逐日查要能抓到被改過的週期課（寬窗 expand 會漏）"
    assert len(fake.calls) >= 7, "必須逐日分段查，而非一次寬窗查整段"


def test_icloud_chunk_dedups_event_to_its_own_day(monkeypatch):
    """每筆事件只歸入其日期所屬的子窗，不會被相鄰日各算一次。"""
    hit = date(2026, 12, 16)
    fake = _FakeCal(hit)
    monkeypatch.setattr(c, "_icloud_cal", lambda name_kw: fake)
    start = _TZ.localize(datetime(2026, 12, 13, 0, 0))
    end = start + timedelta(days=8)
    dated = c._icloud_events_dated("武士", start, end)
    hits = [(s, d) for (s, d) in dated if s == "鄭鄭 500"]
    assert hits == [("鄭鄭 500", hit)], "override 事件應只出現一次、且掛在 12/16"
