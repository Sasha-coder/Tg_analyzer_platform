"""Search one read-only Radar scope. All user inputs are bound parameters."""

from dataclasses import dataclass
from datetime import datetime
import re

from main import RadarError

ORDERS = {
    "auto": "m.date DESC, m.id DESC",
    "new": "m.date DESC, m.id DESC",
    "old": "m.date, m.id",
    "score": "m.score DESC, m.date DESC, m.id DESC",
}
KINDS = {
    "all": "Все",
    "deadline": "Дедлайны",
    "event": "События",
    "question": "Без ответа",
    "change": "Переносы",
}
DATE = re.compile(r"(\d{1,2})\.(\d{1,2})(?:\.(\d{4}))?")
ENDINGS = re.compile(r"(?:ого|ому|ыми|ов|ый|ая|ое|ых|ые|а|у|и|е|ы)$")


@dataclass(frozen=True)
class Search:
    text: str = ""
    kind: str = "all"
    chat: int | None = None
    author: str = ""
    start: str = ""
    end: str = ""
    order: str = "auto"
    important: bool = False
    page: int = 0


def parse_day(raw):
    if not raw.strip():
        return ""
    for fmt in ("%d.%m.%Y", "%Y-%m-%d"):
        try:
            return datetime.strptime(raw.strip(), fmt).date().isoformat()
        except ValueError:
            pass
    raise RadarError("Проверьте дату публикации. Пример — 23.09.2026.")


def normalize(value):
    return (value or "").casefold().replace("ё", "е")


def terms(text):
    """Simple Russian endings, not a full morphological analyzer."""
    parts = [s.strip(" ,;?!") for s in normalize(text).split()]
    parts = [p for p in parts if p] or ([text.strip()] if text.strip() else [])
    if len(parts) > 16 or len(text) > 240:
        raise RadarError("Сократите запрос до 16 слов и 240 символов.")
    first = first_assignment(text)
    for part in parts:
        if first and part == "первое":
            continue
        if part in ("дз", "домашка"):
            yield ("дз", "домашн", "задани")
        elif len(part) >= 6 and re.fullmatch("[а-я]+", part):
            root = ENDINGS.sub("", part)
            yield (root if len(root) >= 5 else part,)
        else:
            yield (part,)


def first_assignment(text):
    words = [s.strip(" ,;?!") for s in normalize(text).split()]
    return "первое" in words and any(x in words for x in ("дз", "задание", "домашнее"))


def find(db, q, threshold, limit):
    if q.kind not in KINDS or q.order not in ORDERS or type(q.page) is not int or not 0 <= q.page <= 10**8:
        raise RadarError("Сбросьте фильтры и повторите поиск.")
    start, end = parse_day(q.start), parse_day(q.end)
    if start and end and start > end:
        raise RadarError("Дата начала позже даты окончания. Поменяйте даты местами.")
    conditions = ["m.owner_id=?"]
    params = [db.owner_id]

    def add(sql, *args):
        conditions.append(sql)
        params.extend(args)

    if q.chat is not None:
        add("m.chat_id=?", q.chat)
    if q.author.strip():
        add("instr(fold(m.sender),?)>0", normalize(q.author.strip()))
    if start:
        add("m.date>=?", start)
    if end:
        add("m.date<=?", end + " 23:59:59")
    if q.important:
        add("m.is_mine=0 AND m.score>=?", threshold)
    if q.kind in ("deadline", "event"):
        add("EXISTS(SELECT 1 FROM deadlines d WHERE d.message_ref=m.id AND d.kind=?)", q.kind)
    if q.kind == "change":
        add(
            "(instr(fold(m.text),'перенос') OR instr(fold(m.text),'перенес') OR instr(fold(m.text),'продл') OR instr(fold(m.text),'отмен'))"
        )
    if q.kind == "question":
        add("m.is_question=1 AND m.answered=0")

    needles = []
    for group in terms(q.text):
        token = group[0]
        if re.fullmatch(r"#\d+", token):
            if len(token) > 20 or int(token[1:]) > 2**63 - 1:
                raise RadarError("Слишком большой номер поста.")
            add("m.id=?", int(token[1:]))
        elif match := DATE.fullmatch(token):
            day, month, year = match.groups()
            try:
                dt = datetime(int(year or 2000), int(month), int(day))
            except ValueError:
                raise RadarError("Такой даты нет в календаре.") from None
            value = dt.date().isoformat() if year else dt.date().isoformat()[5:]
            index = 1 if year else 6
            add(
                """(substr(m.date,?,?)=? OR EXISTS(SELECT 1 FROM deadlines d
                    WHERE d.message_ref=m.id AND substr(d.date,?,?)=?)
                    OR instr(m.text,?)>0)""",
                index,
                len(value),
                value,
                index,
                len(value),
                value,
                token,
            )
        else:
            needles.append(group)

    def matches(body, chat, topic, author):
        haystack = normalize(" ".join((body or "", chat or "", topic or "", author or "")))
        return all(any(term in haystack for term in group) for group in needles)

    db.conn.create_function("fold", 1, normalize)
    if needles:
        db.conn.create_function("matches_query", 4, matches)
        add("matches_query(m.text,m.chat_name,m.topic,m.sender)")
    # Stable tie-break on ID. A post with several dates occurs only once.
    order = ORDERS[q.order]
    if q.order == "auto" and first_assignment(q.text):
        order = "CASE WHEN EXISTS(SELECT 1 FROM deadlines d WHERE d.message_ref=m.id AND d.kind='deadline') THEN 0 ELSE 1 END, m.date, m.id"
    rows = db.conn.execute(
        f"""
        SELECT m.id, m.date, m.sender, m.text, m.score, m.chat_name, m.topic,
               COUNT(*) OVER() AS total,
               (SELECT count(*) FROM deadlines d WHERE d.message_ref=m.id) AS dates_count,
               (SELECT count(*) FROM deadlines d WHERE d.message_ref=m.id AND d.is_done=0) AS open_dates,
               (SELECT min(d.date) FROM deadlines d WHERE d.message_ref=m.id AND d.kind='deadline') AS deadline,
               (SELECT min(d.date) FROM deadlines d WHERE d.message_ref=m.id AND d.kind='event') AS event
        FROM messages m WHERE {" AND ".join(conditions)}
        ORDER BY {order} LIMIT ? OFFSET ?""",
        (*params, limit, q.page * limit),
    ).fetchall()
    return [dict(r) for r in rows]
