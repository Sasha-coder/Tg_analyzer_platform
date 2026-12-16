import sqlite3
from contextlib import contextmanager
from datetime import datetime

from features.settings.preferences import config

PLACE_SQL = "COALESCE(topic, chat_name)"
DAY_SQL = "substr(date, 1, 10)"
IMPORTANT_SQL = "SUM(score >= ? AND is_mine = 0)"
CLI_OWNER = 0


class Telegram_DB:
    def __init__(self, db_path, owner_id: int = CLI_OWNER):
        """
        Инициализация соединения с SQLite 
        """
        self.conn = sqlite3.connect(db_path)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA foreign_keys = ON")
        self.conn.create_function("py_lower", 1, lambda s: s.lower() if s else s)
        self.cursor = self.conn.cursor()
        self.owner_id = owner_id

    @contextmanager
    def transaction(self):
        with self.conn:
            self.conn.execute("BEGIN IMMEDIATE")
            yield

    def _create_tables(self):
        """
        Создание таблицы messages
        topic — тема форума (NULL, если в чате нет тем)
        is_admin — отправитель совершал админские действия (создавал темы, закреплял)
        score = NULL — сообщение ещё не оценено; reasons — сработавшие фильтры через "; "
        is_question — вопрос ко мне, answered — я писал в эту тему/чат после вопроса
        """
        self.cursor.execute('''
            CREATE TABLE messages (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                owner_id INTEGER NOT NULL CHECK (owner_id >= 0),
                chat_id INTEGER,
                chat_name TEXT,
                chat_type TEXT,
                topic TEXT,
                message_id INTEGER,
                sender TEXT,
                sender_id TEXT,
                date TEXT,
                text TEXT,
                reply_to INTEGER,
                media TEXT,
                is_mine INTEGER DEFAULT 0,
                is_admin INTEGER DEFAULT 0,
                is_pinned INTEGER DEFAULT 0,
                score INTEGER,
                reasons TEXT,
                is_question INTEGER DEFAULT 0,
                answered INTEGER DEFAULT 0,
                UNIQUE (owner_id, chat_id, message_id)
            );
        ''')
        self.cursor.execute('''
            CREATE TABLE deadlines (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                message_ref INTEGER REFERENCES messages(id) ON DELETE CASCADE,
                date TEXT,
                kind TEXT,
                raw TEXT,
                is_done INTEGER DEFAULT 0,
                remind_at TEXT,
                push_id TEXT,
                mac_key TEXT,
                mac_label TEXT NOT NULL DEFAULT '',
                UNIQUE (message_ref, date)
            );
        ''')
        self.cursor.execute("CREATE INDEX messages_owner_date ON messages (owner_id, date);")
        self._index_reminders()

    def _index_reminders(self):
        self.cursor.execute("""
            CREATE INDEX IF NOT EXISTS active_reminders ON deadlines (remind_at)
            WHERE remind_at IS NOT NULL AND is_done = 0;
        """)

    def initialize(self):
        """
        Создаёт таблицы или переносит старые данные в архив терминальной версии.
        """
        with self.transaction():
            from features.folders.store import install
            install(self.conn)
            self.conn.execute("CREATE TABLE IF NOT EXISTS preferences(owner INTEGER PRIMARY KEY, payload TEXT NOT NULL)")
            tables = {row[0] for row in self.conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table' AND name IN ('messages', 'deadlines');"
            )}
            if not tables:
                self._create_tables()
                return
            if tables != {"messages", "deadlines"}:
                raise sqlite3.DatabaseError("Incomplete radar schema")
            columns = [row["name"] for row in self.conn.execute("PRAGMA table_info(messages);")]
            if "owner_id" in columns:
                # В существующих веб-архивах сохраняем все ID, даты и отметки выполнения.
                deadline_columns = {row["name"] for row in self.conn.execute("PRAGMA table_info(deadlines)")}
                if "remind_at" not in deadline_columns:
                    self.cursor.execute("ALTER TABLE deadlines ADD COLUMN remind_at TEXT;")
                if "push_id" not in deadline_columns:
                    self.cursor.execute("ALTER TABLE deadlines ADD COLUMN push_id TEXT;")
                if "mac_key" not in deadline_columns:
                    self.cursor.execute("ALTER TABLE deadlines ADD COLUMN mac_key TEXT;")
                if "mac_label" not in deadline_columns:
                    self.cursor.execute("ALTER TABLE deadlines ADD COLUMN mac_label TEXT NOT NULL DEFAULT '';")
                self._index_reminders()
                return

            self.cursor.execute("ALTER TABLE deadlines RENAME TO legacy_deadlines;")
            self.cursor.execute("ALTER TABLE messages RENAME TO legacy_messages;")
            self._create_tables()
            message_columns = """
                id, chat_id, chat_name, chat_type, topic, message_id, sender, sender_id, date,
                text, reply_to, media, is_mine, is_admin, is_pinned, score, reasons, is_question, answered
            """
            self.cursor.execute(f'''
                INSERT INTO messages (owner_id, {message_columns})
                SELECT ?, {message_columns} FROM legacy_messages;
            ''', (CLI_OWNER,))
            self.cursor.execute('''
                INSERT INTO deadlines (id, message_ref, date, kind, raw, is_done)
                SELECT id, message_ref, date, kind, raw, is_done FROM legacy_deadlines;
            ''')
            self.cursor.execute("DROP TABLE legacy_deadlines;")
            self.cursor.execute("DROP TABLE legacy_messages;")

    def insert_messages(self, messages: list[dict]) -> int:
        """
        Вставка сообщений из экспорта. Уже существующие (тот же чат и id) пропускаются.
        Возвращает:
            сколько сообщений добавлено
        """
        before = self.conn.total_changes
        self.cursor.executemany('''
            INSERT INTO messages (owner_id, chat_id, chat_name, chat_type, topic, message_id, sender, sender_id,
                                            date, text, reply_to, media, is_mine, is_admin, is_pinned)
            VALUES (:owner_id, :chat_id, :chat_name, :chat_type, :topic, :message_id, :sender, :sender_id,
                    :date, :text, :reply_to, :media, :is_mine, :is_admin, :is_pinned)
            ON CONFLICT (owner_id, chat_id, message_id) DO NOTHING;
        ''', ({**message, "owner_id": self.owner_id} for message in messages))
        return self.conn.total_changes - before

    def mark_admins(self, chat_id: int, admin_ids: set):
        """
        Пометить сообщения админов
        """
        self.cursor.executemany('''
            UPDATE messages SET is_admin = 1 WHERE owner_id = ? AND chat_id = ? AND sender_id = ?;
        ''', ((self.owner_id, chat_id, admin_id) for admin_id in admin_ids))

    def get_messages_for_scoring(self, only_new: bool = True) -> list[dict]:
        """
        Сообщения для оценки: только новые (score IS NULL) или все (для rescore)
        Дата переводится из строки в datetime
        """
        condition = "AND score IS NULL" if only_new else ""
        self.cursor.execute(f'SELECT * FROM messages WHERE owner_id = ? {condition} ORDER BY date;', (self.owner_id,))
        messages = [dict(row) for row in self.cursor.fetchall()]
        for msg in messages:
            msg["date"] = datetime.strptime(msg["date"], config.DATETIME_FORMAT)
        return messages

    def get_my_message_keys(self) -> set:
        """
        Множество (chat_id, message_id) моих сообщений — для фильтра "ответ мне"
        """
        self.cursor.execute('SELECT chat_id, message_id FROM messages WHERE owner_id = ? AND is_mine = 1;', (self.owner_id,))
        return {(row[0], row[1]) for row in self.cursor.fetchall()}

    def save_score(self, message_ref: int, score: int, reasons: list, is_question: bool):
        """
        Сохранение оценки сообщения
        """
        self.cursor.execute(
            'UPDATE messages SET score = ?, reasons = ?, is_question = ? WHERE owner_id = ? AND id = ?;',
            (score, "; ".join(reasons), int(is_question), self.owner_id, message_ref)
        )

    def insert_deadlines(self, message_ref: int, deadlines: list[dict]):
        """
        Сохранение дат, найденных в сообщении (без commit)
        """
        for item in deadlines:
            self.cursor.execute('''
                INSERT INTO deadlines (message_ref, date, kind, raw)
                SELECT id, ?, ?, ? FROM messages WHERE owner_id = ? AND id = ?
                ON CONFLICT (message_ref, date) DO NOTHING;
            ''', (item["date"].strftime(config.DEADLINE_FORMAT), item["kind"], item["raw"],
                  self.owner_id, message_ref))

    def update_answered(self):
        """
        Вопрос ко мне считается отвеченным, если позже я писал в тот же чат и ту же тему
        Один запрос на всю таблицу: для каждого вопроса проверяется, есть ли моё сообщение после него
        """
        self.cursor.execute('''
            UPDATE messages
            SET answered = EXISTS (
                SELECT 1 FROM messages AS mine
                WHERE mine.is_mine = 1
                  AND mine.owner_id = messages.owner_id
                  AND mine.chat_id = messages.chat_id
                  AND mine.topic IS messages.topic
                  AND mine.date > messages.date
            )
            WHERE owner_id = ? AND is_question = 1;
        ''', (self.owner_id,))

    def get_last_date(self):
        """
        Дата последнего сообщения в базе ("ГГГГ-ММ-ДД") или None
        """
        self.cursor.execute('SELECT substr(MAX(date), 1, 10) FROM messages WHERE owner_id = ?;', (self.owner_id,))
        return self.cursor.fetchone()[0]

    def get_totals(self):
        """
        Общие цифры: (сообщений, чатов, первая дата, последняя дата)
        """
        self.cursor.execute('''
            SELECT COUNT(*), COUNT(DISTINCT chat_id), MIN(date), MAX(date) FROM messages WHERE owner_id = ?;
        ''', (self.owner_id,))
        return self.cursor.fetchone()

    def get_day_overview(self, day: str, min_score: int):
        """
        Сводка за день по местам (тема или чат): (место, всего сообщений, важных)
        """
        self.cursor.execute(f'''
            SELECT {PLACE_SQL} AS place, COUNT(*) AS total, {IMPORTANT_SQL}
            FROM messages
            WHERE owner_id = ? AND {DAY_SQL} = ?
            GROUP BY place
            ORDER BY total DESC;
        ''', (min_score, self.owner_id, day))
        return self.cursor.fetchall()

    def get_important(self, min_score: int, date_from: str, date_to: str, limit: int = None, *, with_deadline=False):
        """
        Важные сообщения за период [date_from, date_to] (даты "ГГГГ-ММ-ДД"), сначала самые важные
        """
        limit = config.LIST_LIMIT if limit is None else limit
        self.cursor.execute(f'''
            SELECT id, date, {PLACE_SQL}, sender, text, score, reasons
            FROM messages
            WHERE owner_id = ? AND is_mine = 0 AND score >= ? AND {DAY_SQL} BETWEEN ? AND ?
              AND (?=0 OR EXISTS (SELECT 1 FROM deadlines d WHERE d.message_ref=messages.id AND d.kind='deadline'))
            ORDER BY score DESC, date DESC
            LIMIT ?;
        ''', (self.owner_id, min_score, date_from, date_to, with_deadline, limit))
        return self.cursor.fetchall()

    def get_message(self, message_ref: int):
        """
        Одно сообщение целиком
        """
        self.cursor.execute('''
            SELECT id, date, chat_name, topic, sender, text, score, reasons
            FROM messages WHERE owner_id = ? AND id = ?;
        ''', (self.owner_id, message_ref))
        return self.cursor.fetchone()

    def get_message_deadlines(self, message_ref: int):
        """
        Даты, найденные в одном сообщении
        """
        self.cursor.execute('''
            SELECT d.date, d.kind, d.raw FROM deadlines d
            JOIN messages m ON m.id = d.message_ref
            WHERE m.owner_id = ? AND m.id = ? ORDER BY d.date;
        ''', (self.owner_id, message_ref))
        return self.cursor.fetchall()

    def get_deadlines(self, date_from: str = None, created_on: str = None, min_score: int = None,
                      *, with_reminders: bool = False, reminders_only: bool = False):
        """
        Невыполненные дедлайны: (id, дата, вид, место, текст)
        date_from — только дедлайны не раньше этой даты ("ГГГГ-ММ-ДД ЧЧ:ММ")
        created_on — только из сообщений этого дня ("ГГГГ-ММ-ДД"), для сводки day
        min_score — только из сообщений, набравших столько баллов (отсекает даты из болтовни)
        with_reminders — добавить ID сообщения и время напоминания, сохраняя формат ответа для CLI по умолчанию
        reminders_only — только установленные напоминания, в порядке срабатывания
        """
        conditions, params = ["m.owner_id = ?", "d.is_done = 0"], [self.owner_id]
        if min_score is not None:
            conditions.append("m.score >= ?")
            params.append(min_score)
        if date_from:
            conditions.append("d.date >= ?")
            params.append(date_from)
        if created_on:
            conditions.append("substr(m.date, 1, 10) = ?")
            params.append(created_on)
        if reminders_only:
            conditions.append("d.remind_at IS NOT NULL")
        extra = ", d.message_ref, d.remind_at, d.mac_key, d.mac_label, d.push_id" if with_reminders or reminders_only else ""
        order = "d.remind_at, d.id" if reminders_only else "d.date, d.id"
        self.cursor.execute(f'''
            SELECT d.id, d.date, d.kind, {PLACE_SQL}, m.text{extra}
            FROM deadlines d
            JOIN messages m ON m.id = d.message_ref
            WHERE {" AND ".join(conditions)}
            ORDER BY {order};
        ''', params)
        return self.cursor.fetchall()

    def get_open_deadline(self, deadline_id: int) -> sqlite3.Row | None:
        return self.conn.execute("""
            SELECT d.date, d.mac_key FROM deadlines d JOIN messages m ON m.id = d.message_ref
            WHERE m.owner_id = ? AND d.id = ? AND d.is_done = 0;
        """, (self.owner_id, deadline_id)).fetchone()

    def update_reminder(self, deadline_id: int, when: str | None, expected: str | None = None,
                        *, mac_key: str | None = None, mac_label: str = "", push_id: str | None = None) -> bool:
        """Для снятия сигнала проверяем его прежнее время. Устаревший баннер не снимет новую настройку."""
        result = self.conn.execute("""
            UPDATE deadlines SET remind_at = ?, mac_key = ?, mac_label = ?, push_id = ?
            WHERE id = ? AND is_done = 0 AND (? IS NOT NULL OR remind_at = ?)
              AND EXISTS (SELECT 1 FROM messages WHERE id = deadlines.message_ref AND owner_id = ?);
        """, (when, mac_key, mac_label, push_id, deadline_id, when, expected, self.owner_id))
        return result.rowcount == 1

    def message_mac_keys(self, deadline_id: int) -> list[str]:
        """Находим все системные сигналы для тех дат, которые закрывает одна галочка."""
        rows = self.conn.execute("""
            SELECT d.mac_key FROM deadlines d
            JOIN messages m ON m.id = d.message_ref
            JOIN deadlines selected ON selected.message_ref = m.id
            WHERE m.owner_id = ? AND selected.id = ? AND d.is_done = 0 AND d.mac_key IS NOT NULL
            ORDER BY d.id;
        """, (self.owner_id, deadline_id))
        return [r[0] for r in rows]

    def mark_deadline_done(self, deadline_id: int, *, commit: bool = True) -> int:
        """
        Отметить дедлайн выполненным — вместе со всеми датами из того же сообщения
        Возвращает:
            сколько дат отмечено (0, если такого дедлайна нет)
        """
        self.cursor.execute('''
            UPDATE deadlines SET is_done = 1, remind_at = NULL, push_id = NULL, mac_key = NULL, mac_label = ''
            WHERE is_done = 0 AND message_ref = (
                SELECT d.message_ref FROM deadlines d
                JOIN messages m ON m.id = d.message_ref
                WHERE m.owner_id = ? AND d.id = ?
            );
        ''', (self.owner_id, deadline_id))
        if commit:
            self.conn.commit()
        return self.cursor.rowcount

    def get_unanswered(self, day: str = None, limit: int = None):
        """
        Вопросы ко мне без ответа (за один день или за всё время)
        """
        limit = config.LIST_LIMIT if limit is None else limit
        day_condition = f"AND {DAY_SQL} = ?" if day else ""
        params = (self.owner_id, day, limit) if day else (self.owner_id, limit)
        self.cursor.execute(f'''
            SELECT id, date, {PLACE_SQL}, sender, text, score
            FROM messages
            WHERE owner_id = ? AND is_question = 1 AND answered = 0 {day_condition}
            ORDER BY date DESC
            LIMIT ?;
        ''', params)
        return self.cursor.fetchall()

    def search(self, text: str, limit: int = None):
        """
        Поиск по тексту без учёта регистра
        """
        limit = config.LIST_LIMIT if limit is None else limit
        escaped = text.lower().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        self.cursor.execute(f'''
            SELECT id, date, {PLACE_SQL}, sender, text, score
            FROM messages
            WHERE owner_id = ? AND py_lower(text) LIKE ? ESCAPE '\\'
            ORDER BY date DESC
            LIMIT ?;
        ''', (self.owner_id, f"%{escaped}%", limit))
        return self.cursor.fetchall()

    def get_senders(self, min_score: int, limit: int = None):
        """
        Самые активные участники: (имя, id, сообщений, важных, админ ли)
        """
        limit = config.LIST_LIMIT if limit is None else limit
        self.cursor.execute('''
            SELECT sender, sender_id, COUNT(*) AS total, SUM(score >= ?), MAX(is_admin)
            FROM messages
            WHERE owner_id = ? AND is_mine = 0
            GROUP BY sender_id
            ORDER BY total DESC
            LIMIT ?;
        ''', (min_score, self.owner_id, limit))
        return self.cursor.fetchall()

    def get_activity_by_day(self, min_score: int, last_day: str, days: int):
        """
        Сообщений по дням за days дней до last_day: (день, всего, важных)
        """
        self.cursor.execute(f'''
            SELECT {DAY_SQL} AS day, COUNT(*), {IMPORTANT_SQL}
            FROM messages
            WHERE owner_id = ? AND day > date(?, ?)
            GROUP BY day
            ORDER BY day;
        ''', (min_score, self.owner_id, last_day, f"-{days} days"))
        return self.cursor.fetchall()

    def get_top_places(self, min_score: int, limit: int = None):
        """
        Самые активные темы/чаты: (место, всего, важных)
        """
        limit = config.TOP_LIMIT if limit is None else limit
        self.cursor.execute(f'''
            SELECT {PLACE_SQL} AS place, COUNT(*) AS total, {IMPORTANT_SQL}
            FROM messages
            WHERE owner_id = ?
            GROUP BY place
            ORDER BY total DESC
            LIMIT ?;
        ''', (min_score, self.owner_id, limit))
        return self.cursor.fetchall()

    def get_activity_by_hour(self):
        """
        Сообщений по часам суток: (час, количество)
        """
        self.cursor.execute('''
            SELECT CAST(substr(date, 12, 2) AS INTEGER) AS hour, COUNT(*)
            FROM messages
            WHERE owner_id = ?
            GROUP BY hour
            ORDER BY hour;
        ''', (self.owner_id,))
        return self.cursor.fetchall()

    def get_places_since(self, min_score: int, date_from: str, limit: int = None):
        """
        Самые активные темы/чаты с даты date_from (ГГГГ-ММ-ДД): (место, всего, важных)
        """
        limit = config.TOP_LIMIT if limit is None else limit
        self.cursor.execute(f'''
            SELECT {PLACE_SQL} AS place, COUNT(*) AS total, {IMPORTANT_SQL}
            FROM messages
            WHERE owner_id = ? AND {DAY_SQL} >= ?
            GROUP BY place
            ORDER BY total DESC
            LIMIT ?;
        ''', (min_score, self.owner_id, date_from, limit))
        return self.cursor.fetchall()

    def get_senders_since(self, min_score: int, date_from: str, limit: int = None):
        """
        Самые активные участники с даты date_from: (имя, id, сообщений, важных, админ ли)
        """
        limit = config.TOP_LIMIT if limit is None else limit
        self.cursor.execute(f'''
            SELECT sender, sender_id, COUNT(*) AS total, SUM(score >= ?), MAX(is_admin)
            FROM messages
            WHERE owner_id = ? AND is_mine = 0 AND {DAY_SQL} >= ?
            GROUP BY sender_id
            ORDER BY total DESC
            LIMIT ?;
        ''', (min_score, self.owner_id, date_from, limit))
        return self.cursor.fetchall()

    def get_hours_since(self, date_from: str):
        """
        Сообщений по часам суток с даты date_from: (час, количество)
        """
        self.cursor.execute(f'''
            SELECT CAST(substr(date, 12, 2) AS INTEGER) AS hour, COUNT(*)
            FROM messages
            WHERE owner_id = ? AND {DAY_SQL} >= ?
            GROUP BY hour
            ORDER BY hour;
        ''', (self.owner_id, date_from))
        return self.cursor.fetchall()

    def close(self):
        """
        Закрытие соединения
        """
        self.cursor.close()
        self.conn.close()
