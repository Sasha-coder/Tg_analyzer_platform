import os
import re
import secrets
import sys
from tempfile import TemporaryDirectory

here = os.path.dirname(os.path.abspath(__file__))
os.chdir(here)  # база и uploads ищутся относительно папки проекта

import flet as ft

from core import context
from shell.dashboard_view import DashboardView, is_compact
from shell.login_view import LoginView
from shell.ui import apply_theme, error_state, error_text, palette


def main(page: ft.Page):
    page.title = "TG Radar"
    page.padding = 0
    apply_theme(page)
    notice = ""
    pending = None

    def route_change(e):
        nonlocal notice, pending
        route = page.route
        target = re.fullmatch(r"/dashboard/reminder/([0-9]{1,18})/([0-9a-f]{32})", route)
        if target:
            pending = (int(target[1]), target[2])
            page.go("/dashboard/reminder")
            return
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
            if user is not None and pending and route != "/dashboard/reminder":
                page.go("/dashboard/reminder")
                return
            if user is not None and route in ("/", "/login", ""):
                page.go("/dashboard/radar")
                return

            page.overlay[:] = [
                item for item in page.overlay if getattr(item, "data", None) == "pending_import"
            ]
            view = LoginView(page, notice) if user is None else DashboardView(page, user, account)
            notice = ""
        except context.SessionExpired:
            page.go("/login")
            return
        except Exception as error:
            page.overlay[:] = [
                item for item in page.overlay if getattr(item, "data", None) == "pending_import"
            ]
            view = ft.Container(error_state(error_text(error), route_change), padding=24)
        page.views[:] = [ft.View(route, [view], padding=0, bgcolor=palette(page)["PAPER"])]
        page.update()
        if pending and isinstance(view, DashboardView):
            from features.alerts.reminder_view import show_post
            from shell.ui import snack

            target_id, revision = pending
            pending = None
            try:
                item = next(
                    (
                        r
                        for r in account.radar().reminders()
                        if r["id"] == target_id and r["push_id"] == revision
                    ),
                    None,
                )
            except Exception:
                item = None
            if item:
                show_post(page, account, item)
            else:
                snack(page, "Напоминание изменилось или недоступно в этом аккаунте.")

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
    if "--web-push" in sys.argv and ("--desktop" in sys.argv or "--mac-notifications" in sys.argv):
        sys.exit("Запустите --web-push отдельно от локального режима Mac и --desktop.")
    if "--mac-notifications" in sys.argv:
        from features.alerts import mac_notifications

        # A hosted web server must never schedule its users' alerts on the host's Mac.
        if sys.platform != "darwin" or not mac_notifications.installed():
            sys.exit("На Mac выполните bash native/macos/build.sh, затем повторите запуск.")
        os.environ["FLET_SERVER_IP"] = "127.0.0.1"
        os.environ["FLET_SERVER_PORT"] = "8550"
        mac_notifications.enable_local(8550)
    with TemporaryDirectory(prefix="tg-radar-uploads-") as upload_dir:
        context.UPLOAD_DIR = upload_dir
        if "--web-push" in sys.argv:
            import uvicorn
            from features.alerts import push_server

            origin = os.getenv("RADAR_ORIGIN", "http://127.0.0.1:8550")
            server = push_server.create_app(main, origin)
            print("TG Radar ·", origin)
            uvicorn.run(server, host="127.0.0.1", port=8550, access_log=False)
        elif "--desktop" not in sys.argv:
            from flet import fastapi as api
            from features.calendar.export import install
            import uvicorn

            server = api.FastAPI(openapi_url=None)
            install(server)
            server.mount(
                "/",
                api.app(
                    main,
                    route_url_strategy="hash",
                    app_name="TG Radar",
                    web_renderer=ft.WebRenderer.CANVAS_KIT,
                    upload_dir=upload_dir,
                    secret_key=os.environ["FLET_SECRET_KEY"],
                ),
            )
            print("TG Radar · http://127.0.0.1:8550", flush=True)
            uvicorn.run(server, host="127.0.0.1", port=8550, access_log=False)
        else:
            ft.app(target=main, view=view, port=8550, upload_dir=upload_dir)
