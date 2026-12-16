import os
from datetime import datetime
from threading import Lock
from uuid import uuid4

import flet as ft

from core import config
from core import context
from main import RadarError
from shell import ui
from features.ai.yandex_settings import yandex_card
from shell.ui import MUTED, NAVY, RED, card, muted, report_error, snack, title


class ProfileView(ft.Column):
    """
    Профиль: общая информация, смена пароля, api_id/api_hash (необязательно) и загрузка экспорта Telegram
    """

    def __init__(self, page: ft.Page, account: context.Account):
        super().__init__(spacing=14, expand=True, scroll=ft.ScrollMode.AUTO)
        self.app_page = page
        self.account = account
        self.user = account.user()
        self.active = False
        self.importing = False
        self.upload_lock = Lock()
        self.pending_upload = None

        # ---- загрузка экспорта ----
        self.picker = ft.FilePicker(on_result=self.on_pick, on_upload=self.on_upload)
        page.overlay.append(self.picker)

        self.status = ft.Text(self.totals_text(), size=13, color=MUTED)
        self.spinner = ft.ProgressRing(width=20, height=20, visible=False)
        self.log = ft.Text("", size=12, selectable=True, font_family="Consolas, monospace", color=NAVY)
        self.import_error = ft.Text("", size=13, color=RED, visible=False)
        self.pick_button = ft.FilledButton("Выбрать result.json", icon="upload_file", on_click=self.pick)
        self.open_radar = ft.FilledButton("Открыть радар", visible=False,
                                          on_click=lambda e: page.go("/dashboard/radar"))

        # ---- api ----
        self.api_id = ft.TextField(label="api_id", value=self.user["api_id"] or "", width=220, dense=True,
                                   keyboard_type=ft.KeyboardType.NUMBER)
        self.api_hash = ft.TextField(label="api_hash", value=self.user["api_hash"] or "", width=320, dense=True,
                                     password=True, can_reveal_password=True)

        # ---- пароль ----
        self.old_password = ft.TextField(label="Текущий пароль", password=True, can_reveal_password=True,
                                         width=220, dense=True)
        self.new_password = ft.TextField(label="Новый пароль", password=True, can_reveal_password=True,
                                         width=220, dense=True)

        created = datetime.strptime(self.user["created_at"], config.DATETIME_FORMAT).strftime("%d.%m.%Y, %H:%M")
        self.controls = [
            title("Импорт и профиль"),
            card(ft.Column([
                ft.Text("Данные для анализа", size=16, weight=ft.FontWeight.W_600, color=NAVY),
                muted("Загрузите result.json из Telegram Desktop в формате «Машиночитаемый JSON». Подойдут оба "
                      "варианта экспорта:", 13),
                muted("• один чат: меню чата ⋮ → «Экспорт истории чата»;", 13),
                muted("• все чаты сразу: значок профиля (☰) → Настройки → Продвинутые → «Экспорт данных из "
                      "Telegram», отметьте личные чаты и группы. Избранное и боты при анализе пропускаются.", 13),
                muted("Повторная загрузка дублей не создаёт, поэтому можно сначала загрузить весь аккаунт, "
                      "а потом обновлять отдельные чаты.", 13),
                ft.Row([self.pick_button, self.spinner, self.open_radar], spacing=12, wrap=True),
                self.status, self.import_error, self.log,
            ], spacing=10)),
            card(ft.Column([
                self.info_row("Имя", self.user["display_name"]),
                self.info_row("Логин", self.user["login"]),
                self.info_row("Пароль", "••••••••"),
                self.info_row("Дата регистрации", created),
                ft.Row([self.old_password, self.new_password,
                        ft.OutlinedButton("Сменить пароль", on_click=self.change_password)],
                       spacing=10, wrap=True),
            ], spacing=8)),
            yandex_card(page, account),
            self.appearance_card(),
            card(ft.Column([
                ft.Text("Telegram API (необязательно)", size=16, weight=ft.FontWeight.W_600, color=NAVY),
                muted("Сейчас приложение работает с экспортом чата, ключи не нужны. Они понадобятся для "
                      "подключения к аккаунту напрямую. Получить их можно на my.telegram.org. "
                      "Значения хранятся в локальной базе без шифрования.", 13),
                ft.Row([self.api_id, self.api_hash, ft.OutlinedButton("Сохранить", on_click=self.save_api)],
                       spacing=10, wrap=True),
            ], spacing=10)),
        ]

    def appearance_card(self) -> ft.Control:
        mode, accent = ui.saved_theme(self.app_page)
        dark = ui.is_dark(self.app_page)
        modes = ft.SegmentedButton(
            selected={mode}, allow_empty_selection=False,
            segments=[ft.Segment(value=key, label=ft.Text(label)) for key, label in ui.THEME_MODES.items()],
            on_change=lambda e: ui.set_theme(self.app_page, mode=next(iter(e.control.selected))),
        )
        swatches = ft.Row([
            ft.Container(width=34, height=34, border_radius=17, bgcolor=dark_color if dark else light_color,
                         tooltip=label, ink=True,
                         border=ft.border.all(3, NAVY) if key == accent else ft.border.all(1, ui.LINE),
                         on_click=lambda e, k=key: ui.set_theme(self.app_page, accent=k))
            for key, (label, light_color, dark_color) in ui.ACCENTS.items()
        ], spacing=10)
        return card(ft.Column([
            ft.Text("Оформление", size=16, weight=ft.FontWeight.W_600, color=NAVY),
            muted("Тема и цвет акцента запоминаются в этом браузере. Режим «Как в системе» берёт тему "
                  "операционной системы при открытии страницы.", 13),
            ft.Row([muted("Тема", 13), modes], spacing=14, wrap=True),
            ft.Row([muted("Акцент", 13), swatches], spacing=14),
        ], spacing=12))

    def info_row(self, label: str, value: str) -> ft.Row:
        return ft.Row([ft.Container(muted(label, 13), width=150), ft.Text(value, size=14, color=NAVY)])

    def totals_text(self) -> str:
        totals = self.account.radar().totals()
        if totals is None:
            return "В вашем архиве пока нет сообщений"
        return (f"В вашем архиве {totals['messages']} сообщений из {totals['chats']} чат(ов), "
                f"с {totals['first']} по {totals['last']}")

    def did_mount(self):
        self.active = True

    def will_unmount(self):
        self.active = False

    # ---------- пароль и api ----------
    def change_password(self, e):
        try:
            error = context.users.change_password(self.account.user(), self.account.token,
                                                  self.old_password.value or "", self.new_password.value or "")
        except Exception as error:
            report_error(self.app_page, error)
            return
        snack(self.app_page, error or "Пароль изменён", error=bool(error))
        if not error:
            self.old_password.value = self.new_password.value = ""
            self.update()

    def save_api(self, e):
        api_id = (self.api_id.value or "").strip()
        if api_id and not api_id.isdigit():
            snack(self.app_page, "api_id — это число", error=True)
            return
        try:
            context.users.save_api(self.account.user()["id"], api_id, self.api_hash.value or "")
        except Exception as error:
            report_error(self.app_page, error)
            return
        snack(self.app_page, "Сохранено")

    # ---------- импорт ----------
    def pick(self, e):
        try:
            self.account.user()
            self.picker.pick_files(dialog_title="Экспорт Telegram: чат или весь аккаунт (result.json)", allow_multiple=False,
                                   file_type=ft.FilePickerFileType.CUSTOM, allowed_extensions=["json"])
        except Exception as error:
            report_error(self.app_page, error, self.show_import_error)

    def on_pick(self, e: ft.FilePickerResultEvent):
        with self.upload_lock:
            if not self.active or not e.files or self.importing:
                return
            self.importing = True
        file = e.files[0]
        try:
            self.account.user()
            self.log.value = self.import_error.value = ""
            self.open_radar.visible = self.import_error.visible = False
            self.set_busy(True, f"Загрузка {file.name}…")
            if not self.app_page.web and file.path:
                self.run_import(file.path)
                return
            upload_name = f"{uuid4().hex}.json"
            url = self.app_page.get_upload_url(upload_name, 600)
            with self.upload_lock:
                self.pending_upload = (file.name, os.path.join(context.UPLOAD_DIR, upload_name))
                self.picker.data = "pending_import"
            self.picker.upload([ft.FilePickerUploadFile(file.name, upload_url=url)])
        except Exception as error:
            with self.upload_lock:
                pending = self.pending_upload
                self.pending_upload = None
            self.run_import(pending[1] if pending else None, temporary=bool(pending), error=error)

    def on_upload(self, e: ft.FilePickerUploadEvent):
        if not e.error and e.progress != 1:
            return
        with self.upload_lock:
            if self.pending_upload is None or e.file_name != self.pending_upload[0]:
                return
            _, path = self.pending_upload
            self.pending_upload = None
        error = RadarError("Загрузка прервалась. Выберите файл ещё раз.") if e.error else None
        self.run_import(path, temporary=True, error=error)

    def set_busy(self, busy: bool, text: str):
        self.importing = self.spinner.visible = self.pick_button.disabled = busy
        self.status.value = text
        if self.active:
            self.update()

    def show_import_error(self, message: str):
        if self.active:
            self.import_error.value = message
            self.import_error.visible = True
            self.update()

    def run_import(self, path: str | None, *, temporary: bool = False, error: Exception | None = None):
        log = ""
        try:
            if error is None:
                self.set_busy(True, "Импорт и оценка сообщений…")
                log = self.account.radar().import_file(path)
        except Exception as failure:
            error = failure
        finally:
            if temporary:
                try:
                    os.remove(path)
                except OSError:
                    pass
            self.picker.data = None

        if not self.active:
            self.importing = False
            if self.picker in self.app_page.overlay:
                self.app_page.overlay.remove(self.picker)
                self.app_page.update()
            return
        self.log.value = log
        self.open_radar.visible = error is None
        self.set_busy(False, "Импорт завершён" if error is None else "")
        if error is not None:
            report_error(self.app_page, error, self.show_import_error)
