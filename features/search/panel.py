"""In-place search overlay. The underlying Radar tab stays mounted."""

import asyncio
import re
import flet as ft

from core.context import SessionExpired
from features.search.query import KINDS, Search, first_assignment, normalize, terms
from shell import ui

SORT = {"auto": "Авто", "new": "Сначала новые", "old": "Сначала старые", "score": "По важности"}


def excerpt(text, query):
    text = " ".join((text or "").split())
    folded = normalize(text)
    hits = [folded.find(w) for group in terms(query) for w in group if w in folded]
    start = max(min(hits, default=0) - 44, 0)
    return ("…" if start else "") + ui.short(text[start:], 175)


def highlight(text, query):
    chunks = [w for group in terms(query) for w in group if w]
    if not chunks:
        return ft.Text(text, size=14)
    pattern = "|".join(re.escape(w).replace("е", "[её]") for w in sorted(chunks, key=len, reverse=True))
    parts = re.split("(" + pattern + ")", text, flags=re.IGNORECASE)
    strong = ft.TextStyle(weight="bold", color=ui.TEAL, bgcolor="#200DAD96")
    return ft.Text(
        spans=[ft.TextSpan(part, style=strong if i % 2 else None) for i, part in enumerate(parts)], size=14
    )


class SearchPanel:
    def __init__(self, view):
        self.view = view
        self.host = view.app_page
        self.version = 0
        self.more_filters = ft.TextButton("Фильтры", icon="tune", on_click=self.filters)
        self.field = ft.TextField(
            hint_text="Поиск по архиву",
            prefix_icon="search",
            expand=True,
            bgcolor=ui.SURFACE,
            border_color=ui.LINE,
            border_radius=24,
            dense=True,
            on_focus=self.open,
            on_click=self.open,
            on_change=self.typing,
            on_submit=self.refresh,
        )
        self.toggle = ft.IconButton("tune", tooltip="Фильтры поиска", on_click=self.filters)
        self.close_button = ft.IconButton(
            "close", tooltip="Закрыть поиск", visible=False, on_click=self.close
        )
        self.bar = ft.Row([self.field, self.toggle, self.close_button], expand=True, spacing=1)
        self.kind = ft.Dropdown(
            label="Тип сообщения",
            value="all",
            dense=True,
            width=174,
            options=[ft.dropdown.Option(k, v) for k, v in KINDS.items()],
            on_change=self.refresh,
        )
        self.order = ft.Dropdown(
            label="Сортировка",
            value="auto",
            dense=True,
            width=184,
            options=[ft.dropdown.Option(k, v) for k, v in SORT.items()],
            on_change=self.refresh,
        )
        self.chat = ft.Dropdown(
            label="Чат в папке", value="all", width=218, dense=True, menu_height=250, on_change=self.refresh
        )
        self.set_chats()
        self.author = ft.TextField(
            label="Автор", width=155, dense=True, on_change=self.typing, on_submit=self.refresh
        )
        self.start = ft.TextField(
            label="Посты с",
            hint_text="ДД.ММ.ГГГГ",
            width=145,
            dense=True,
            on_submit=self.refresh,
            on_change=self.typing,
        )
        self.end = ft.TextField(
            label="По",
            hint_text="ДД.ММ.ГГГГ",
            width=145,
            dense=True,
            on_submit=self.refresh,
            on_change=self.typing,
        )
        self.important = ft.Checkbox(label="Только важные", value=False, on_change=self.refresh)
        self.extra = ft.Container(
            ft.Row([self.chat, self.author, self.start, self.end, self.important], wrap=True, run_spacing=14),
            visible=False,
            padding=ft.padding.only(top=6, bottom=4),
        )
        self.caption = ft.Text(size=13, color=ui.TEAL, weight="bold", expand=True)
        self.counter = ft.Row([], spacing=1)
        self.results = ft.Column(spacing=8)
        self.scroll = ft.Column(
            [
                ft.Container(height=2),
                ft.Row(
                    [
                        self.kind,
                        self.order,
                        self.more_filters,
                        ft.TextButton("Сбросить", on_click=self.reset),
                    ],
                    wrap=True,
                    run_spacing=12,
                ),
                self.extra,
                ft.Divider(height=1, color=ui.LINE),
                ft.Row([self.caption, self.counter], spacing=2),
                self.results,
            ],
            expand=True,
            scroll="auto",
            spacing=12,
        )
        self.layer = ft.Container(
            self.scroll,
            visible=False,
            top=0,
            left=0,
            right=0,
            bottom=0,
            padding=16,
            bgcolor=ui.SURFACE,
            border=ft.border.all(1, ui.LINE),
            border_radius=18,
            shadow=ft.BoxShadow(blur_radius=16, color="#120B354C", offset=ft.Offset(0, 5)),
        )

    def set_chats(self):
        self.chat.value = "all"
        self.chat.options = [ft.dropdown.Option("all", "Все в папке")] + [
            ft.dropdown.Option(str(cid), f"{ui.short(name, 20)} · {cid}")
            for cid, name, folder, _ in self.view.items
            if self.view.folder is None or folder == self.view.folder
        ]

    def folder_changed(self):
        self.set_chats()
        if self.layer.visible:
            self.refresh()

    def open(self, _=None):
        if not self.layer.visible:
            self.refresh()

    def filters(self, _):
        self.extra.visible = not (self.layer.visible and self.extra.visible)
        self.refresh()

    def close(self, _=None):
        self.version += 1
        self.layer.visible = self.close_button.visible = False
        self.clear_fields()
        self.toggle.tooltip = "Фильтры поиска"
        self.toggle.icon_color = ui.TEAL
        self.view.rescore_button.visible = True
        self.view.update()

    def clear_fields(self):
        self.field.value = ""
        self.kind.value = self.chat.value = "all"
        self.order.value = "auto"
        self.author.value = self.start.value = self.end.value = ""
        self.extra.visible = self.important.value = False

    def reset(self, _):
        self.clear_fields()
        self.refresh()

    def typing(self, e):
        self.refresh(delay=0.28)

    def use_example(self, text, kind):
        self.clear_fields()
        self.field.value = text
        self.kind.value = kind
        self.refresh()

    def tips(self):
        return [
            ft.Container(
                ft.Column(
                    [
                        ft.Row([ft.Icon("lightbulb_outline", color=ui.TEAL), ui.title("Как искать", 16)]),
                        ft.Text(
                            "Введите слова из текста, темы, названия чата или имени автора в любом порядке. Вверху можно сменить папку.",
                            size=14,
                        ),
                        ft.Text(
                            "23.09 найдёт дату публикации или дату из поста. #42 откроет выдачу по номеру поста в архиве. Фильтры работают и без запроса.",
                            size=13,
                            color=ui.MUTED,
                        ),
                        ft.Row(
                            [
                                ft.OutlinedButton(label, on_click=lambda _, t=t, k=k: self.use_example(t, k))
                                for label, t, k in [
                                    ("Первое задание", "первое задание", "deadline"),
                                    ("Встречи", "встреча", "event"),
                                    ("Все дедлайны", "", "deadline"),
                                    ("Переносы", "", "change"),
                                ]
                            ],
                            wrap=True,
                        ),
                    ],
                    spacing=10,
                ),
                padding=16,
                bgcolor=ui.palette(self.host)["PAPER"],
                border_radius=14,
            )
        ]

    def refresh(self, _=None, *, delay=0, number=0):
        self.version += 1
        self.layer.visible = self.close_button.visible = True
        self.view.rescore_button.visible = False
        version = self.version
        self.counter.controls = []
        self.caption.value = "Ищем…"
        if not delay:
            self.results.controls = [ft.ProgressBar(height=2, color=ui.TEAL)]
        q = Search(
            text=(self.field.value or "").strip(),
            kind=self.kind.value,
            order=self.order.value,
            chat=None if self.chat.value == "all" else int(self.chat.value),
            author=self.author.value or "",
            start=self.start.value or "",
            end=self.end.value or "",
            important=bool(self.important.value),
            page=number,
        )
        count = sum(bool(v) for v in [q.chat is not None, q.author, q.start, q.end, q.important])
        self.toggle.icon_color = ui.TEAL if count else ui.MUTED
        self.toggle.tooltip = f"Дополнительные фильтры · {count}"
        self.more_filters.text = f"Фильтры · {count}" if count else "Фильтры"
        if not self.view.page:
            return
        self.view.update()
        self.host.run_task(self.load, version, q, self.view.folder, delay)

    async def load(self, version, q, folder, delay):
        await asyncio.sleep(delay)
        if version != self.version or not self.layer.page:
            return

        def fetch():
            return self.view.account.radar().filtered(folder).find_posts(q)

        try:
            rows = await asyncio.to_thread(fetch)
            if version != self.version or not self.layer.page:
                return
            total = rows[0]["total"] if rows else 0
            limit = self.view.opts.LIST_LIMIT
            start = q.page * limit
            self.caption.value = f"{start + 1}–{start + len(rows)} из {total}" if total else "Нет совпадений"
            if q.order == "auto" and not first_assignment(q.text):
                self.caption.value += "   ·   Сначала новые" if total else ""
            if total > limit or q.page:
                self.counter.controls = [
                    ft.IconButton(
                        "chevron_left",
                        tooltip="Назад",
                        disabled=q.page == 0,
                        on_click=lambda _: self.refresh(number=q.page - 1),
                    ),
                    ft.IconButton(
                        "chevron_right",
                        tooltip="Далее",
                        disabled=start + len(rows) >= total,
                        on_click=lambda _: self.refresh(number=q.page + 1),
                    ),
                ]
            cards = [self.card(row, q.text) for row in rows] or [
                ui.empty_state(
                    "Проверьте папку, диапазон дат или оставьте меньше слов.", "Сбросить поиск", self.reset
                )
            ]
            if q.kind == "change":
                cards.insert(
                    0,
                    ui.muted(
                        "Отбор по словам о переносе, продлении или отмене. Проверяйте актуальный срок в посте."
                    ),
                )
            if q == Search():
                cards = self.tips() + [ui.title("Последние сообщения", 15)] + cards
            if first_assignment(q.text) and q.order == "auto":
                cards.insert(
                    0,
                    ui.muted(
                        "Авто · Сначала посты со сроком, от старых к новым. Сверьте номер задания по тексту."
                    ),
                )
            self.results.controls = cards
        except Exception as err:
            if version != self.version or not self.layer.page:
                return
            if isinstance(err, SessionExpired):
                self.host.go("/login")
                return
            self.caption.value = "Поиск не выполнен"
            self.results.controls = [ui.error_state(ui.error_text(err), self.refresh)]
        if version == self.version and self.layer.page:
            self.layer.update()
            if not delay:
                self.scroll.scroll_to(offset=0, duration=1)

    def card(self, row, query):
        place = " / ".join(x for x in (row["chat_name"], row["topic"]) if x)
        line = f"{row['date'][:16]}   ·   {row['sender']}   ·   #{row['id']}"
        content = [
            ft.Text(place, size=13, weight="bold", color=ui.TEAL, max_lines=2, overflow="ellipsis"),
            ui.muted(line),
            highlight(excerpt(row["text"], query) or "Без текста", query),
        ]
        for key, label in [("deadline", "Срок"), ("event", "Событие")]:
            if row[key]:
                content.append(ft.Text(f"{label}  ·  {row[key]}", size=13, weight="w600", color=ui.TEAL))
        if row["dates_count"] and not row["open_dates"]:
            content.append(ui.muted("Закрыто · пост сохранён в архиве"))
        elif row["dates_count"] > 1:
            content.append(ui.muted(f"Дат в посте · {row['dates_count']}. Откройте, чтобы увидеть все."))
        return ft.Container(
            ft.Row(
                [
                    ft.Column(content, spacing=4, expand=True),
                    ui.score_badge(row["score"]),
                    ft.Icon("chevron_right", color=ui.MUTED, size=18),
                ],
                spacing=8,
            ),
            on_click=lambda _: self.view.open_message(row["id"]),
            ink=True,
            border=ft.border.all(1, ui.LINE),
            padding=13,
            border_radius=12,
        )
