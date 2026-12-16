"""One-time, in-memory calendar downloads."""

from datetime import datetime, timezone
from hashlib import sha256
from secrets import token_urlsafe
from threading import Lock
from time import monotonic
from fastapi import Response
from icalendar import Calendar, Event

_cache = {}
_lock = Lock()


def summary(rows):
    return "\n".join(f"{r['date']} · {'Дедлайн' if r['kind'] == 'deadline' else 'Событие'}" for r in rows)


def ical(rows):
    cal = Calendar()
    cal.add("prodid", "-//TG Radar//Study//RU")
    cal.add("version", "2.0")
    for row in rows:
        event = Event()
        label = "Дедлайн" if row["kind"] == "deadline" else "Событие"
        uid = sha256(f"{row['id']}:{row['date']}:{row['place']}".encode()).hexdigest()
        event.add("uid", uid + "@tg-radar.local")
        event.add("dtstamp", datetime.now(timezone.utc))
        event.add("dtstart", datetime.strptime(row["date"], "%Y-%m-%d %H:%M"))
        event.add("summary", f"{label} · {row['place']}")
        cal.add_component(event)
    return cal.to_ical()


def issue(data):
    with _lock:
        now = monotonic()
        for key in list(_cache):
            if _cache[key][0] <= now:
                del _cache[key]
        if len(_cache) >= 32:
            del _cache[next(iter(_cache))]
        key = token_urlsafe(32)
        _cache[key] = (now + 90, data)
        return "/calendar/" + key


def install(server):
    @server.get("/calendar/{key}")
    def download(key: str):
        with _lock:
            until, data = _cache.pop(key, (0, None))
        if until <= monotonic():
            return Response(
                "Ссылка истекла. Повторите экспорт в TG Radar.", status_code=410, media_type="text/plain"
            )
        return Response(
            data,
            media_type="text/calendar",
            headers={
                "Cache-Control": "no-store",
                "Content-Disposition": 'attachment; filename="TG-Radar.ics"',
            },
        )
