import asyncio

import flet as ft

from features.ai import yandex_gpt as gpt
from core.context import SessionExpired
from shell import ui


def yandex_card(page, account):
    folder = ft.TextField(label="ID каталога (Folder ID)", width=270, dense=True)
    secret = ft.TextField(label="Секрет API-ключа (Secret)", password=True,
                          can_reveal_password=True, width=320, dense=True, autocorrect=False)
    current = ui.muted("", 13)
    feedback = ft.Text(size=13, visible=False)
    busy = ft.ProgressRing(width=18, height=18, visible=False)
    saved_folder = None

    def refresh():
        nonlocal saved_folder
        saved_folder = gpt.personal_folder(account.radar())
        folder.value = saved_folder or ""
        secret.value = ""
        remove.visible = saved_folder is not None
        if saved_folder:
            current.value = "Используется личный ключ. Для замены введите новый Secret."
        else:
            try:
                gpt.server_credentials()
                current.value = "Используется серверный ключ. Личный ключ будет иметь приоритет."
            except gpt.AnalysisError as error:
                current.value = str(error)

    async def perform(e):
        if actions.disabled:
            return
        action = e.control.data
        actions.disabled = inputs.disabled = busy.visible = True
        feedback.visible = False
        card.update()
        try:
            radar = account.radar()
            if action == "remove":
                gpt.remove(radar)
                refresh()
                message = "Личный ключ удалён."
            else:
                entered = (secret.value or "").strip()
                catalog = (folder.value or "").strip()
                if action == "check" and not entered and catalog == (saved_folder or ""):
                    pair = gpt.credentials(radar)
                else:
                    pair = gpt.validate(entered, catalog)
                await asyncio.to_thread(gpt.check, pair)
                if not card.page:
                    return
                radar = account.radar()
                if action == "save":
                    gpt.save(radar, *pair)
                    refresh()
                    message = "Подключение проверено. Личный ключ сохранён."
                else:
                    message = "YandexGPT ответил. Новые данные не сохранены." if entered else "YandexGPT отвечает."
            feedback.value, feedback.color = message, ui.GREEN
        except SessionExpired:
            if card.page:
                page.go("/login")
        except gpt.AnalysisError as error:
            feedback.value, feedback.color = str(error), ui.RED
        except Exception:
            # Не передаём в общий журнал содержимое формы и исключения HTTP-клиента.
            feedback.value, feedback.color = "Не удалось изменить подключение. Повторите попытку.", ui.RED
        finally:
            actions.disabled = inputs.disabled = busy.visible = False
            feedback.visible = True
            if card.page:
                card.update()

    remove = ft.TextButton("Удалить личный ключ", data="remove", visible=False, on_click=perform)
    inputs = ft.Row([folder, secret], wrap=True)
    actions = ft.Row([
        ft.FilledButton("Проверить и сохранить", icon="save", data="save", on_click=perform),
        ft.OutlinedButton("Проверить", data="check", on_click=perform),
        remove,
    ], wrap=True)
    card = ui.card(ft.Column([
        ft.Row([ui.title("YandexGPT", 16), busy]), current,
        ui.muted("Для проверки отправляется короткий запрос без переписки. Сохранённый секрет скрыт."),
        inputs, actions, feedback,
    ], spacing=12))
    try:
        refresh()
    except gpt.AnalysisError as error:
        current.value, current.color = str(error), ui.RED
    return card
