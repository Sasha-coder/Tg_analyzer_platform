"""One FastAPI worker serves the existing Flet app, a device page and the dispatch loop."""
import asyncio
import base64
import logging
import os
import re
import secrets
from collections import deque
from pathlib import Path
from threading import Lock
from time import monotonic
from urllib.parse import urlsplit

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec
from fastapi import HTTPException, Request
from fastapi.staticfiles import StaticFiles
from flet import fastapi as flet_api

from py_vapid import Vapid

from core import context
from features.alerts import push_delivery

ROOT = Path(__file__).resolve().parents[2]
active = None  # Disabled for desktop, native Mac and ordinary in-app use.


def load_key(path):
    """Persist the VAPID identity between starts, outside the web root."""
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    if not path.exists():
        key = ec.generate_private_key(ec.SECP256R1())
        pem = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                serialization.NoEncryption())
        with open(path, "xb", opener=lambda name, flags: os.open(name, flags, 0o600)) as output:
            output.write(pem)
    key = serialization.load_pem_private_key(path.read_bytes(), password=None)
    raw = key.public_key().public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


class DeviceLink:
    """One-use pairing codes. A device never receives the account's login token."""
    def __init__(self, origin, db_path, key_path):
        self.origin = origin.rstrip("/")
        url = urlsplit(self.origin)
        if (not url.hostname or url.username is not None or url.path or url.query or url.fragment
                or (url.scheme != "https" and not (url.scheme == "http" and url.hostname in ("localhost", "127.0.0.1")))):
            raise ValueError("Укажите адрес HTTPS без пути, например https://radar.example.org")
        self.db_path = db_path
        self.key_path = key_path
        self.public_key = load_key(key_path)
        self.subject = os.getenv("RADAR_CONTACT") or (
            "https://" + url.hostname if url.scheme == "https" else "https://github.com")
        self.codes = {}
        self.phone_ids = {}
        self.attempts = deque()
        self.lock = Lock()
        push_delivery.initialize(db_path)

    def issue(self, account):
        account.user()  # The issuing screen must still have a valid session.
        session = context.users.session_hash(account.token)
        with self.lock:
            now = monotonic()
            self.codes = {k: v for k, v in self.codes.items() if v[0] != session and v[1] > now}
            while True:
                code = f"{secrets.randbelow(10**10):010d}"
                if code not in self.codes:
                    self.codes[code] = (session, now + 300)
                    return code

    def redeem(self, code, subscription):
        with self.lock:
            now = monotonic()
            while self.attempts and self.attempts[0] <= now - 60:
                self.attempts.popleft()
            if len(self.attempts) >= 30:
                raise HTTPException(429)
            self.attempts.append(now)
            if not isinstance(code, str) or not re.fullmatch(r"[0-9]{10}", code):
                raise HTTPException(400)
            session, expires = self.codes.pop(code, (None, 0))
            if session is None or expires <= now:
                raise HTTPException(403)
        try:
            push_delivery.subscribe(self.db_path, session, subscription)
        except ValueError:
            raise HTTPException(400) from None

    def devices(self, account):
        return push_delivery.count_devices(self.db_path, account.user()["id"])


def create_app(main, origin, key_path=ROOT / ".radar-private" / "vapid.pem", *, run_queue=True):
    global active
    context.prepare_database()
    link = DeviceLink(origin, context.users.db_path, key_path)
    subject = link.subject
    # Validate VAPID configuration before accepting any reminders.
    Vapid.from_file(str(key_path)).sign({"aud": "https://web.push.apple.com", "sub": subject})
    active = link
    stop = asyncio.Event()
    queue = None

    async def dispatch():
        while not stop.is_set():
            try:
                await asyncio.to_thread(push_delivery.dispatch_due, link.db_path, str(key_path), subject)
            except Exception:
                # A failed request may include the private endpoint URL. Never log the exception body.
                logging.getLogger(__name__).warning("Очередь уведомлений недоступна. Повтор через 3 с.")
            try:
                await asyncio.wait_for(stop.wait(), 3)
            except asyncio.TimeoutError:
                pass

    async def startup():
        nonlocal queue
        if run_queue:
            queue = asyncio.create_task(dispatch())

    async def shutdown():
        global active
        stop.set()
        if queue:
            await queue
        active = None

    server = flet_api.FastAPI(on_startup=[startup], on_shutdown=[shutdown], openapi_url=None)

    @server.middleware("http")
    async def privacy(request, call_next):
        response = await call_next(request)
        if request.url.path.startswith("/notify/"):
            response.headers["Cache-Control"] = "no-store"
            response.headers["Referrer-Policy"] = "no-referrer"
            response.headers["X-Content-Type-Options"] = "nosniff"
            response.headers["Content-Security-Policy"] = (
                "default-src 'self'; frame-ancestors 'none'; base-uri 'none'; object-src 'none'")
        return response

    @server.get("/notify/key")
    def key():
        return {"publicKey": link.public_key, "origin": link.origin}

    async def payload(request):
        if request.headers.get("origin") != link.origin:
            raise HTTPException(403)
        if request.headers.get("content-type", "").split(";")[0] != "application/json":
            raise HTTPException(415)
        if not request.headers.get("content-length", "").isdigit() or int(request.headers["content-length"]) > 8192:
            raise HTTPException(413)
        try:
            data = await request.json()
        except ValueError:
            raise HTTPException(400) from None
        if not isinstance(data, dict):
            raise HTTPException(400)
        return data

    @server.post("/notify/subscribe")
    async def subscribe(request: Request):
        data = await payload(request)
        if not isinstance(data.get("subscription"), dict):
            raise HTTPException(400)
        await asyncio.to_thread(link.redeem, data.get("code"), data["subscription"])
        return {"ok": True}

    @server.post("/notify/unsubscribe")
    async def unsubscribe(request: Request):
        data = await payload(request)
        if not all(isinstance(data.get(k), str) and data[k].isascii() for k in ("endpoint", "auth")):
            raise HTTPException(400)
        try:
            await asyncio.to_thread(push_delivery.unsubscribe_device, link.db_path, data["endpoint"], data["auth"])
        except ValueError:
            raise HTTPException(400) from None
        return {"ok": True}

    from features.calendar.export import install
    install(server)
    server.mount("/notify", StaticFiles(directory=ROOT / "web_notifications", html=True))
    server.mount("/", flet_api.app(main, route_url_strategy="hash", app_name="TG Radar",
                                   upload_dir=context.UPLOAD_DIR, secret_key=os.environ.get("FLET_SECRET_KEY")))
    return server
