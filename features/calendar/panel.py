from calendar import Calendar
from collections import Counter
from datetime import date, timedelta
from pathlib import Path
import flet as ft
from features.calendar import export
from shell import ui

MONTHS = "Январь Февраль Март Апрель Май Июнь Июль Август Сентябрь Октябрь Ноябрь Декабрь".split()


def select(rows, kind, query="", period="", day="", today=None):
    today = today or date.today()
    monday = today + timedelta(days=7 - today.weekday())
    result = []
    for row in rows:
        stamp = date.fromisoformat(row["date"][:10])
        if (
            row["kind"] != kind
            or query.strip().casefold() not in (row["place"] + " " + row["text"]).casefold()
        ):
            continue
        if day and stamp.isoformat() != day:
            continue
        if period == "next" and not monday <= stamp < monday + timedelta(days=7):
            continue
        if period == "past" and row["level"] != "past":
            continue
        if period == "future" and row["level"] == "past":
            continue
        result.append(row)
    return result


def share(view, rows, file):
    page = view.app_page
    try:
        view.account.user()
        if not file:
            page.set_clipboard(export.summary(rows))
            ui.snack(page, "Скопированы даты и типы без переписки.")
        elif page.web:
            page.launch_url(export.issue(export.ical(rows)), web_window_name="_self")
        else:
            from uuid import uuid4

            path = Path.home() / ("TG-Radar-" + uuid4().hex[:8] + ".ics")
            with path.open("xb") as f:
                f.write(export.ical(rows))
            ui.snack(page, "Сохранено в " + str(path))
    except Exception as err:
        ui.report_error(page, err)


class Agenda:
    def __init__(self):
        self.query = ""
        self.period = "future"
        self.day = ""
        self.month = date.today().replace(day=1)
        self.show = False
        self.important = False
        self.limit = 25

    def calendar(self, view, rows):
        counts = Counter(r["date"][:10] for r in rows)

        def shift(delta):
            self.month = (self.month + timedelta(days=32 if delta > 0 else -1)).replace(day=1)
            view.refresh()

        def choose(stamp):
            self.day = "" if self.day == stamp else stamp
            self.limit = 25
            view.refresh()

        def cell(day):
            key = day.isoformat()
            active = key == self.day
            return ft.Container(
                ft.Column(
                    [
                        ft.Text(
                            str(day.day), weight="bold", size=13, color=ui.ON_TEAL if active else ui.NAVY
                        ),
                        ft.Text(
                            str(counts[key]) if counts[key] else "·",
                            size=11,
                            color=ui.ON_TEAL if active else ui.TEAL,
                        ),
                    ],
                    spacing=0,
                    horizontal_alignment="center",
                ),
                expand=True,
                alignment=ft.alignment.center,
                bgcolor=ui.TEAL if active else None,
                opacity=1 if day.month == self.month.month else 0.35,
                border_radius=10,
                height=44,
                on_click=lambda _: choose(key),
            )

        return ui.card(
            ft.Column(
                [
                    ft.Row(
                        [
                            ft.IconButton("chevron_left", on_click=lambda _: shift(-1)),
                            ui.title(f"{MONTHS[self.month.month - 1]} {self.month.year}", 16),
                            ft.IconButton("chevron_right", on_click=lambda _: shift(1)),
                        ],
                        alignment="center",
                    ),
                    ft.Row(
                        [
                            ft.Text(s, expand=True, text_align="center", size=12)
                            for s in "Пн Вт Ср Чт Пт Сб Вс".split()
                        ],
                        spacing=2,
                    ),
                    *[
                        ft.Row([cell(d) for d in week], spacing=2)
                        for week in Calendar().monthdatescalendar(self.month.year, self.month.month)
                    ],
                    ui.muted("Под числом — количество дат. Нажмите на день для отбора."),
                ],
                spacing=4,
            ),
            padding=10,
        )

    def build(self, view, kind):
        def apply(**kwargs):
            self.limit = 25
            self.day = ""
            for key, val in kwargs.items():
                setattr(self, key, val)
            view.refresh()

        def more(_):
            self.limit += 25
            view.refresh()

        all_rows = view.reader().deadlines(not self.important, True)
        rows = select(all_rows, kind, self.query, self.period)
        visible = select(rows, kind, day=self.day) if self.day else rows
        field = view.field(
            label="Тема или текст поста",
            value=self.query,
            width=245,
            on_submit=lambda _: apply(query=field.value),
        )
        controls = [
            ft.Row(
                [
                    field,
                    ft.FilledButton("Найти", icon="search", on_click=lambda _: apply(query=field.value)),
                    ft.TextButton("Сбросить", on_click=lambda _: apply(query="", period="", important=False)),
                ],
                wrap=True,
            ),
            ft.Row(
                [
                    *[
                        ft.Chip(
                            label=ft.Text(label),
                            selected=self.period == key,
                            on_select=lambda _, k=key: apply(period=k),
                        )
                        for key, label in [
                            ("future", "Предстоящие"),
                            ("next", "Следующая неделя"),
                            ("past", "Прошедшие"),
                            ("", "Все даты"),
                        ]
                    ],
                    ft.Chip(
                        label=ft.Text("Только важные"),
                        selected=self.important,
                        on_select=lambda _: apply(important=not self.important),
                    ),
                    ft.OutlinedButton(
                        "Календарь", icon="calendar_month", on_click=lambda _: apply(show=not self.show)
                    ),
                ],
                wrap=True,
            ),
        ]
        if self.show:
            controls.append(self.calendar(view, rows))
        if self.day:
            controls.append(ft.TextButton(self.day + "  ×", on_click=lambda _: apply()))
        if visible:
            controls.extend(
                [
                    ft.Row(
                        [
                            ui.title(f"Найдено · {len(visible)}", 16),
                            ft.TextButton(
                                "Копировать даты",
                                icon="content_copy",
                                on_click=lambda _: share(view, visible, False),
                            ),
                            ft.OutlinedButton(
                                "Скачать .ics", icon="download", on_click=lambda _: share(view, visible, True)
                            ),
                        ],
                        wrap=True,
                    ),
                    ui.muted(
                        "Экспорт всей выборки. В ICS попадут названия чатов или тем. Сверяйте сроки с исходным постом."
                    ),
                ]
            )
            controls.extend(view.deadline_row(d) for d in visible[: self.limit])
            if len(visible) > self.limit:
                controls.append(ft.OutlinedButton("Показать ещё", on_click=more))
        else:
            controls.append(
                ui.empty_state(
                    "Нет дат по этим условиям. Для старого экспорта выберите «Все даты».",
                    "Снять фильтры дат",
                    lambda _: apply(period="", query="", important=False),
                )
            )
        return view.column(controls)
