"""
Интеграция с Telegram Bot API (ДЗ №3): отправка дайджеста вкладки «Визуализация» в чат.

Процесс из трёх шагов:
  1. резервируем запись в журнале report_log (ключ отчёта = аккаунт + последний день + период);
  2. вызываем sendPhoto (график + подпись с ключевыми цифрами);
  3. записываем в журнал итог: sent + message_id или failed + причина.

Повтор: если отчёт с таким ключом уже отправлен, второй вызов ничего не шлёт и возвращает duplicate.
Ошибка: статус failed и причина сохраняются в журнале, повторный вызов пробует отправить снова.
Сторонних библиотек нет (urllib из стандартной библиотеки). Токен берётся из config.TELEGRAM_BOT_TOKEN.
"""
import json
import logging
import os
import sqlite3
import time
import urllib.error
import urllib.request
import uuid
from contextlib import closing
from datetime import datetime, timedelta
from http.client import HTTPException

from core import config

API_URL = "https://api.telegram.org/bot{token}/{method}"
STUCK_AFTER = timedelta(minutes=2)  # «sending» дольше этого считаем зависшим (программу закрыли посреди отправки)

DDL = """
CREATE TABLE IF NOT EXISTS report_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    owner_id INTEGER NOT NULL,
    report_key TEXT NOT NULL,
    status TEXT NOT NULL,
    attempts INTEGER NOT NULL DEFAULT 0,
    telegram_message_id INTEGER,
    error TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE (owner_id, report_key)
);
"""


class TelegramError(Exception):
    """Понятная пользователю причина, почему сообщение не ушло."""


def configured() -> bool:
    return bool(config.TELEGRAM_BOT_TOKEN and config.TELEGRAM_CHAT_ID)


def _logger() -> logging.Logger:
    logger = logging.getLogger("tg_radar.report")
    if not logger.handlers:
        os.makedirs(config.REPORT_LOG_DIR, exist_ok=True)
        handler = logging.FileHandler(os.path.join(config.REPORT_LOG_DIR, "telegram_reports.log"),
                                      encoding="utf-8")
        handler.setFormatter(logging.Formatter("%(asctime)s %(message)s"))
        logger.addHandler(handler)
        logger.setLevel(logging.INFO)
        logger.propagate = False
    return logger


def _now() -> str:
    return datetime.now().strftime(config.DATETIME_FORMAT)


def _scrub(text: str) -> str:
    token = config.TELEGRAM_BOT_TOKEN
    return text.replace(token, "***") if token else text


def _explain(code: int, description: str) -> str:
    if code == 401:
        return "Неверный токен бота (401). Проверьте TG_BOT_TOKEN."
    if code == 400 and "chat not found" in description.lower():
        return "Чат не найден (400). Проверьте TG_REPORT_CHAT_ID и напишите боту /start."
    if code == 403:
        return "Бот не может писать в этот чат (403). Добавьте бота в чат или нажмите Start."
    if code == 429:
        return "Telegram просит подождать (429). Повторите позже."
    return f"Telegram ответил ошибкой {code}: {_scrub(description)}"


def _multipart(fields: dict, file_field: str, filename: str, content: bytes):
    boundary = uuid.uuid4().hex
    parts = []
    for key, value in fields.items():
        parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="{key}"\r\n\r\n{value}\r\n'.encode())
    parts.append((f'--{boundary}\r\nContent-Disposition: form-data; name="{file_field}"; filename="{filename}"\r\n'
                  f'Content-Type: image/png\r\n\r\n').encode() + content + b"\r\n")
    parts.append(f"--{boundary}--\r\n".encode())
    return b"".join(parts), f"multipart/form-data; boundary={boundary}"


def _call(method: str, body: bytes, content_type: str, attempts: int = 3, opener=urllib.request.urlopen):
    """
    Один вызов Bot API. Сеть, 429 и 5xx повторяем с паузой, остальные 4xx — сразу ошибка
    """
    url = API_URL.format(token=config.TELEGRAM_BOT_TOKEN, method=method)
    problem = ""
    for attempt in range(1, attempts + 1):
        try:
            request = urllib.request.Request(url, data=body, headers={"Content-Type": content_type})
            with opener(request, timeout=20) as response:
                payload = json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as error:
            try:
                payload = json.loads(error.read().decode("utf-8"))
            except (ValueError, OSError, HTTPException, RecursionError):
                payload = {}
            if not isinstance(payload, dict):
                payload = {}
            description = str(payload.get("description", error.reason))
            if error.code == 429 or error.code >= 500:
                problem = _explain(error.code, description)
                params = payload.get("parameters")
                wait = params.get("retry_after") if isinstance(params, dict) else None
                if type(wait) is not int or wait < 0:
                    wait = attempt
                if attempt < attempts:
                    time.sleep(min(wait, 10))
                continue
            raise TelegramError(_explain(error.code, description)) from None
        except (ValueError, RecursionError):
            raise TelegramError("Некорректный запрос или ответ Telegram. Проверьте настройки бота и чат.") from None
        except (urllib.error.URLError, TimeoutError, OSError, HTTPException) as error:
            problem = f"Нет связи с Telegram: {_scrub(str(error))}"
            if attempt < attempts:
                time.sleep(attempt)
            continue
        if not isinstance(payload, dict) or type(payload.get("ok")) is not bool:
            raise TelegramError("Некорректный ответ Telegram. Проверьте доставку в чате.")
        if payload["ok"]:
            if not isinstance(payload.get("result"), dict):
                raise TelegramError("Telegram не подтвердил отправку. Проверьте доставку в чате.")
            return payload["result"]
        raise TelegramError(_explain(payload.get("error_code", 0), str(payload.get("description", "неизвестная ошибка"))))
    raise TelegramError(problem or "Telegram не ответил.")


