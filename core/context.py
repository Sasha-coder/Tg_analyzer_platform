from functools import lru_cache

from core import config
from core.app_db import Users
from core.database import Telegram_DB
from main import RadarError
from features.radar.radar_service import RadarService

users = Users(config.DB_PATH, initialize=False)
UPLOAD_DIR = "uploads"
SESSION_KEY = "tg_radar_session"


class SessionExpired(Exception):
    """Сессия истекла или была завершена."""


@lru_cache(maxsize=1)
def prepare_database():
    users.initialize()
    db = Telegram_DB(users.db_path)
    try:
        db.initialize()
    finally:
        db.close()


class Account:
    """Привязывает действия открытого экрана к сессии, создавшей этот экран."""

    def __init__(self, token: str):
        self.token = token

    def user(self) -> dict:
        user = users.get_session(self.token)
        if user is None:
            raise SessionExpired()
        return user

    def radar(self) -> RadarService:
        return RadarService(self.user()["id"], users.db_path)

    def logout(self, page):
        users.revoke_session(self.token)
        if page.session.get(SESSION_KEY) == self.token:
            forget_session(page)


def start_session(page, user: dict):
    token = users.create_session(user)
    if token is None:
        raise RadarError("Данные аккаунта изменились. Войдите ещё раз.")
    page.client_storage.set(SESSION_KEY, token)
    page.session.set(SESSION_KEY, token)


def restore_account(page) -> Account | None:
    token = page.session.get(SESSION_KEY)
    if token is None:
        token = page.client_storage.get(SESSION_KEY)
        if not token:
            return None
        page.session.set(SESSION_KEY, token)
    return Account(token)


def forget_session(page):
    page.session.remove(SESSION_KEY)
    page.client_storage.remove(SESSION_KEY)
