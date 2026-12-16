"""Личные напоминания. Время и текст берём из текущего архива TG Radar."""
import asyncio
import base64
from io import BytesIO
import logging
import sqlite3
from datetime import datetime, timedelta
from threading import Lock

import flet as ft
import requests

from features.alerts import mac_notifications as mac
from features.alerts import push_server
from core.context import Account, SessionExpired
from features.alerts.phone_pairing import PHONE_URL, PhonePairing
from shell import ui


def display_time(value: str) -> str:
    fmt = "%d.%m.%Y %H:%M:%S" if len(value) > 16 else "%d.%m.%Y %H:%M"
    return datetime.fromisoformat(value).strftime(fmt)


def show_post(page, account, item):
    """Повторно проверить права и показать весь пост, включая текст за пределами превью."""
    try:
        msg = account.radar().message(item["message_ref"])
    except Exception as error:
        ui.report_error(page, error)
        return
    if not msg:
        ui.snack(page, "Сообщение больше недоступно.", error=True)
        return
    dialog = ft.AlertDialog(
        title=ui.title("Исходное сообщение", 19),
        content=ft.Container(ft.Column([
            ui.muted(f"{msg['place']} · {msg['sender']} · {msg['date']}", 13),
            ft.Text(msg["text"], selectable=True, color=ui.NAVY),
            ft.Divider(color=ui.LINE),
            ui.title("Выбранный срок · " + display_time(item["date"]), 14),
        ], tight=True, spacing=12), width=460),
        actions=[ft.TextButton("Закрыть", on_click=lambda _: page.close(dialog))],
        scrollable=True,
    )
    page.open(dialog)


def clear_reminder(page, account, item, changed):
    try:
        cleared = account.radar().cancel_reminder(item["id"], item["remind_at"])
    except Exception as error:
        ui.report_error(page, error)
        return
    changed()
    if not cleared:
        ui.snack(page, "Настройки уже изменились. Список обновлён.")
    elif item.get("due"):
        ui.snack(page, "Напоминание закрыто. Задание осталось в дедлайнах.")
    else:
        ui.snack(page, "Напоминание отменено.")


def connect_device(page, account):
    link = push_server.active
    try:
        code = link.issue(account)
    except Exception as error:
        ui.report_error(page, error)
        return
    url = link.origin + "/notify/"
    local = url.startswith("http://")
    instructions = ("Для этого компьютера нажмите кнопку ниже. Для телефона закройте окно "
                    "и нажмите «Подключить телефон»."
                    if local else "На телефоне откройте ссылку ниже. На iPhone добавьте сайт на экран «Домой» "
                    "и запустите с иконки. Введите код и разрешите уведомления.")
    dialog = ft.AlertDialog(
        title=ui.title("Подключить устройство", 19),
        content=ft.Container(ft.Column([
            ft.Text(instructions, size=14),
            ft.Text(url, selectable=True, color=ui.TEAL),
            ui.muted("Одноразовый код на 5 минут", 13),
            ft.Text(code, size=25, weight=ft.FontWeight.W_700, selectable=True),
            ui.muted("Не передавайте код другим людям. Выход из этой сессии отключит привязанные к ней устройства.", 13),
            ft.FilledButton("На этом устройстве", url=url + "#" + code, url_target=ft.UrlTarget.BLANK),
        ], tight=True, spacing=10), width=360),
        actions=[ft.TextButton("Закрыть", on_click=lambda _: page.close(dialog))], scrollable=True,
    )
    page.open(dialog)


