"""Per-user preferences. The server config and its secrets stay outside the form."""

import json
from contextlib import contextmanager
from contextvars import ContextVar
from types import SimpleNamespace
import regex
from core import config as defaults

RANGES = {
    "IMPORTANT_SCORE": (-10, 30, "Порог важности"),
    "IMPORTANT_DEFAULT_DAYS": (1, 90, "Дней в «Важном»"),
    "LIST_LIMIT": (1, 150, "Размер выдачи"),
    "DAY_IMPORTANT_LIMIT": (1, 50, "Важных в сводке"),
    "TOP_LIMIT": (1, 30, "Участников и чатов в рейтинге"),
    "SOON_DAYS": (0, 30, "Скоро · дней"),
    "URGENT_DAYS": (0, 30, "Срочно · дней"),
    "DEFAULT_DEADLINE_HOUR": (0, 23, "Час по умолчанию"),
    "DEFAULT_DEADLINE_MINUTE": (0, 59, "Минута по умолчанию"),
    "MAX_DAYS_AHEAD": (1, 365, "Горизонт дат без года"),
    "YEAR_ROLLOVER_DAYS": (0, 365, "Порог переноса на следующий год"),
    "EVENT_DISCOUNT": (0, 10, "Штраф за событие"),
    "KEYWORDS_MAX": (0, 50, "Лимит баллов ключевых слов"),
    "STATS_DAYS": (1, 90, "Дней на графике"),
    "TEXT_WIDTH": (40, 250, "Длина превью"),
    "PLACE_WIDTH": (10, 80, "Длина названия чата"),
    "NAME_WIDTH": (8, 50, "Длина имени"),
}
LABELS = {
    "MY_USER_ID": "Telegram ID для одиночного чата",
    "MY_USERNAME": "Имя с @",
    "MY_NAMES": "Варианты имени",
    "VIP_SENDERS": "Приоритетные авторы",
    "WATCH_CHATS": "Включать группы по части названия",
    "WATCH_ALL_PERSONAL": "Загружать личные чаты",
    "AUTO_VIP_ADMINS": "Повышать приоритет администраторов",
    "NOISE_WORDS": "Короткие ответы",
    "TOPIC_WEIGHTS": "Темы и баллы",
    "KEYWORDS": "Шаблоны поиска и баллы",
    "UNKNOWN_SENDER": "Автор без имени",
    "UNKNOWN_CHAT": "Чат без названия",
    "GENERAL_TOPIC": "Общая тема",
    "DELETED_ACCOUNT": "Удалённый пользователь",
    "VIZ_PERIODS": "Периоды графиков",
}
WEIGHT_NAMES = dict(
    zip(
        defaults.WEIGHTS,
        (
            "Упоминание",
            "Имя",
            "Ответ мне",
            "Личный чат",
            "Приоритетный автор",
            "Ключевые слова",
            "Дедлайн",
            "Близкий срок",
            "Вопрос мне",
            "Объявление",
            "Тема",
            "Шум",
        ),
        strict=True,
    )
)
KEYS = [*RANGES, *LABELS, "WEIGHTS"]
_current = ContextVar("preferences", default=None)


class Proxy:
    def __getattr__(self, key):
        return (_current.get() or {}).get(key, getattr(defaults, key))


config = Proxy()


@contextmanager
def using(values):
    token = _current.set(values)
    try:
        yield
    finally:
        _current.reset(token)


def read(db):
    row = db.conn.execute("SELECT payload FROM preferences WHERE owner=?", (db.owner_id,)).fetchone()
    return json.loads(row[0]) if row else {}


def options(values):
    return SimpleNamespace(
        **{key: values.get(key, getattr(defaults, key)) for key in KEYS},
        DAY_FORMAT=defaults.DAY_FORMAT,
        MAX_IMPORTANT_DAYS=defaults.MAX_IMPORTANT_DAYS,
    )


def validate(values):
    from main import RadarError

    def check(ok, label):
        if not ok:
            raise RadarError("Проверьте поле «" + label + "». Изменения не сохранены.")

    check(set(values) <= set(KEYS), "Настройки")
    for k, v in values.items():
        default = getattr(defaults, k)
        if k in RANGES:
            lo, hi, label = RANGES[k]
            check(type(v) is int and lo <= v <= hi, label)
        elif k == "MY_USER_ID":
            check(v is None or type(v) is int and 0 < v < 2**63, LABELS[k])
        elif k == "VIZ_PERIODS":
            check(
                isinstance(v, (tuple, list))
                and 1 <= len(v) <= 8
                and all(type(n) is int and 1 <= n <= 365 for n in v),
                LABELS[k],
            )
        elif isinstance(default, dict):
            label = LABELS.get(k, "Веса")
            check(
                isinstance(v, dict)
                and len(v) <= 120
                and all(
                    isinstance(s, str) and s.strip() and len(s) <= 160 and type(n) is int and -20 <= n <= 20
                    for s, n in v.items()
                ),
                label,
            )
            if k == "WEIGHTS":
                check(v.keys() == default.keys(), label)
            if k == "KEYWORDS":
                for pattern in v:
                    try:
                        regex.compile(pattern, regex.I)
                    except (regex.error, OverflowError, RecursionError):
                        raise RadarError(
                            f"Ошибка шаблона «{pattern}». Проверьте скобки и экранирование."
                        ) from None
        elif isinstance(default, list):
            check(
                isinstance(v, list)
                and len(v) <= 300
                and all(isinstance(x, str) and 0 < len(x) <= 100 for x in v),
                LABELS[k],
            )
        elif isinstance(default, bool):
            check(type(v) is bool, LABELS[k])
        else:
            check(isinstance(v, str) and len(v) <= 100 and (v.strip() or k == "MY_USERNAME"), LABELS[k])
    opts = options(values)
    check(opts.URGENT_DAYS <= opts.SOON_DAYS, "Срочно ≤ Скоро")


def save(service, values):
    validate(values)
    with service.radar() as r, r.db.transaction(), using(values):
        r.db.conn.execute(
            """INSERT INTO preferences VALUES(?,?)
            ON CONFLICT(owner) DO UPDATE SET payload=excluded.payload""",
            (service.owner_id, json.dumps(values, ensure_ascii=False)),
        )
        return r.score_messages(only_new=False)
