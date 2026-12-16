"""Выбор дня или диапазона дат в архиве переписки."""
from calendar import Calendar
from datetime import timedelta

import flet as ft

from shell import ui


MONTHS = "Январь Февраль Март Апрель Май Июнь Июль Август Сентябрь Октябрь Ноябрь Декабрь".split()


def period_text(start, end):
    return start.strftime("%d.%m.%Y") + ("" if start == end else end.strftime(" — %d.%m.%Y"))


def open_calendar(page, start, end, earliest, latest, apply):
    cursor = start.replace(day=1)
    pending = False
    month = ft.Text(weight="bold", expand=True, text_align="center")
    label = ft.Text(size=14, color=ui.TEAL, weight="bold")
    days = ft.Column(spacing=3)

    def choose(day):
        nonlocal start, end, pending
        if pending:
            start, end = sorted((start, day))
        else:
            start = end = day
        pending = not pending
        refresh()

    def move(step):
        nonlocal cursor
        cursor = (cursor + timedelta(days=32 if step > 0 else -1)).replace(day=1)
        refresh()

    def refresh():
        draw()
        dialog.update()

    def draw():
        label.value = period_text(start, end)
        month.value = f"{MONTHS[cursor.month-1]} {cursor.year}"
        prev.disabled = cursor <= earliest.replace(day=1)
        nxt.disabled = cursor >= latest.replace(day=1)
        days.controls = []
        for week in Calendar().monthdatescalendar(cursor.year, cursor.month):
            cells = []
            for day in week:
                if day.month != cursor.month:
                    cells.append(ft.Container(expand=True))
                    continue
                edge = day in (start, end)
                active = earliest <= day <= latest
                cells.append(ft.Container(
                    ft.Text(str(day.day), color=ui.ON_TEAL if edge else ui.NAVY, size=14),
                    expand=True, height=34, alignment=ft.alignment.center, border_radius=8,
                    bgcolor=ui.TEAL if edge else ft.Colors.with_opacity(0.14, ui.TEAL) if start < day < end else None,
                    opacity=1 if active else 0.3,
                    on_click=(lambda e, d=day: choose(d)) if active else None))
            days.controls.append(ft.Row(cells, spacing=2))

    def submit(e):
        page.close(dialog)
        apply(start, end)

    def cleanup(e):
        if dialog in page.overlay:
            page.overlay.remove(dialog)
            page.update()

    prev = ft.IconButton("chevron_left", tooltip="Предыдущий месяц", on_click=lambda e: move(-1))
    nxt = ft.IconButton("chevron_right", tooltip="Следующий месяц", on_click=lambda e: move(1))
    draw()
    dialog = ft.AlertDialog(
        title=ui.title("Период анализа", 18), on_dismiss=cleanup, scrollable=True,
        inset_padding=ft.padding.all(12), content_padding=ft.padding.symmetric(horizontal=16, vertical=8),
        content=ft.Column([
            label, ui.muted("Выберите один день или начало и конец периода."),
            ft.Row([prev, month, nxt]),
            ft.Row([ft.Text(name, expand=True, text_align="center", size=12, color=ui.MUTED)
                    for name in "Пн Вт Ср Чт Пт Сб Вс".split()], spacing=2), days,
        ], width=320, tight=True),
        actions=[ft.TextButton("Отмена", on_click=lambda e: page.close(dialog)),
                 ft.FilledButton("Применить", on_click=submit)])
    page.open(dialog)
