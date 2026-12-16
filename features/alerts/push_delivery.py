"""Web Push для личных дедлайнов. Текст переписки не покидает TG Radar."""
import base64
import hashlib
import json
import re
import secrets
from datetime import datetime, timedelta

from cryptography.hazmat.primitives.asymmetric import ec
from pywebpush import WebPushException, webpush
import requests

from core import config
from core.app_db import Users


# Проверяем весь адрес, включая путь. Сервер не должен отправлять запросы
# на произвольный URL из формы подписки, даже через HTTP-редирект.
_PROVIDERS = (
    r"https://fcm\.googleapis\.com/(?:fcm/send|wp)/[A-Za-z0-9_:-]{16,2048}",
    r"https://updates\.push\.services\.mozilla\.com/wpush/v[12]/[A-Za-z0-9_-]{16,2048}={0,2}",
    r"https://web\.push\.apple\.com/[A-Za-z0-9_-]{16,2048}={0,2}",
    r"https://[a-z0-9][a-z0-9-]{0,62}\.notify\.windows\.com/w/\?token=(?:[A-Za-z0-9_+=./~-]|%[0-9A-Fa-f]{2}){16,3072}",
)
_WINDOW = timedelta(minutes=10)


def _connect(db_path):
    return Users(db_path, initialize=False).connect()


def _check_endpoint(endpoint):
    if not isinstance(endpoint, str) or not any(re.fullmatch(p, endpoint) for p in _PROVIDERS):
        raise ValueError("Сервис уведомлений этого браузера не поддерживается.")


def _key(value, size):
    if not isinstance(value, str) or not re.fullmatch(r"[a-zA-Z0-9_-]{1,87}", value):
        raise ValueError("Неверный формат ключа подписки.")
    raw = base64.urlsafe_b64decode(value + "==")
    if len(raw) != size or base64.urlsafe_b64encode(raw).rstrip(b"=").decode() != value:
        raise ValueError("Неверный ключ подписки.")
    return raw


class _PushSession(requests.Session):
    def post(self, url, **kwargs):
        _check_endpoint(url)
        kwargs["allow_redirects"] = False
        return super().post(url, **kwargs)


def initialize(db_path):
    with _connect(db_path) as db:
        db.executescript("""
            CREATE TABLE IF NOT EXISTS push_devices (
                device TEXT PRIMARY KEY NOT NULL,
                session_hash TEXT NOT NULL REFERENCES sessions(token_hash) ON DELETE CASCADE,
                endpoint TEXT NOT NULL, p256dh TEXT NOT NULL, auth TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS push_session ON push_devices(session_hash);
            CREATE TABLE IF NOT EXISTS push_deliveries (
                revision TEXT NOT NULL, device TEXT NOT NULL, created INTEGER NOT NULL,
                retry_at INTEGER, PRIMARY KEY (revision, device)
            );
        """)
        db.execute("DELETE FROM push_deliveries WHERE created < ?", (int(datetime.now().timestamp()) - 86400,))


def _device(endpoint):
    # В журнале остаётся только отпечаток, в том числе после отключения устройства.
    return hashlib.sha256(endpoint.encode()).hexdigest()


def subscribe(db_path, session_hash, subscription):
    if (not isinstance(session_hash, str) or not isinstance(subscription, dict)
            or not isinstance(subscription.get("keys"), dict)):
        raise ValueError("Некорректная подписка.")
    endpoint = subscription.get("endpoint")
    _check_endpoint(endpoint)
    keys = subscription["keys"]
    point = _key(keys.get("p256dh"), 65)
    ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), point)
    _key(keys.get("auth"), 16)
    with _connect(db_path) as db:
        result = db.execute("""
            INSERT INTO push_devices (device, session_hash, endpoint, p256dh, auth)
            SELECT ?, token_hash, ?, ?, ? FROM sessions
            WHERE token_hash = ? AND expires_at > ?
            ON CONFLICT(device) DO UPDATE SET session_hash = excluded.session_hash,
                p256dh = excluded.p256dh, auth = excluded.auth
        """, (_device(endpoint), endpoint, keys["p256dh"], keys["auth"], session_hash, int(datetime.now().timestamp())))
        if not result.rowcount:
            raise ValueError("Сессия истекла. Войдите в TG Radar заново.")