def send_photo(png: bytes, caption: str) -> int:
    """
    Отправляет картинку с подписью в TELEGRAM_CHAT_ID, возвращает message_id отправленного сообщения
    """
    if not configured():
        raise TelegramError("Не заданы TG_BOT_TOKEN и TG_REPORT_CHAT_ID. Смотрите инструкцию в README.")
    body, content_type = _multipart({"chat_id": config.TELEGRAM_CHAT_ID, "caption": caption[:1000]},
                                    "photo", "tg_radar_report.png", png)
    message_id = _call("sendPhoto", body, content_type).get("message_id")
    if type(message_id) is not int or message_id <= 0:
        raise TelegramError("Telegram не вернул номер сообщения. Проверьте доставку в чате.")
    return message_id


def deliver(db_path: str, owner_id: int, report_key: str, png: bytes, caption: str, sender=None) -> dict:
    """
    Шаги 1–3 процесса. Возвращает {"status": sent | duplicate | busy | failed, "message_id", "error", "attempts"}
    """
    sender = sender or send_photo
    log = _logger()
    now = _now()
    stuck = (datetime.now() - STUCK_AFTER).strftime(config.DATETIME_FORMAT)
    with closing(sqlite3.connect(db_path, timeout=10)) as conn:
        conn.row_factory = sqlite3.Row
        conn.execute(DDL)
        conn.execute("INSERT OR IGNORE INTO report_log (owner_id, report_key, status, created_at, updated_at) "
                     "VALUES (?, ?, 'new', ?, ?)", (owner_id, report_key, now, now))
        claimed = conn.execute(
            "UPDATE report_log SET status = 'sending', attempts = attempts + 1, updated_at = ? "
            "WHERE owner_id = ? AND report_key = ? "
            "AND (status IN ('new', 'failed') OR (status = 'sending' AND updated_at < ?))",
            (now, owner_id, report_key, stuck)).rowcount
        conn.commit()
        row = conn.execute("SELECT * FROM report_log WHERE owner_id = ? AND report_key = ?",
                           (owner_id, report_key)).fetchone()
        if not claimed:
            status = "duplicate" if row["status"] == "sent" else "busy"
            log.info("key=%s owner=%s status=%s message_id=%s", report_key, owner_id, status,
                     row["telegram_message_id"])
            return {"status": status, "message_id": row["telegram_message_id"], "error": None,
                    "attempts": row["attempts"]}
        try:
            message_id = sender(png, caption)
        except TelegramError as error:
            reason = _scrub(str(error))
            conn.execute("UPDATE report_log SET status = 'failed', error = ?, updated_at = ? "
                         "WHERE owner_id = ? AND report_key = ?", (reason, _now(), owner_id, report_key))
            conn.commit()
            log.info("key=%s owner=%s status=failed attempt=%s error=%s", report_key, owner_id,
                     row["attempts"], reason)
            return {"status": "failed", "message_id": None, "error": reason, "attempts": row["attempts"]}
        conn.execute("UPDATE report_log SET status = 'sent', telegram_message_id = ?, error = NULL, updated_at = ? "
                     "WHERE owner_id = ? AND report_key = ?", (message_id, _now(), owner_id, report_key))
        conn.commit()
        log.info("key=%s owner=%s status=sent attempt=%s message_id=%s", report_key, owner_id,
                 row["attempts"], message_id)
        return {"status": "sent", "message_id": message_id, "error": None, "attempts": row["attempts"]}


def history(db_path: str, owner_id: int, limit: int = 5) -> list[dict]:
    """
    Последние отправки аккаунта для блока «Журнал отправок»
    """
    with closing(sqlite3.connect(db_path, timeout=10)) as conn:
        conn.row_factory = sqlite3.Row
        conn.execute(DDL)
        rows = conn.execute("SELECT report_key, status, attempts, telegram_message_id, error, updated_at "
                            "FROM report_log WHERE owner_id = ? ORDER BY updated_at DESC, id DESC LIMIT ?",
                            (owner_id, limit)).fetchall()
    return [dict(row) for row in rows]
