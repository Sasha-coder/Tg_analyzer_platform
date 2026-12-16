"""Проверка пропущенных заданий независимо от формирования сводки."""
import asyncio

import flet as ft

from features.ai import neural_analysis as ai
from core.context import SessionExpired
from shell import ui
from features.ai.neural_calendar import open_calendar, period_text


class TaskCheck(ft.Column):
    def __init__(self, page, account, names, first, last, refresh, set_busy):
        super().__init__(spacing=10, horizontal_alignment=ft.CrossAxisAlignment.STRETCH)
        self.app_page = page
        self.account = account
        self.names = names
        self.options = list(names)
        self.first, self.last = first, last
        self.start, self.end = first, last
        self.refresh_tasks = refresh
        self.set_busy = set_busy
        self.added = set()
        self.version = 0
        self.chat = ft.Dropdown(
            label="Где искать задания", value="0", dense=True, menu_height=360, width=720,
            options=[ft.dropdown.Option(str(i), name) for i, name in enumerate(names.values())],
            on_change=self.clear_report)
        self.dates = ft.OutlinedButton(
            period_text(first, last), icon="calendar_month",
            on_click=lambda e: open_calendar(page, self.start, self.end, first, last, self.set_period))
        self.scope = ft.Column([
            self.chat, ft.Row([self.dates, ft.TextButton("Весь период", on_click=lambda e: self.set_period(first, last))],
                              wrap=True),
        ], horizontal_alignment=ft.CrossAxisAlignment.STRETCH)
        self.run_button = ft.FilledButton("Обновить", icon="fact_check", on_click=self.run,
                                          tooltip="Найти пропущенные задания и добавить их в список")
        self.cancel = ft.TextButton("Остановить", icon="stop", on_click=self.stop, visible=False)
        self.progress = ft.ProgressBar(visible=False, color=ui.TEAL)
        self.report = ft.Text(size=13, visible=False, selectable=True)
        self.only_new = ft.Checkbox(label="Только добавленные при проверке", visible=False, on_change=refresh)
        self.controls = [
            ui.card(ft.Column([
                self.scope, ft.Row([self.run_button, self.cancel], wrap=True),
                self.progress, self.report, self.only_new,
            ], spacing=12)),
        ]

    def will_unmount(self):
        self.version += 1

    def clear_report(self, e=None):
        self.added.clear()
        self.only_new.value = self.only_new.visible = self.report.visible = False
        self.refresh_tasks()

    def set_period(self, start, end):
        self.start, self.end = start, end
        self.dates.text = period_text(start, end)
        self.clear_report()

    def busy(self, active):
        self.scope.disabled = self.run_button.disabled = self.cancel.visible = self.progress.visible = active
        self.set_busy(active)

    def finish(self, message, error=False):
        self.busy(False)
        self.report.color = ui.RED if error else ui.NAVY
        self.report.value = f"{message} Добавлено — {len(self.added)}."
        self.only_new.visible = bool(self.added)
        self.refresh_tasks()

    def stop(self, e):
        self.version += 1
        self.finish("Проверка остановлена.")

    async def run(self, e):
        if self.run_button.disabled or self.progress.visible:
            return
        self.version += 1
        current = self.version
        self.busy(True)
        self.added.clear()
        self.only_new.value = self.only_new.visible = False
        self.report.value, self.report.color, self.report.visible = "Подбираю сообщения…", ui.MUTED, True
        self.progress.value = 0
        self.refresh_tasks()
        completed = found = 0
        try:
            radar = self.account.radar()
            selected = self.options[int(self.chat.value)]
            parts = await asyncio.to_thread(ai.batches, radar, self.start.strftime("%d.%m.%Y"),
                                            self.end.strftime("%d.%m.%Y"), selected)
            if current != self.version:
                return
            for index, (key, rows) in enumerate(parts, 1):
                self.account.user()
                label = self.names.get(key) or key[1] or f"Чат {key[0]}"
                self.report.value = f"{index} из {len(parts)} · {label} · Добавлено — {len(self.added)}"
                self.update()
                data = await asyncio.to_thread(ai.complete, rows, radar=radar, check=True)
                if current != self.version:
                    return
                self.account.user()
                if data["tasks"]:
                    self.added.update(ai.save_tasks(radar, rows, data["tasks"], only_new=True))
                    found += len(data["tasks"])
                completed = index
                self.progress.value = index / len(parts)
            self.finish(f"Проверка завершена. Найдено заданий — {found}, уже в списке — {found - len(self.added)}.")
        except SessionExpired:
            if current == self.version:
                self.app_page.go("/login")
        except Exception as error:
            if current == self.version:
                reason = str(error) if isinstance(error, ai.AnalysisError) else ui.error_text(error)
                partial = f" Проверено частей — {completed} из {len(parts)}." if completed else ""
                self.finish(reason + partial, error=True)
