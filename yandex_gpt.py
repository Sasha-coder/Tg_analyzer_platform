"""Персональные настройки и единый клиент YandexGPT для TG Radar."""
import json
import os
import re
import sqlite3
from contextlib import closing, contextmanager
from pathlib import Path
from threading import Lock

import requests
from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

URL = "https://ai.api.cloud.yandex.net/foundationModels/v1/completion"
SETTINGS = Path.home() / ".tg-radar" / "yandex.json"
KEY_FILE = SETTINGS.with_name("profile-keys.bin")
_key_lock = Lock()


class AnalysisError(Exception):
    """Сообщение для интерфейса без данных запроса и содержимого ответа."""


def validate(key, folder):
    if not isinstance(folder, str) or not re.fullmatch(r"[a-zA-Z0-9_-]{6,64}", folder.strip()):
        raise AnalysisError("Укажите идентификатор каталога Yandex Cloud (Folder ID) без пробелов.")
    if not isinstance(key, str) or not key.strip():
        raise AnalysisError("Введите секретное значение API-ключа (Secret).")
    key = key.strip()
    if re.fullmatch(r"aje[a-z0-9]{17}", key) or not re.fullmatch(r"[!-~]{20,512}", key):
        raise AnalysisError("Проверьте Secret. Вставьте секрет без префикса Api-Key, а не ID ключа.")
    return key, folder.strip()


def server_credentials():
    key, folder = os.getenv("YANDEX_API_KEY"), os.getenv("YANDEX_FOLDER_ID")
    if not (key or folder):
        try:
            settings = json.loads(SETTINGS.read_text(encoding="utf-8-sig"))
            key, folder = settings["api_key"], settings["folder_id"]
        except FileNotFoundError:
            raise AnalysisError("Подключите YandexGPT в разделе «Профиль».") from None
        except (OSError, ValueError, TypeError, KeyError):
            raise AnalysisError("Не удалось прочитать настройки сервера. Подключите YandexGPT в профиле.") from None
    try:
        return validate(key, folder)
    except AnalysisError:
        raise AnalysisError("Проверьте настройки YandexGPT на сервере или добавьте личный ключ в профиле.") from None


@contextmanager
def _store(radar):
    try:
        with closing(sqlite3.connect(radar.db_path)) as db, db:
            db.execute("PRAGMA foreign_keys=ON")
            db.execute("""CREATE TABLE IF NOT EXISTS yandex_connections(
                owner_id INTEGER PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
                folder TEXT NOT NULL, encrypted_key BLOB NOT NULL)""")
            yield db
    except sqlite3.Error:
        raise AnalysisError("Не удалось открыть или изменить настройки YandexGPT. Проверьте доступ к базе и повторите.") from None


