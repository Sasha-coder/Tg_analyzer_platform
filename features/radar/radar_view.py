from datetime import datetime, timedelta

import flet as ft

from features.calendar.panel import Agenda
from features.settings.view import slider
from features.search.panel import SearchPanel
from features.folders.store import Folders
from core.context import Account, SessionExpired
from features.alerts.reminder_view import display_time, edit_reminder
from shell.ui import (
    GREEN,
    KIND_LABELS,
    LEVEL_COLORS,
    LEVEL_LABELS,
    LINE,
    NAVY,
    RED,
    SURFACE,
    TEAL,
    card,
    empty_state,
    error_state,
    error_text,
    hint,
    message_list,
    muted,
    report_error,
    short,
    snack,
    title,
)


class RadarView(ft.Column):
    """
    Основной функционал проекта: те же команды, что в терминале (day, important, deadlines, unanswered,
    search, senders, rescore), только в виде вкладок
    """

    TABS = ["Сводка дня", "Важное", "Дедлайны", "События", "Без ответа", "Участники"]

    def __init__(self, page: ft.Page, account: Account, changed=None):
        super().__init__(expand=True, spacing=12)
        self.app_page = page
        self.account = account
        self.reminders_changed = changed or self.refresh
        self.day_query = None
        self.opts = account.radar().options()
        self.important_days = self.opts.IMPORTANT_DEFAULT_DAYS
        self.threshold = self.opts.IMPORTANT_SCORE
        self.folder = None
        self.agenda = Agenda()
        self.only_deadlines = False

        self.body = ft.Container(expand=True)
        initial = 2 if page.route == "/dashboard/radar/deadlines" else 0
        self.tabs = ft.Tabs(
            scrollable=True,
            height=50,
            selected_index=initial,
            animation_duration=0,
            on_change=self.on_tab,
            tabs=[ft.Tab(text=name) for name in self.TABS],
        )
        self.rescore_button = ft.IconButton("refresh", tooltip="Пересчитать оценки", on_click=self.rescore)
        totals = self.account.radar().totals()
        if totals is None:
            subtitle = "В базе пока нет сообщений"
        else:
            subtitle = (
                f"Чатов · {totals['chats']}     Сообщений · {totals['messages']}     "
                f"с {totals['first']} по {totals['last']}"
            )
        summary = muted(subtitle, 13)
        summary.expand = True
        header = ft.Row(
            [title("Радар"), summary, self.rescore_button],
            spacing=12,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        )
        if totals is None:
            self.controls = [
                header,
                empty_state(
                    "Загрузите экспорт чата из Telegram Desktop (result.json) в профиле — и здесь появится сводка.",
                    "Открыть профиль",
                    lambda e: page.go("/dashboard/profile"),
                ),
            ]
            return
        names, items = Folders(account).snapshot()
        self.items = items
        self.status = summary
        self.choice = ft.Dropdown(
            label="Папка чатов",
            value="all",
            dense=True,
            width=min(215, max(145, (page.width or 900) - 130)),
            options=[
                ft.dropdown.Option(str(k), v) for k, v in {"all": "Все чаты", 0: "Без папки", **names}.items()
            ],
            on_change=self.select_folder,
        )
        scope_bar = ft.Row(
            [
                ft.Icon("folder_open", color=TEAL),
                self.choice,
                ft.IconButton(
                    "create_new_folder_outlined",
                    tooltip="Управление папками",
                    on_click=lambda _: page.go("/dashboard/folders"),
                ),
            ]
        )
        self.search_panel = SearchPanel(self)
        header.controls = [title("Радар"), self.search_panel.bar, self.rescore_button]
        if page.width and page.width < 700:
            header.controls.pop(0)
        else:
            scope_bar.controls.append(summary)
        workspace = ft.Stack(
            [ft.Column([self.tabs, self.body], expand=True), self.search_panel.layer], expand=True
        )
        self.controls = [header, scope_bar, workspace]
        self.body.content = self.build_tab(initial)

    # ---------- переключение ----------
    def reader(self):
        return self.account.radar().filtered(self.folder)

    def select_folder(self, e):
        self.folder = None if e.control.value == "all" else int(e.control.value)
        self.day_query = None
        items = [x for x in self.items if self.folder is None or x[2] == self.folder]
        self.status.value = f"Чатов · {len(items)}    Сообщений · {sum(x[3] for x in items)}"
        if self.status.page:
            self.status.update()
        self.search_panel.folder_changed()
        self.agenda.day = ""
        self.agenda.limit = 25
        self.refresh()

    def build_tab(self, index: int) -> ft.Control:
        try:
            if self.folder is not None and not any(x[2] == self.folder for x in self.items):
                return self.column(
                    [
                        empty_state(
                            "В этой папке пока нет чатов.",
                            "Распределить чаты",
                            lambda _: self.app_page.go("/dashboard/folders"),
                        )
                    ]
                )
            return [
                self.tab_day,
                self.tab_important,
                lambda: self.agenda.build(self, "deadline"),
                lambda: self.agenda.build(self, "event"),
                self.tab_unanswered,
                self.tab_senders,
            ][index]()
        except SessionExpired:
            raise
        except Exception as error:
            return self.column([error_state(error_text(error), lambda e: self.refresh())])

    def on_tab(self, e):
        self.refresh()

    def refresh(self):
        if not hasattr(self, "search_panel"):
            return
        try:
            self.body.content = self.build_tab(self.tabs.selected_index)
        except SessionExpired as error:
            report_error(self.app_page, error)
            return
        self.body.update()

    def column(self, controls: list) -> ft.Column:
        # Отступ нужен для плавающих подписей полей в прокручиваемой колонке.
        return ft.Column(
            [ft.Container(height=8), *controls], spacing=10, expand=True, scroll=ft.ScrollMode.AUTO
        )

    def field(self, **kwargs) -> ft.TextField:
        return ft.TextField(
            dense=True, content_padding=ft.padding.symmetric(horizontal=12, vertical=10), **kwargs
        )

    def heading(self, text: str) -> ft.Text:
        return ft.Text(text, size=16, weight=ft.FontWeight.W_600, color=NAVY)

    # ---------- подробности и пересчёт ----------
    def open_message(self, ref: int):
        try:
            msg = self.reader().message(ref)
        except Exception as error:
            report_error(self.app_page, error)
            return
        if msg is None:
            snack(self.app_page, "Сообщение недоступно или больше не существует.", error=True)
            return
        reasons = msg["reasons"] or ["ни один фильтр не сработал"]
        controls = [
            muted(f"{msg['place']}  ·  {msg['sender']}  ·  {msg['date']}"),
            ft.Text(msg["text"] or "(без текста)", selectable=True),
            ft.Container(height=4),
            self.heading("Почему такая оценка"),
            *[ft.Text(f"•  {reason}", size=13) for reason in reasons],
        ]
        if msg["deadlines"]:
            controls.append(self.heading("Найденные даты"))
            controls += [
                ft.Text(f"{d['date']}  ({KIND_LABELS.get(d['kind'], d['kind'])}): «{d['raw']}»", size=13)
                for d in msg["deadlines"]
            ]
        dialog = ft.AlertDialog(
            title=ft.Text(f"Сообщение #{msg['id']}  ·  {msg['score']} баллов", size=17),
            content=ft.Container(ft.Column(controls, spacing=6, tight=True), width=520),
            actions=[ft.TextButton("Закрыть", on_click=lambda e: self.app_page.close(dialog))],
            scrollable=True,
        )
        self.app_page.open(dialog)

    def rescore(self, e):
        try:
            log = self.account.radar().rescore()
        except Exception as error:
            report_error(self.app_page, error)
            return
        snack(self.app_page, log)
        self.refresh()

    # ---------- сводка дня ----------
    def shift_day(self, day: str, delta: int):
        try:
            shifted = datetime.strptime(day, self.opts.DAY_FORMAT) + timedelta(days=delta)
        except (OverflowError, ValueError):
            snack(self.app_page, "Выберите другую дату.", error=True)
            return
        self.day_query = shifted.strftime("%d.%m.%Y")
        self.refresh()

    def go_day(self, value: str):
        self.day_query = value
        self.refresh()

    def tab_day(self) -> ft.Control:
        error = ""
        try:
            summary = self.reader().day_summary(self.day_query)
        except ValueError:
            summary, error = None, "Не понял дату. Примеры: 22.10, 22.10.2026"
        field = self.field(
            label="Дата",
            value=self.day_query or (summary["day_label"] if summary else ""),
            width=150,
            on_submit=lambda e: self.go_day(e.control.value),
            hint_text="22.10",
        )
        controls = [
            ft.Row(
                [
                    ft.IconButton(
                        "chevron_left",
                        tooltip="Предыдущий день",
                        disabled=summary is None,
                        on_click=lambda e: self.shift_day(summary["day"], -1),
                    ),
                    field,
                    ft.IconButton(
                        "chevron_right",
                        tooltip="Следующий день",
                        disabled=summary is None,
                        on_click=lambda e: self.shift_day(summary["day"], 1),
                    ),
                    ft.OutlinedButton("Показать", on_click=lambda e: self.go_day(field.value)),
                    ft.Text(error, color=RED, size=13),
                ],
                spacing=4,
                wrap=True,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
            )
        ]
        if summary is None:
            return self.column(controls)

        def metric(label, count, icon):
            return ft.Container(
                ft.Column(
                    [
                        ft.Row(
                            [
                                ft.Icon(icon, color=TEAL, size=18),
                                ft.Text(label, color=NAVY, size=13, weight="w600"),
                            ]
                        ),
                        ft.Text(str(count), size=26, weight="bold"),
                    ]
                ),
                bgcolor=SURFACE,
                padding=16,
                border_radius=16,
                col={"xs": 6, "md": 4},
            )

        controls.append(
            ft.ResponsiveRow(
                [
                    metric("Сообщения", summary["total"], "forum_outlined"),
                    metric("Важные", sum(x["important"] for x in summary["places"]), "star_outline"),
                    metric("Новые даты", len(summary["deadlines"]), "event_outlined"),
                ]
            )
        )
        if not summary["places"]:
            controls.append(empty_state("В этот день сообщений нет"))
            return self.column(controls)

        biggest = max(p["total"] for p in summary["places"])
        place_rows = [
            ft.Row(
                [
                    ft.Text(short(p["place"], self.opts.PLACE_WIDTH + 15), size=13, expand=True),
                    muted(f"{p['total']} / {p['important']} важных", 12),
                ]
            )
            for p in summary["places"]
        ]
        bars = []
        for p, row in zip(summary["places"], place_rows, strict=True):
            bars.append(
                ft.Column(
                    [row, ft.ProgressBar(value=p["total"] / biggest, color=TEAL, bgcolor=LINE, height=5)],
                    spacing=3,
                )
            )
        controls += [
            self.heading("Активность за день"),
            card(ft.Column(bars, spacing=10)),
            self.heading("Важное"),
        ]
        controls += message_list(summary["important"], "Ничего важного", self.open_message)
        if summary["deadlines"]:
            controls += [self.heading("Новые даты из сообщений этого дня")]
            controls += [self.deadline_row(d, with_done=False) for d in summary["deadlines"]]
        if summary["unanswered"]:
            controls += [self.heading("Ждут моего ответа")]
            controls += message_list(summary["unanswered"], "", self.open_message)
        return self.column(controls)

    # ---------- важное ----------
    def filter_deadlines(self, event):
        self.only_deadlines = event.control.value
        self.refresh()

    def tab_important(self):
        def set_value(key, value):
            setattr(self, key, round(value))
            self.refresh()

        def reset(_):
            self.only_deadlines = False
            self.important_days = self.opts.IMPORTANT_DEFAULT_DAYS
            set_value("threshold", self.opts.IMPORTANT_SCORE)

        days = slider(
            "Последние дни",
            self.important_days,
            1,
            max(90, self.important_days),
            lambda e: set_value("important_days", e.control.value),
        )[0]
        score = slider(
            "Баллы от", self.threshold, -10, 30, lambda e: set_value("threshold", e.control.value)
        )[0]
        exact = self.field(label="Дни", width=100, value=str(self.important_days))

        def enter(_):
            if (
                not exact.value.isdecimal()
                or len(exact.value) > 4
                or not 1 <= int(exact.value) <= self.opts.MAX_IMPORTANT_DAYS
            ):
                snack(self.app_page, "Укажите от 1 до 3650 дней.", error=True)
                return
            set_value("important_days", int(exact.value))

        exact.on_submit = enter
        controls = [
            card(
                ft.Column(
                    [
                        ft.Row([days, score], wrap=True),
                        ft.Checkbox(
                            label="Только с дедлайнами",
                            value=self.only_deadlines,
                            on_change=self.filter_deadlines,
                        ),
                        ft.Row(
                            [
                                exact,
                                ft.TextButton("Применить", on_click=enter),
                                ft.TextButton("Сбросить", on_click=reset),
                            ],
                            wrap=True,
                        ),
                        muted(
                            f"За {self.important_days} дн. от последнего сообщения в выборке. До {self.opts.LIST_LIMIT} результатов."
                        ),
                    ]
                )
            )
        ]
        controls += message_list(
            self.reader().important(self.important_days, self.threshold, with_deadline=self.only_deadlines),
            "Попробуйте уменьшить порог баллов или расширить период.",
            self.open_message,
        )
        return self.column(controls)

    # ---------- дедлайны ----------
    def deadline_row(self, d: dict, with_done: bool = True) -> ft.Container:
        color = LEVEL_COLORS[d["level"]]
        head = f"{d['date']}  ·  {KIND_LABELS.get(d['kind'], d['kind'])}  ·  {LEVEL_LABELS[d['level']]}"
        details = ft.Column(
            [
                ft.Text(head, size=13, weight=ft.FontWeight.W_600, color=NAVY),
                muted(short(d["place"], 70)),
                ft.Text(short(d["text"], self.opts.TEXT_WIDTH), size=13, selectable=True),
                ft.TextButton(
                    "Открыть пост",
                    icon="article_outlined",
                    on_click=lambda _: self.open_message(d["message_ref"]),
                ),
            ],
            spacing=4,
            expand=True,
        )
        controls = [
            ft.Container(width=10, height=10, border_radius=5, bgcolor=color, margin=ft.margin.only(top=5)),
            details,
        ]
        if d["level"] != "past":
            when = d.get("remind_at")
            label = "Напомнить " + display_time(when) if when else "Напомнить мне"
            if d.get("mac_key"):
                label += "  ·  На Mac"
            if d.get("push_id"):
                label += "  ·  На устройствах"
            details.controls.append(
                ft.OutlinedButton(
                    label,
                    icon="notifications_active" if when else "notifications_none",
                    tooltip="Изменить напоминание" if when else "Напомнить мне",
                    on_click=lambda _: edit_reminder(self.app_page, self.account, d, self.reminders_changed),
                )
            )
        if with_done:
            controls.append(
                ft.IconButton(
                    "check_circle_outline",
                    tooltip="Закрыть все даты этого поста",
                    icon_color=GREEN,
                    on_click=lambda e, i=d["id"]: self.mark_done(i),
                )
            )
        return ft.Container(
            ft.Row(controls, vertical_alignment=ft.CrossAxisAlignment.START, spacing=12),
            padding=12,
            bgcolor=SURFACE,
            border_radius=8,
            border=ft.border.all(1, LINE),
        )

    def mark_done(self, deadline_id: int):
        try:
            closed = self.account.radar().done(deadline_id)
        except Exception as error:
            report_error(self.app_page, error)
            return

        if not closed:
            snack(self.app_page, "Этот срок уже закрыт или недоступен.", error=True)
            self.refresh()
        else:
            self.reminders_changed()
            snack(self.app_page, f"Готово ✓ (отмечено дат из этого сообщения: {closed})")

    # ---------- без ответа ----------
    def tab_unanswered(self) -> ft.Control:
        description = hint(
            "Вопросы, адресованные вам по упоминанию, имени или ответу на ваше сообщение. "
            "Любое ваше более позднее сообщение в том же чате и теме считается ответом."
        )
        return self.column(
            [
                description,
                *message_list(
                    self.reader().unanswered(),
                    "Все вопросы отвечены. Если вы ждали здесь вопрос, проверьте Telegram ID и имена в настройках.",
                    self.open_message,
                ),
            ]
        )

    # ---------- участники ----------
    def tab_senders(self) -> ft.Control:
        rows = [
            ft.DataRow(
                cells=[
                    ft.DataCell(ft.Text(short(s["name"], self.opts.NAME_WIDTH + 10))),
                    ft.DataCell(ft.Text(s["id"], selectable=True)),
                    ft.DataCell(ft.Text(str(s["total"]))),
                    ft.DataCell(ft.Text(str(s["important"]))),
                    ft.DataCell(ft.Text("админ" if s["admin"] else "")),
                ]
            )
            for s in self.reader().senders()
        ]
        table = ft.DataTable(
            columns=[
                ft.DataColumn(ft.Text("Имя")),
                ft.DataColumn(ft.Text("id")),
                ft.DataColumn(ft.Text("Сообщений"), numeric=True),
                ft.DataColumn(ft.Text("Важных"), numeric=True),
                ft.DataColumn(ft.Text("Роль")),
            ],
            rows=rows,
        )
        return self.column(
            [
                hint(
                    "ID участника можно добавить в список приоритетных авторов в настройках. "
                    "Сохраните изменения для пересчёта."
                ),
                card(ft.Row([table], scroll="auto"), padding=8),
            ]
        )