def phone_instructions(code):
    controls = []
    try:
        import qrcode
    except ImportError:
        controls.append(ui.muted("Откройте ссылку на телефоне."))
    else:
        image = BytesIO()
        qrcode.make(PHONE_URL + "#" + code).save(image, format="PNG")
        controls.extend([
            ft.Image(src_base64=base64.b64encode(image.getvalue()).decode(), width=180, height=180,
                     semantics_label="QR-код для подключения телефона"),
            ui.muted("Сканируйте камерой телефона или откройте ссылку", 13),
        ])
    controls.extend([
        ft.Text(spans=[ft.TextSpan(PHONE_URL, url=PHONE_URL, url_target=ft.UrlTarget.BLANK)],
                size=13, selectable=True, color=ui.TEAL),
        ft.Text("На iPhone добавьте сайт из Safari на экран «Домой» и откройте с иконки. "
                "На Android откройте в Chrome. Если нужно, введите код и разрешите уведомления.", size=14),
        ft.Text("-".join(code[i:i+4] for i in range(0, 16, 4)), size=21, selectable=True,
                weight=ft.FontWeight.W_700),
        ui.muted("Код на 5 минут. Не делитесь им и оставьте окно открытым до подключения.", 13),
    ])
    return controls


def connect_phone(page, account):
    try:
        pairing = PhonePairing(push_server.active, account)
    except Exception as error:
        ui.report_error(page, error)
        return
    status = ft.Text("Готовлю код подключения…", size=14)
    steps = ft.Column(tight=True, spacing=8, horizontal_alignment=ft.CrossAxisAlignment.CENTER)

    def close(e):
        pairing.close()
        page.close(dialog)

    dialog = ft.AlertDialog(
        title=ui.title("Подключить телефон", 19), modal=True, scrollable=True,
        content=ft.Container(ft.Column([steps, status], tight=True), width=390),
        actions=[ft.TextButton("Закрыть", on_click=close)],
        on_dismiss=lambda _: pairing.close(),
    )

    def visible():
        return dialog.open and dialog in page.overlay

    async def watch():
        try:
            await asyncio.to_thread(pairing.start)
            if not visible():
                return
            steps.controls = phone_instructions(pairing.code)
            status.value = "Жду телефон. После подключения отправлю пробное уведомление."
            dialog.update()
            failures = 0
            while visible():
                await asyncio.sleep(3)
                if not visible():
                    return
                try:
                    accepted = await asyncio.to_thread(pairing.poll)
                except requests.RequestException:
                    failures += 1
                    if failures >= 3:
                        raise
                    continue
                failures = 0
                if accepted is not None:
                    status.value = ("Телефон подключён. " +
                                    ("Пробное уведомление отправлено." if accepted else
                                     "Отправку пробного уведомления подтвердить не удалось.") +
                                    " Для напоминаний оставьте сервер TG Radar включённым. "
                                    "Выход из аккаунта на этом устройстве отключит телефон.")
                    break
        except TimeoutError:
            status.value = "Код больше не действует. Закройте окно и запросите новый."
        except SessionExpired:
            status.value = "Сессия истекла. Войдите в TG Radar заново."
        except Exception:
            # Не выводим адрес подписки, ключи или тело ответа в журнал Flet.
            status.value = "Не удалось подключить телефон. Проверьте интернет и запросите новый код."
        finally:
            pairing.close()
        if visible():
            steps.controls = []
            dialog.update()

    page.open(dialog)
    page.run_task(watch)


