import os
import secrets
import sys
from tempfile import TemporaryDirectory

REQUIRED_FILES = ["config.py", "database.py", "filters.py", "main.py", "tg_import.py", "init_db.py"]
here = os.path.dirname(os.path.abspath(__file__))
missing = [name for name in REQUIRED_FILES if not os.path.exists(os.path.join(here, name))]
if missing:
    sys.exit(f"В папке {here} не хватает файлов проекта: {', '.join(missing)}.\n"
             "Положите app.py и остальные новые файлы в ту же папку, где лежат config.py и main.py.")
os.chdir(here)  # база и uploads ищутся относительно папки проекта

import flet as ft

import context
from views.dashboard_view import DashboardView, is_compact
from views.login_view import LoginView
from views.ui import apply_theme, error_state, error_text, palette


def main(page: ft.Page):
    page.title = "TG Radar"
    page.padding = 0
    apply_theme(page)
    notice = ""

    def route_change(e):
        nonlocal notice
        route = page.route
        try:
            context.prepare_database()
            try:
                account = context.restore_account(page)
                user = account.user() if account else None
            except context.SessionExpired:
                context.forget_session(page)
                user = account = None
                notice = "Сессия истекла или была завершена. Войдите снова."

            if user is None and route != "/login":
                page.go("/login")
                return
            if user is not None and route in ("/", "/login", ""):
                page.go("/dashboard/radar")
                return

            page.overlay[:] = [item for item in page.overlay if getattr(item, "data", None) == "pending_import"]
            view = LoginView(page, notice) if user is None else DashboardView(page, user, account)
            notice = ""
        except context.SessionExpired:
            page.go("/login")
            return
        except Exception as error:
            page.overlay[:] = [item for item in page.overlay if getattr(item, "data", None) == "pending_import"]
            view = ft.Container(error_state(error_text(error), route_change), padding=24)
        page.views[:] = [ft.View(route, [view], padding=0, bgcolor=palette(page)["PAPER"])]
        page.update()

    layout = {"compact": is_compact(page)}

    def on_resized(e):
        # перестраиваем экран, только когда ширина пересекла границу телефон/компьютер
        compact = is_compact(page)
        if compact != layout["compact"]:
            layout["compact"] = compact
            route_change(None)

    page.on_route_change = route_change
    page.on_connect = route_change
    page.on_resized = on_resized
    page.go(page.route)


if __name__ == "__main__":
    # ключ подписывает ссылки загрузки файлов; без него Flet не даёт загружать (можно задать свой через FLET_SECRET_KEY)
    os.environ.setdefault("FLET_SECRET_KEY", secrets.token_hex(32))
    # python app.py            — в браузере (http://localhost:8550)
    # python app.py --desktop  — в отдельном окне
    view = ft.AppView.FLET_APP if "--desktop" in sys.argv else ft.AppView.WEB_BROWSER
    with TemporaryDirectory(prefix="tg-radar-uploads-") as upload_dir:
        context.UPLOAD_DIR = upload_dir
        ft.app(target=main, view=view, port=8550, upload_dir=upload_dir)