def _cipher(create=False):
    try:
        with _key_lock:
            if create:
                KEY_FILE.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
                try:
                    fd = os.open(KEY_FILE, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
                except FileExistsError:
                    pass
                else:
                    with os.fdopen(fd, "wb") as stream:
                        stream.write(AESGCM.generate_key(bit_length=256))
            return AESGCM(KEY_FILE.read_bytes())
    except (OSError, ValueError):
        raise AnalysisError("Недоступен ключ шифрования сервера. Проверьте права на ~/.tg-radar и файл profile-keys.bin.") from None


def _binding(radar, folder):
    return f"YandexGPT:{radar.owner_id}:{folder}".encode()


def personal_folder(radar):
    with _store(radar) as db:
        row = db.execute("SELECT folder FROM yandex_connections WHERE owner_id=?", (radar.owner_id,)).fetchone()
    return row[0] if row else None


def save(radar, key, folder):
    key, folder = validate(key, folder)
    nonce = os.urandom(12)
    encrypted = nonce + _cipher(create=True).encrypt(nonce, key.encode(), _binding(radar, folder))
    with _store(radar) as db:
        db.execute("""INSERT INTO yandex_connections(owner_id,folder,encrypted_key) VALUES(?,?,?)
            ON CONFLICT(owner_id) DO UPDATE SET folder=excluded.folder, encrypted_key=excluded.encrypted_key""",
                   (radar.owner_id, folder, encrypted))


def remove(radar):
    with _store(radar) as db:
        db.execute("DELETE FROM yandex_connections WHERE owner_id=?", (radar.owner_id,))


def credentials(radar=None):
    if radar is not None:
        with _store(radar) as db:
            row = db.execute("SELECT folder, encrypted_key FROM yandex_connections WHERE owner_id=?",
                             (radar.owner_id,)).fetchone()
        if row:
            folder, blob = row
            try:
                key = _cipher().decrypt(blob[:12], blob[12:], _binding(radar, folder)).decode()
                return validate(key, folder)
            except (InvalidTag, TypeError, ValueError):
                raise AnalysisError("Не удалось расшифровать личный ключ. Сохраните его заново в профиле.") from None
    return server_credentials()


def _http_error(code):
    errors = {
        400: "YandexGPT отклонил запрос. Проверьте Folder ID в профиле и уменьшите объём запроса.",
        401: "YandexGPT не принял API-ключ. Проверьте Secret в профиле и срок действия ключа.",
        402: "Проверьте баланс и статус платёжного аккаунта Yandex Cloud.",
        403: "Нет доступа к YandexGPT. Проверьте Folder ID и права сервисного аккаунта на каталог.",
        404: "Каталог или модель YandexGPT не найдены. Проверьте Folder ID в профиле.",
        408: "YandexGPT не успел обработать запрос. Повторите позже.",
        413: "Слишком много данных для YandexGPT. Сократите текст или выберите меньший период.",
        422: "YandexGPT не смог обработать данные. Сократите или переформулируйте запрос.",
        429: "Достигнут лимит запросов YandexGPT. Подождите и проверьте квоты Yandex Cloud.",
    }
    if 500 <= code < 600:
        return f"YandexGPT временно недоступен (HTTP {code}). Повторите позже."
    return errors.get(code, f"YandexGPT отклонил запрос (HTTP {code}). Проверьте подключение в профиле.")


def generate(prompt, content, *, radar=None, connection=None):
    key, folder = connection if connection is not None else credentials(radar)
    payload = {
        "modelUri": f"gpt://{folder}/yandexgpt/latest",
        "completionOptions": {"temperature": 0.1, "maxTokens": "3500"},
        "jsonObject": True,
        "messages": [{"role": "system", "text": prompt},
                     {"role": "user", "text": json.dumps(content, ensure_ascii=False)}],
    }
    try:
        response = requests.post(URL, json=payload, timeout=(6, 65), allow_redirects=False,
                                 headers={"Authorization": "Api-Key " + key, "x-data-logging-enabled": "false"})
    except requests.exceptions.SSLError:
        raise AnalysisError("Не удалось проверить сертификат YandexGPT. Проверьте системное время и сертификаты.") from None
    except requests.Timeout:
        raise AnalysisError("Истекло время ожидания YandexGPT. Повторите запрос позже.") from None
    except requests.ConnectionError:
        raise AnalysisError("Нет подключения к YandexGPT. Проверьте интернет и настройки прокси.") from None
    except (requests.RequestException, ValueError, OSError):
        raise AnalysisError("Ошибка отправки запроса в YandexGPT. Проверьте подключение и повторите.") from None

    if response.status_code != 200:
        raise AnalysisError(_http_error(response.status_code))
    try:
        alternative = response.json()["result"]["alternatives"][0]
        status = alternative.get("status")
        if status == "ALTERNATIVE_STATUS_CONTENT_FILTER":
            raise AnalysisError("YandexGPT остановил ответ из-за фильтра содержимого. Измените запрос или выберите другой период.")
        if status in ("ALTERNATIVE_STATUS_TRUNCATED_FINAL", "ALTERNATIVE_STATUS_PARTIAL"):
            raise AnalysisError("YandexGPT не завершил ответ. Сократите запрос или выберите меньший период.")
        if status not in (None, "ALTERNATIVE_STATUS_FINAL"):
            raise AnalysisError("YandexGPT не вернул готовый ответ. Повторите запрос.")
        data = json.loads(alternative["message"]["text"])
        if not isinstance(data["summary"], str) or not data["summary"].strip():
            raise ValueError
        return data
    except (ValueError, KeyError, IndexError, TypeError, AttributeError, RecursionError):
        raise AnalysisError("YandexGPT вернул пустой или некорректный ответ. Повторите запрос.") from None


def check(connection):
    generate('Ответь только JSON с полем summary и значением OK.', "Проверка подключения",
             connection=connection)
