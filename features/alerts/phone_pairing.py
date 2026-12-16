"""Подключение через HTTPS без публикации локального сервера TG Radar."""
import base64
import hashlib
import json
import re
import secrets
from time import monotonic

from cryptography.hazmat.primitives.ciphers.aead import AESGCM
import requests

from core import context
from features.alerts import push_delivery

SITE = "https://tg-radar-practicum.dear-bream-7338.chatgpt.site"
PHONE_URL = SITE + "/phone/"
_ALPHABET = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"


def _sha(value):
    return hashlib.sha256(value.encode("ascii"))


def _post(action, **payload):
    # Не передаём ключ опроса по редиректу или в URL.
    with requests.post(SITE + "/api/pair/" + action, json=payload, timeout=6,
                       allow_redirects=False, stream=True) as response:
        if response.status_code in (404, 410):
            raise TimeoutError
        if response.status_code not in (200, 201):
            raise requests.RequestException
        data = bytearray()
        for chunk in response.iter_content(8192):
            if len(data) + len(chunk) > 8192:
                raise ValueError
            data.extend(chunk)
        result = json.loads(data)
        if not isinstance(result, dict):
            raise ValueError
        return result


class PhonePairing:
    """Код знает только пара устройств. Серверу доступна зашифрованная подписка."""
    def __init__(self, link, account):
        account.user()
        self.link = link
        self.account = account
        self.session = context.users.session_hash(account.token)
        self.code = "".join(secrets.choice(_ALPHABET) for _ in range(16))
        self.id = _sha("id:" + self.code).hexdigest()
        self.secret = secrets.token_hex(32)
        self.expires = monotonic() + 300
        with link.lock:
            link.phone_ids[self.session] = self.id

    def close(self):
        with self.link.lock:
            if self.link.phone_ids.get(self.session) == self.id:
                del self.link.phone_ids[self.session]

    def _check(self, consume=False):
        self.account.user()
        with self.link.lock:
            if self.link.phone_ids.get(self.session) != self.id or monotonic() >= self.expires:
                raise TimeoutError
            if consume:
                del self.link.phone_ids[self.session]

    def start(self):
        self._check()
        result = _post("start", id=self.id, publicKey=self.link.public_key,
                       secretHash=_sha(self.secret).hexdigest())
        if result.get("ok") is not True:
            raise ValueError
        self._check()

    def poll(self):
        """None — ждём телефон, True/False — результат отправки пробного уведомления."""
        self._check()
        box = _post("poll", id=self.id, secret=self.secret)["box"]
        if box is None:
            return None
        self._check(consume=True)
        if not isinstance(box, str) or not re.fullmatch(r"[a-zA-Z0-9_-]{38,8192}", box):
            raise ValueError
        raw = base64.urlsafe_b64decode(box + "==")
        cipher = AESGCM(_sha("key:" + self.code).digest())
        subscription = json.loads(cipher.decrypt(raw[:12], raw[12:], self.id.encode("ascii")))
        # Повторно проверяем сессию в той же транзакции, что и запись устройства.
        push_delivery.subscribe(self.link.db_path, self.session, subscription)
        return push_delivery.confirm_phone(subscription, str(self.link.key_path), self.link.subject)