def edit_reminder(page, account, item, changed):
    deadline = datetime.fromisoformat(item["date"])
    now = datetime.now()
    existing = item.get("remind_at")
    custom = ft.TextField(label="Дата и время", hint_text="ДД.ММ.ГГГГ ЧЧ:ММ",
                          dense=True, visible=False, max_length=16)
    error_text = ft.Text(color=ui.RED, size=13, visible=False)
    if existing and item.get("mac_key") and not mac.enabled():
        ui.snack(page, "Для переноса откройте TG Radar в режиме уведомлений Mac.", error=True)
        return
    link = push_server.active
    try:
        devices = link.devices(account) if link else 0
    except Exception as error:
        ui.report_error(page, error)
        return
    if existing and item.get("push_id") and not link:
        ui.snack(page, "Для переноса откройте TG Radar в режиме Web Push.", error=True)
        return
    offer_mac = mac.enabled() and mac.installed()
    initial_mac = offer_mac and (not existing or bool(item.get("mac_key")))
    name = item.get("mac_label", "")
    if mac.demo() and not existing:
        # The two suggested names are exclusive to the synthetic interview archive.
        name = {"Аналитика": "Сдать отчёт по аналитике", "Дизайн": "Сдать макет страницы"}.get(
            item["text"].partition(".")[0], "")
    label = ft.TextField(label="Заголовок на экране Mac", hint_text="Пора вернуться к заданию",
                         value=name, visible=initial_mac, dense=True, max_length=80, text_size=14)
    info = ui.hint("")
    wait = ft.Row([ft.ProgressRing(width=18, height=18, stroke_width=2),
                   ui.muted("Проверяю разрешение macOS…", 13)], visible=False)
    saving = Lock()

    def display_channel(e=None):
        label.visible = bool(on_mac.value)
        info.controls[1].value = (
            "Системный сигнал на всех подключённых устройствах. Текст переписки останется в TG Radar."
            if on_push.value else
            "Баннер появится даже при закрытом браузере. В первый раз выберите «Разрешить» в macOS."
            if on_mac.value else
            "Только в TG Radar. При закрытой вкладке напоминание будет видно после возвращения.")
        if e is not None:
            error_text.visible = False
            dialog.update()

    on_mac = ft.Checkbox(label="Уведомить на этом Mac", value=initial_mac,
                         visible=offer_mac, on_change=display_channel)
    on_push = ft.Checkbox(label="Уведомить на подключённых устройствах",
                          visible=bool(link and (devices or item.get("push_id"))),
                          value=bool(link and (item.get("push_id") or (devices and not existing))),
                          on_change=display_channel)
    display_channel()

    def show_error(text):
        error_text.value = text
        error_text.visible = True
        dialog.update()

    def select(e):
        custom.visible = options.value == "custom"
        error_text.visible = False
        dialog.update()

    def save(e):
        if not options.value:
            show_error("Выберите время напоминания.")
            return
        if not saving.acquire(blocking=False):
            return
        use_mac = bool(on_mac.value)
        controls = [options, custom, label, on_mac, on_push, *dialog.actions]
        for control in controls:
            control.disabled = True
        wait.visible = use_mac
        error_text.visible = False
        dialog.update()
        try:
            if use_mac:
                # Ask outside the DB transaction. A minute starts *after* permission.
                settings = mac.authorize()
                wait.controls[1].value = "Сохраняю напоминание на Mac…"
                dialog.update()
            when = account.radar().set_reminder(item["id"], options.value, (custom.value or "").strip(),
                                                mac=use_mac, push=bool(on_push.value), label=label.value or "")
        except Exception as error:
            for control in controls:
                control.disabled = False
            wait.visible = False
            wait.controls[1].value = "Проверяю разрешение macOS…"
            ui.report_error(page, error, show_error)
            return
        finally:
            saving.release()
        page.close(dialog)
        changed()
        if use_mac:
            suffix = " · Звук выключен в настройках Mac" if not settings.get("sound") else ""
            ui.snack(page, "Запланировано на Mac · " + display_time(when) + suffix)
        elif on_push.value:
            ui.snack(page, "Запланировано на устройствах · " + display_time(when))
        else:
            ui.snack(page, "Напоминание в TG Radar · " + display_time(when))

    hour = deadline - timedelta(hours=1)
    day = deadline - timedelta(days=1)
    options = ft.RadioGroup(content=ft.Row([
        ft.Radio(value="day", label="За сутки до срока", disabled=day <= now),
        ft.Radio(value="hour", label="За час до срока", disabled=hour <= now),
        ft.Radio(value="quick", label="Через 15 секунд", disabled=now + timedelta(seconds=15) >= deadline),
        ft.Radio(value="minute", label="Через минуту", disabled=now + timedelta(minutes=1) >= deadline),
        ft.Radio(value="custom", label="Своя дата и время"),
    ], wrap=True, spacing=16, run_spacing=0), on_change=select)
    if link:
        custom.label = "Время сервера (" + now.astimezone().strftime("UTC%z") + ")"
    content = [
        ui.card(ft.Column([
            ui.muted(item["place"], 13),
            ft.Text(ui.short(item["text"], 128), size=14, color=ui.NAVY),
            ui.title("Срок · " + display_time(item["date"]), 14),
        ], spacing=6, tight=True), padding=12),
    ]
    if existing:
        content.append(ui.muted("Сейчас установлено на " + display_time(existing), 13))
    content.extend([
        ui.title("Когда напомнить?", 15), options, custom,
        on_mac, on_push, label, info,
        *([ui.hint("Для системных уведомлений сначала подключите устройство в разделе «Напоминания».")]
          if link and not devices else []),
        wait, error_text,
    ])
    dialog = ft.AlertDialog(
        title=ui.title("Изменить напоминание" if existing else "Напомнить мне", 20),
        modal=True,
        content=ft.Container(ft.Column(content, tight=True, spacing=7), width=430),
        actions=[ft.TextButton("Отмена", on_click=lambda _: page.close(dialog)),
                 ft.FilledButton("Сохранить", icon="notifications_active", on_click=save)],
        scrollable=True,
    )
    page.open(dialog)


