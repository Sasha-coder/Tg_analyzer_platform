import hashlib
import hmac
import os
import secrets
import sqlite3
import time
from datetime import datetime

from core import config

PBKDF2_ROUNDS = 200_000
MIN_PASSWORD_LENGTH = 6
SESSION_SECONDS = 30 * 24 * 60 * 60


class Users:
    """
    Пользователи веб-интерфейса. Хранятся в том же файле SQLite, но в отдельной таблице users,
    поэтому класс Telegram_DB и таблицы messages/deadlines не затрагиваются
    """

    def __init__(self, db_path: str = None, *, initialize: bool = True):
        self.db_path = db_path or config.DB_PATH
        if initialize:
            self.initialize()

    def initialize(self):
        with self.connect() as conn:
            conn.execute('''
                CREATE TABLE IF NOT EXISTS users (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    login TEXT UNIQUE NOT NULL,
                    display_name TEXT,
                    password_hash TEXT NOT NULL,
                    salt TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    api_id TEXT,
                    api_hash TEXT
                );
            ''')
            conn.execute('''
                CREATE TABLE IF NOT EXISTS sessions (
                    token_hash TEXT PRIMARY KEY NOT NULL,
                    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                    expires_at INTEGER NOT NULL
                );
            ''')

    def connect(self):
        """
        Новое соединение на каждую операцию: обработчики Flet работают в разных потоках
        """
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        return closing_connection(conn)

    @staticmethod
    def hash_password(password: str, salt: bytes) -> str:
        return hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, PBKDF2_ROUNDS).hex()

    def register(self, login: str, password: str, display_name: str = "") -> tuple[dict | None, str]:
        """
        Возвращает (пользователь, "") или (None, текст ошибки)
        """
        login = login.strip().lower()
        if len(login) < 3:
            return None, "Логин должен быть не короче 3 символов"
        if len(password) < MIN_PASSWORD_LENGTH:
            return None, f"Пароль должен быть не короче {MIN_PASSWORD_LENGTH} символов"
        salt = os.urandom(16)
        try:
            with self.connect() as conn:
                conn.execute(
                    "INSERT INTO users (login, display_name, password_hash, salt, created_at) VALUES (?, ?, ?, ?, ?);",
                    (login, display_name.strip() or login, self.hash_password(password, salt), salt.hex(),
                     datetime.now().strftime(config.DATETIME_FORMAT)))
        except sqlite3.IntegrityError:
            return None, "Такой логин уже занят"
        return self.authenticate(login, password)[0], ""

    def authenticate(self, login: str, password: str) -> tuple[dict | None, str]:
        with self.connect() as conn:
            row = conn.execute("SELECT * FROM users WHERE login = ?;", (login.strip().lower(),)).fetchone()
        if row is None or not hmac.compare_digest(
                row["password_hash"], self.hash_password(password, bytes.fromhex(row["salt"]))):
            return None, "Неверный логин или пароль"
        return dict(row), ""

    @staticmethod
    def session_hash(token: str) -> str:
        return hashlib.sha256(token.encode("utf-8")).hexdigest()

    def create_session(self, user: dict) -> str | None:
        token = secrets.token_urlsafe(32)
        now = int(time.time())
        with self.connect() as conn:
            conn.execute("DELETE FROM sessions WHERE expires_at <= ?;", (now,))
            result = conn.execute('''
                INSERT INTO sessions (token_hash, user_id, expires_at)
                SELECT ?, id, ? FROM users WHERE id = ? AND password_hash = ?;
            ''', (self.session_hash(token), now + SESSION_SECONDS, user["id"], user["password_hash"]))
        return token if result.rowcount == 1 else None

    def get_session(self, token: str) -> dict | None:
        if not isinstance(token, str) or len(token) != 43 or not token.isascii():
            return None
        with self.connect() as conn:
            row = conn.execute('''
                SELECT u.id, u.login, u.display_name, u.created_at, u.api_id, u.api_hash
                FROM sessions s JOIN users u ON u.id = s.user_id
                WHERE s.token_hash = ? AND s.expires_at > ?;
            ''', (self.session_hash(token), int(time.time()))).fetchone()
        return dict(row) if row else None

    def revoke_session(self, token: str):
        with self.connect() as conn:
            conn.execute("DELETE FROM sessions WHERE token_hash = ?;", (self.session_hash(token),))

    def save_api(self, user_id: int, api_id: str, api_hash: str):
        with self.connect() as conn:
            conn.execute("UPDATE users SET api_id = ?, api_hash = ? WHERE id = ?;",
                         (api_id.strip() or None, api_hash.strip() or None, user_id))

    def change_password(self, user: dict, token: str, old: str, new: str) -> str:
        """
        Возвращает "" при успехе или текст ошибки
        """
        verified, _ = self.authenticate(user["login"], old)
        if verified is None:
            return "Текущий пароль указан неверно"
        if len(new) < MIN_PASSWORD_LENGTH:
            return f"Новый пароль должен быть не короче {MIN_PASSWORD_LENGTH} символов"
        salt = os.urandom(16)
        with self.connect() as conn:
            result = conn.execute('''
                UPDATE users SET password_hash = ?, salt = ? WHERE id = ? AND password_hash = ?;
            ''', (self.hash_password(new, salt), salt.hex(), user["id"], verified["password_hash"]))
            if result.rowcount != 1:
                return "Пароль уже изменился. Повторите операцию с текущим паролем."
            conn.execute("DELETE FROM sessions WHERE user_id = ? AND token_hash <> ?;",
                         (user["id"], self.session_hash(token)))
        return ""


class closing_connection:
    """
    Контекст: commit при успехе, rollback при ошибке и в любом случае close
    (штатный `with sqlite3.connect()` соединение не закрывает)
    """

    def __init__(self, conn):
        self.conn = conn

    def __enter__(self):
        return self.conn

    def __exit__(self, exc_type, exc, tb):
        try:
            self.conn.rollback() if exc_type else self.conn.commit()
        finally:
            self.conn.close()
        return False
