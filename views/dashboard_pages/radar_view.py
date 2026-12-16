from datetime import datetime, timedelta

import flet as ft

import config
from context import Account, SessionExpired
from views.dashboard_pages.reminder_view import display_time, edit_reminder
from views.ui import (GREEN, KIND_LABELS, LEVEL_COLORS, LEVEL_LABELS, LINE, NAVY, RED, SURFACE, TEAL, card,
                      empty_state, error_state, error_text, hint, message_list, muted, report_error, short, snack, title)


class RadarView(ft.Column):
    """
    Основной функционал проекта: те же команды, что в терминале (day, important, deadlines, unanswered,
    search, senders, rescore), только в виде вкладок
    """
    TABS = ["Сводка дня", "Важное", "Дедлайны", "Без ответа", "Поиск", "Участники"]
    SEARCH_EXAMPLES = ["дедлайн", "экзамен", "перенос", "ведомость", "ДЗ"]

    def __init__(self, page: ft.Page, account: Account, changed=None):
        super().__init__(expand=True, spacing=12)
        self.app_page = page
        self.account = account
        self.reminders_changed = changed or self.refresh
        self.day_query = None
        self.important_days = str(config.IMPORTANT_DEFAULT_DAYS)
        self.deadlines_all = False
        self.deadlines_past = True
        self.deadline_error = ""
        self.search_query = ""

        self.body = ft.Container(expand=True)
        initial = 2 if page.route == "/dashboard/radar/deadlines" else 0
        self.tabs = ft.Tabs(scrollable=True, height=50, selected_index=initial,
                            animation_duration=150, on_change=self.on_tab,
                            tabs=[ft.Tab(text=name) for name in self.TABS])
        self.rescore_button = ft.IconButton("refresh", tooltip="Пересчитать оценки (после правки config.py)",
                                            on_click=self.rescore)
        totals = self.account.radar().totals()
        if totals is None:
            subtitle = "В базе пока нет сообщений"
        else:
            subtitle = (f"{totals['messages']} сообщений из {totals['chats']} чат(ов), "
                        f"с {totals['first']} по {totals['last']}")
        summary = muted(subtitle, 13)
        summary.expand = True
        header = ft.Row([title("Радар"), summary, self.rescore_button], spacing=12,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER)
        if totals is None:
            self.controls = [header, empty_state(
                "Загрузите экспорт чата из Telegram Desktop (result.json) в профиле — и здесь появится сводка.",
                "Открыть профиль", lambda e: page.go("/dashboard/profile"))]
            return
        self.controls = [header, self.tabs, self.body]
        self.body.content = self.build_tab(initial)

    # ---------- переключение ----------
    def build_tab(self, index: int) -> ft.Control:
        try:
            return [self.tab_day, self.tab_important, self.tab_deadlines,
                    self.tab_unanswered, self.tab_search, self.tab_senders][index]()
        except SessionExpired:
            raise
        except Exception as error:
            return self.column([error_state(error_text(error), lambda e: self.refresh())])

    def on_tab(self, e):
        self.deadline_error = ""
        self.refresh()

    def refresh(self):
        if self.body not in self.controls:
            return
        try:
            self.body.content = self.build_tab(self.tabs.selected_index)
        except SessionExpired as error:
            report_error(self.app_page, error)
            return
        self.body.update()

    def column(self, controls: list) -> ft.Column:
        # Отступ нужен для плавающих подписей полей в прокручиваемой колонке.
        return ft.Column([ft.Container(height=8), *controls], spacing=10, expand=True, scroll=ft.ScrollMode.AUTO)

    def field(self, **kwargs) -> ft.TextField:
        return ft.TextField(dense=True, content_padding=ft.padding.symmetric(horizontal=12, vertical=10), **kwargs)

    def heading(self, text: str) -> ft.Text:
        return ft.Text(text, size=16, weight=ft.FontWeight.W_600, color=NAVY)

    # ---------- подробности и пересчёт ----------
    def open_message(self, ref: int):
        try:
            msg = self.account.radar().message(ref)
        except Exception as error:
            report_error(self.app_page, error)
            return
        if msg is None:
            snack(self.app_page, "Сообщение недоступно или больше не существует.", error=True)
            return
        reasons = msg["reasons"] or ["ни один фильтр не сработал"]
        controls = [muted(f"{msg['place']}  ·  {msg['sender']}  ·  {msg['date']}"),
                    ft.Text(msg["text"] or "(без текста)", selectable=True),
                    ft.Container(height=4), self.heading("Почему такая оценка"),
                    *[ft.Text(f"•  {reason}", size=13) for reason in reasons]]
        if msg["deadlines"]:
            controls.append(self.heading("Найденные даты"))
            controls += [ft.Text(f"{d['date']}  ({KIND_LABELS.get(d['kind'], d['kind'])}): «{d['raw']}»", size=13)
                         for d in msg["deadlines"]]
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
            shifted = datetime.strptime(day, config.DAY_FORMAT) + timedelta(days=delta)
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
            summary = self.account.radar().day_summary(self.day_query)
        except ValueError:
            summary, error = None, "Не понял дату. Примеры: 22.10, 22.10.2026"
        field = self.field(label="Дата", value=self.day_query or (summary["day_label"] if summary else ""),
                           width=150, on_submit=lambda e: self.go_day(e.control.value), hint_text="22.10")
        controls = [hint("Что писали в выбранный день, что из этого важное, какие даты нашлись в сообщениях "
                         "и какие вопросы ждут вашего ответа. Стрелки листают дни, дату можно ввести вручную "
                         "в формате 22.10 или 22.10.2026."), ft.Row([
            ft.IconButton("chevron_left", tooltip="Предыдущий день", disabled=summary is None,
                          on_click=lambda e: self.shift_day(summary["day"], -1)),
            field,
            ft.IconButton("chevron_right", tooltip="Следующий день", disabled=summary is None,
                          on_click=lambda e: self.shift_day(summary["day"], 1)),
            ft.OutlinedButton("Показать", on_click=lambda e: self.go_day(field.value)),
            ft.Text(error, color=RED, size=13),
        ], spacing=4, wrap=True, vertical_alignment=ft.CrossAxisAlignment.CENTER)]
        if summary is None:
            return self.column(controls)

        controls.append(ft.Text(f"Сводка за {summary['day_label']}: {summary['total']} сообщений",
                                size=15, color=NAVY))
        if not summary["places"]:
            controls.append(empty_state("В этот день сообщений нет"))
            return self.column(controls)

        biggest = max(p["total"] for p in summary["places"])
        place_rows = [ft.Row([ft.Text(short(p["place"], config.PLACE_WIDTH + 15), size=13, expand=True),
                              muted(f"{p['total']} / {p['important']} важных", 12)])
                      for p in summary["places"]]
        bars = []
        for p, row in zip(summary["places"], place_rows, strict=True):
            bars.append(ft.Column([row, ft.ProgressBar(value=p["total"] / biggest, color=TEAL, bgcolor=LINE,
                                                       height=5)], spacing=3))
        controls += [self.heading("Где писали"), card(ft.Column(bars, spacing=10)),
                     self.heading("Важное")]
        controls += message_list(summary["important"], "Ничего важного", self.open_message)
        if summary["deadlines"]:
            controls += [self.heading("Новые даты из сообщений этого дня")]
            controls += [self.deadline_row(d, with_done=False) for d in summary["deadlines"]]
        if summary["unanswered"]:
            controls += [self.heading("Ждут моего ответа")]
            controls += message_list(summary["unanswered"], "", self.open_message)
        return self.column(controls)

    # ---------- важное ----------
    def set_important_days(self, e):
        self.important_days = e.control.value
        self.refresh()

    def tab_important(self) -> ft.Control:
        field = self.field(label="За сколько дней", value=self.important_days, width=160,
                           keyboard_type=ft.KeyboardType.NUMBER, on_submit=self.set_important_days)
        controls = [
            hint(f"Сообщения, набравшие не меньше {config.IMPORTANT_SCORE} баллов за выбранное число дней. "
                 f"Список показывает до {config.LIST_LIMIT} сообщений, начиная с самых важных."),
            ft.Row([field, ft.OutlinedButton("Показать", on_click=lambda e: (
                setattr(self, "important_days", field.value), self.refresh()))],
                spacing=8, vertical_alignment=ft.CrossAxisAlignment.CENTER),
        ]
        try:
            days = int(self.important_days)
        except ValueError:
            days = 0
        if not 1 <= days <= config.MAX_IMPORTANT_DAYS:
            controls.append(ft.Text(f"Введите число дней от 1 до {config.MAX_IMPORTANT_DAYS}", color=RED, size=13))
            return self.column(controls)
        controls += message_list(self.account.radar().important(days), f"За {days} дн. важного нет", self.open_message)
        return self.column(controls)

    # ---------- дедлайны ----------
    def deadline_row(self, d: dict, with_done: bool = True) -> ft.Container:
        color = LEVEL_COLORS[d["level"]]
        head = f"{d['date']}  ·  {KIND_LABELS.get(d['kind'], d['kind'])}  ·  {LEVEL_LABELS[d['level']]}"
        details = ft.Column([
            ft.Text(head, size=13, weight=ft.FontWeight.W_600, color=NAVY),
            muted(short(d["place"], 70)),
            ft.Text(short(d["text"], config.TEXT_WIDTH + 30), size=13),
        ], spacing=4, expand=True)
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
            details.controls.append(ft.OutlinedButton(
                label, icon="notifications_active" if when else "notifications_none",
                tooltip="Изменить напоминание" if when else "Напомнить мне",
                on_click=lambda _: edit_reminder(self.app_page, self.account, d, self.reminders_changed),
            ))
        if with_done:
            controls.append(ft.IconButton("check_circle_outline", tooltip="Отметить выполненным", icon_color=GREEN,
                                          on_click=lambda e, i=d["id"]: self.mark_done(i)))
        return ft.Container(ft.Row(controls, vertical_alignment=ft.CrossAxisAlignment.START, spacing=12),
                            padding=12, bgcolor=SURFACE, border_radius=8, border=ft.border.all(1, LINE))

    def mark_done(self, deadline_id: int):
        try:
            closed = self.account.radar().done(deadline_id)
        except Exception as error:
            report_error(self.app_page, error)
            return
        self.deadline_error = "" if closed else "Дедлайн недоступен или уже закрыт."
        if not closed:
            self.refresh()
        else:
            self.reminders_changed()
            snack(self.app_page, f"Готово ✓ (отмечено дат из этого сообщения: {closed})")

    def toggle(self, name: str, value: bool):
        setattr(self, name, value)
        self.refresh()

    def legend(self) -> ft.Control:
        items = [("urgent", f"срочно: меньше {config.URGENT_DAYS} дн."), ("soon", f"скоро: меньше {config.SOON_DAYS} дн."),
                 ("later", "позже"), ("past", "уже прошёл")]
        return ft.Row([ft.Row([ft.Container(width=10, height=10, border_radius=5, bgcolor=LEVEL_COLORS[key]),
                               muted(text, 12)], spacing=6) for key, text in items], spacing=16, wrap=True)

    def tab_deadlines(self) -> ft.Control:
        rows = self.account.radar().deadlines(self.deadlines_all, self.deadlines_past)
        controls = [hint("Даты и сроки из сообщений. Галочка отмечает дедлайн выполненным. Переключатель "
                         "«Из всех сообщений» показывает также даты из сообщений с низкой оценкой."),
                    self.legend(), ft.Row([
            ft.Switch(label="Из всех сообщений", value=self.deadlines_all,
                      on_change=lambda e: self.toggle("deadlines_all", e.control.value)),
            ft.Switch(label="Показывать прошедшие", value=self.deadlines_past,
                      on_change=lambda e: self.toggle("deadlines_past", e.control.value)),
        ], spacing=20, wrap=True)]
        if self.deadline_error:
            controls.append(ft.Text(self.deadline_error, color=RED, size=13))
        if not rows:
            controls.append(empty_state("Дедлайнов нет. Прошедшие скрыты — включите «Показывать прошедшие»."
                                        if not self.deadlines_past else "Дедлайнов нет"))
        controls += [self.deadline_row(d) for d in rows]
        return self.column(controls)

    # ---------- без ответа ----------
    def tab_unanswered(self) -> ft.Control:
        description = hint("Вопросы, адресованные вам по упоминанию, имени или ответу на ваше сообщение. "
                           "Любое ваше более позднее сообщение в том же чате и теме считается ответом.")
        return self.column([description, *message_list(
            self.account.radar().unanswered(),
            "Все вопросы отвечены. Если вы ждали здесь вопрос, проверьте MY_USER_ID и MY_NAMES в config.py.",
            self.open_message)])

    # ---------- поиск ----------
    def run_search(self, value: str):
        self.search_query = value or ""
        self.refresh()

    def tab_search(self) -> ft.Control:
        query = self.search_query.strip()
        field = self.field(label="Поиск по сообщениям", value=self.search_query, width=360, autofocus=True,
                           prefix_icon="search", hint_text="например: экзамен, 15.12, фамилия",
                           on_submit=lambda e: self.run_search(e.control.value))
        buttons = [ft.FilledButton("Найти", icon="search", on_click=lambda e: self.run_search(field.value))]
        if query:
            buttons.append(ft.TextButton("Очистить", on_click=lambda e: self.run_search("")))
        controls = [hint("Поиск по тексту сообщений вашего архива без учёта регистра. "
                         f"Показываются самые свежие совпадения, до {config.LIST_LIMIT}."),
                    ft.Row([field, *buttons], spacing=8, wrap=True, vertical_alignment=ft.CrossAxisAlignment.CENTER)]
        if not query:
            examples = ft.Row([ft.OutlinedButton(word, on_click=lambda e, w=word: self.run_search(w))
                               for word in self.SEARCH_EXAMPLES], spacing=8, wrap=True)
            controls.append(card(ft.Column([
                self.heading("Примеры запросов"), examples,
                muted("Даты ищите так, как они написаны в чате. Имя автора найдётся, если оно упомянуто в тексте.", 13),
            ], spacing=8)))
            return self.column(controls)
        results = self.account.radar().search(query)
        if results:
            note = f"Найдено: {len(results)}"
            if len(results) >= config.LIST_LIMIT:
                note += f". Показаны последние {config.LIST_LIMIT} совпадений"
            controls.append(muted(note, 13))
        controls += message_list(results, f"По запросу «{query}» ничего не найдено. Попробуйте часть слова.",
                                 self.open_message)
        return self.column(controls)

    # ---------- участники ----------
    def tab_senders(self) -> ft.Control:
        rows = [ft.DataRow(cells=[
            ft.DataCell(ft.Text(short(s["name"], config.NAME_WIDTH + 10))),
            ft.DataCell(ft.Text(s["id"], selectable=True)),
            ft.DataCell(ft.Text(str(s["total"]))),
            ft.DataCell(ft.Text(str(s["important"]))),
            ft.DataCell(ft.Text("админ" if s["admin"] else "")),
        ]) for s in self.account.radar().senders()]
        table = ft.DataTable(
            columns=[ft.DataColumn(ft.Text("Имя")), ft.DataColumn(ft.Text("id")),
                     ft.DataColumn(ft.Text("Сообщений"), numeric=True), ft.DataColumn(ft.Text("Важных"), numeric=True),
                     ft.DataColumn(ft.Text("Роль"))], rows=rows)
        return self.column([hint("ID участника можно добавить в VIP_SENDERS в config.py. "
                                 "После этого нажмите «Пересчитать оценки»."), card(table, padding=8)])