class ReminderView(ft.Column):
    def __init__(self, page: ft.Page, account: Account, changed):
        super().__init__(expand=True, spacing=14)
        self.app_page = page
        self.account = account
        self.changed = changed
        self.entries = ft.Column(expand=True, scroll=ft.ScrollMode.AUTO, spacing=12)
        link = push_server.active
        self.devices = ui.muted("", 13)
        self.controls = [
            ft.Row([ui.title("Напоминания"), ft.OutlinedButton(
                "К дедлайнам", icon="event_note",
                on_click=lambda _: self.app_page.go("/dashboard/radar/deadlines"))],
                wrap=True, run_spacing=2, alignment=ft.MainAxisAlignment.SPACE_BETWEEN),
            *([ft.Row([ft.OutlinedButton("Подключить устройство", icon="add_alert",
                                         on_click=lambda _: connect_device(page, account)),
                       ft.OutlinedButton("Подключить телефон", icon="smartphone",
                                         on_click=lambda _: connect_phone(page, account)),
                       self.devices], wrap=True, run_spacing=2)] if link else []),
            ui.hint("Уведомления с отметкой «На Mac» сработают даже при закрытой вкладке. "
                    "Стиль баннера и звук настраиваются в macOS → Уведомления → TG Radar."
                    if mac.enabled() else
                    "Укажите время по часам сервера (" + datetime.now().astimezone().strftime("UTC%z") +
                    "). Без подключения напоминания останутся в TG Radar."
                    if link else
                    "Личные напоминания срабатывают один раз по часам компьютера. "
                    "Пропущенные сигналы останутся здесь до подтверждения."),
            self.entries,
        ]
        self.render(account.radar().reminders())

    def render(self, items):
        if push_server.active:
            self.devices.value = f"Подключено устройств — {push_server.active.devices(self.account)}"
        controls = []
        if not items:
            controls.append(ui.card(ft.Column([
                ft.Icon("notifications_none", size=30, color=ui.TEAL),
                ui.title("Пока нет напоминаний", 17),
                ui.muted("Откройте «Дедлайны» и нажмите «Напомнить мне» у нужного задания.", 14),
            ], spacing=9, tight=True), padding=20))
        for due, title in ((True, "Пора вернуться"), (False, "Запланировано")):
            group = [item for item in items if item["due"] == due]
            if group:
                controls.append(ui.title(f"{title} · {len(group)}", 16))
                controls.extend(self.item_card(item) for item in group)
        self.entries.controls = controls

    def item_card(self, item):
        page, account = self.app_page, self.account
        due = item["due"]
        buttons = [ft.TextButton("Открыть пост", icon="article_outlined",
                                 on_click=lambda _: show_post(page, account, item))]
        if item["level"] != "past":
            buttons.append(ft.TextButton("Отложить" if due else "Изменить", icon="schedule",
                                         on_click=lambda _: edit_reminder(page, account, item, self.changed)))
        buttons.append(ft.TextButton("Понятно" if due else "Снять напоминание",
                                     icon="done" if due else "notifications_off_outlined",
                                     on_click=lambda _: clear_reminder(page, account, item, self.changed)))
        return ui.card(ft.Column([
            ft.Row([ft.Icon("notifications_active" if due else "schedule", size=19, color=ui.TEAL),
                ui.title(display_time(item["remind_at"]), 16),
                ui.muted("На Mac и в TG Radar" if item.get("mac_key") else
                         "На устройствах и в TG Radar" if item.get("push_id") else "Только в TG Radar", 13)],
                spacing=7, wrap=True),
            *([ui.title(item["mac_label"], 15)] if item.get("mac_label") else []),
            ft.Text(ui.short(item["text"], 180), size=14, color=ui.NAVY),
            ui.muted(f"{item['place']} · Срок {display_time(item['date'])}", 13),
            ft.Row(buttons, wrap=True, spacing=6, run_spacing=2),
        ], tight=True, spacing=8))