def unsubscribe_device(db_path, endpoint, auth):
    _check_endpoint(endpoint)
    _key(auth, 16)
    device = _device(endpoint)
    with _connect(db_path) as db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute("SELECT auth FROM push_devices WHERE device = ?", (device,)).fetchone()
        if row and secrets.compare_digest(auth, row["auth"]):
            db.execute("DELETE FROM push_devices WHERE device = ?", (device,))
            return True
        return False


def count_devices(db_path, user_id):
    with _connect(db_path) as db:
        return db.execute("""
            SELECT count(*) FROM push_devices p JOIN sessions s ON p.session_hash = s.token_hash
            WHERE s.user_id = ? AND s.expires_at > ?
        """, (user_id, int(datetime.now().timestamp()))).fetchone()[0]


def _claim(db):
    # Перед каждой отправкой заново проверяем пользователя, срок и отмену.
    # Фиксируем попытку до сетевого запроса. Перезапуск сам по себе её не повторит.
    with db:
        db.execute("BEGIN IMMEDIATE")
        now = datetime.now().replace(microsecond=0)
        epoch = int(now.timestamp())
        row = db.execute("""
            SELECT d.id, d.push_id, d.date, d.remind_at, s.expires_at, p.*
            FROM deadlines d
            JOIN messages m ON d.message_ref = m.id
            JOIN sessions s ON s.user_id = m.owner_id
            JOIN push_devices p ON p.session_hash = s.token_hash
            LEFT JOIN push_deliveries sent ON sent.device = p.device AND sent.revision = d.push_id
            WHERE d.push_id IS NOT NULL AND d.is_done = 0 AND d.date > ?
              AND d.remind_at BETWEEN ? AND ? AND s.expires_at > ?
              AND (sent.device IS NULL OR sent.retry_at <= ?)
            ORDER BY d.remind_at, d.id LIMIT 1
        """, (now.strftime(config.DEADLINE_FORMAT), (now - _WINDOW).strftime(config.DATETIME_FORMAT),
              now.strftime(config.DATETIME_FORMAT), epoch, epoch)).fetchone()
        if row is None:
            return None
        db.execute("""
            INSERT OR REPLACE INTO push_deliveries (revision, device, created) VALUES (?, ?, ?)
        """, (row["push_id"], row["device"], epoch))
        stop = min(datetime.strptime(row["date"], config.DEADLINE_FORMAT),
                   datetime.strptime(row["remind_at"], config.DATETIME_FORMAT) + _WINDOW)
        return row, min(int((stop - now).total_seconds()), row["expires_at"] - epoch)


def confirm_phone(subscription, private_key_path, subject):
    """Проверяем только что привязанный телефон. Ответ службы ещё не означает показ баннера."""
    _check_endpoint(subscription["endpoint"])
    with _PushSession() as http:
        try:
            response = webpush(
                subscription_info=subscription, data=json.dumps({"kind": "test"}),
                vapid_private_key=str(private_key_path), vapid_claims={"sub": subject},
                ttl=90, timeout=5, requests_session=http,
            )
        except (WebPushException, requests.RequestException):
            return False
    return 200 <= response.status_code < 300


def dispatch_due(db_path, private_key_path, subject):
    """Вызов из серверного таймера. Сеть не блокирует запись в SQLite."""
    with _connect(db_path) as db, _PushSession() as http:
        for _ in range(32):
            delivery = _claim(db)
            if delivery is None:
                break
            row, ttl = delivery
            try:
                response = webpush(
                    subscription_info={"endpoint": row["endpoint"],
                                       "keys": {"p256dh": row["p256dh"], "auth": row["auth"]}},
                    data=json.dumps({"id": row["id"], "revision": row["push_id"]}),
                    vapid_private_key=str(private_key_path), vapid_claims={"sub": subject},
                    headers={"Topic": row["push_id"]}, ttl=ttl, timeout=5, requests_session=http,
                )
                status = response.status_code
            except (WebPushException, requests.RequestException) as error:
                # Полный текст ошибки может содержать приватный адрес подписки.
                status = getattr(error.response, "status_code", None)
            if status in (404, 410):
                with db:
                    db.execute("DELETE FROM push_devices WHERE device = ? AND session_hash = ? AND auth = ?",
                               (row["device"], row["session_hash"], row["auth"]))
            elif status is None or status in (408, 429) or status >= 500:
                with db:
                    retry = int(datetime.now().timestamp()) + (60 if status == 429 else 30)
                    db.execute("UPDATE push_deliveries SET retry_at = ? WHERE revision = ? AND device = ?",
                               (retry, row["push_id"], row["device"]))