class ReminderBanner(ft.Container):
    """На смонтированном экране один цикл. Чтение не снимает напоминание."""

    def __init__(self, page, account, refresh_view):
        super().__init__(right=20, bottom=22, width=min(410, (page.width or 900) - 40),
                         bgcolor="#14213D", border_radius=14, padding=18, visible=False,
                         shadow=ft.BoxShadow(blur_radius=22, color="#350E1C38", offset=(0, 6)))
        self.app_page = page
        self.account = account
        self.refresh_view = refresh_view
        self.active = False
        self._task = None
        self._lock = Lock()
        self._state = None

    def did_mount(self):
        self.active = True
        self.app_page.on_disconnect = self.stop
        self._task = self.app_page.run_task(self._watch)

    def will_unmount(self):
        self.stop()
        if self.app_page.on_disconnect == self.stop:
            self.app_page.on_disconnect = None

    def stop(self, e=None):
        self.active = False
        if self._task:
            self._task.cancel()
            self._task = None

    async def _watch(self):
        while self.active:
            await asyncio.to_thread(self.sync)
            await asyncio.sleep(3)

    def sync(self, force=False):
        with self._lock:
            if not self.active:
                return
            try:
                items = self.account.radar().reminders()
                if not self.active:
                    return
                state = [(x["id"], x["remind_at"], x["due"], x["level"], x.get("mac_key"),
                          x.get("mac_label"), x.get("push_id")) for x in items]
                if push_server.active and self.app_page.route == "/dashboard/reminder":
                    state.append(push_server.active.devices(self.account))
                if state == self._state and not force:
                    return
                due = [x for x in items if x["due"]]
                self.visible = bool(due)
                self.content = self._body(due[0], len(due)) if due else None
                self.update()
                if self._state is not None or force or self.app_page.route == "/dashboard/reminder":
                    self.refresh_view(items)
                self._state = state
            except SessionExpired:
                if self.active:
                    self.active = False
                    self.app_page.go("/login")
            except sqlite3.Error:
                # Наступивший сигнал останется в базе до следующего успешного чтения.
                if force and self.active:
                    ui.snack(self.app_page, "Не удалось обновить список. Повторим через несколько секунд.", True)
            except Exception:
                if self.active:
                    logging.getLogger(__name__).exception("Reminder refresh failed")

    def changed(self):
        self.sync(force=True)

    def _body(self, item, count):
        page, account = self.app_page, self.account
        heading = "Пора вернуться к заданию" if item["level"] != "past" else "Срок уже прошёл"
        if count > 1:
            heading += f"  ·  1 из {count}"
        return ft.Column([
            ft.Row([ft.Icon("notifications_active", color="#6BE2D4", size=22),
                    ft.Text(heading, weight=ft.FontWeight.W_700, color="white", size=16, expand=True)]),
            ft.Text(ui.short(item["text"], 125), size=14, color="white", max_lines=3,
                    overflow=ft.TextOverflow.ELLIPSIS),
            ft.Text(f"Срок · {display_time(item['date'])}", size=13, color="#BDD2E7"),
            ft.Row([
                ft.FilledButton("Открыть пост", bgcolor="#84E3D8", color="#14213D",
                                on_click=lambda _: show_post(page, account, item)),
                ft.TextButton("Понятно", style=ft.ButtonStyle(color="white"),
                              on_click=lambda _: clear_reminder(page, account, item, self.changed)),
            ], wrap=True, spacing=8),
        ], tight=True, spacing=10)
