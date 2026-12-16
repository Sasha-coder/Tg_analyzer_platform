from collections import Counter
import flet as ft
from features.folders.store import Folders
from shell import ui


class FolderView(ft.Column):
    def __init__(self, page, account):
        super().__init__(expand=True, spacing=14)
        self.host = page
        self.store = Folders(account)
        self.name = ft.TextField(
            label="Новая папка", hint_text="Например, Учёба", dense=True, expand=True, on_submit=self.create
        )
        self.query = ft.TextField(
            label="Найти чат", prefix_icon="search", dense=True, on_change=lambda _: self.render_chats()
        )
        self.board = ft.Row(wrap=True)
        self.chats = ft.Row(wrap=True)
        self.controls = [
            ui.title("Папки чатов"),
            ui.muted(
                "Перетащите чат на папку или нажмите на него и выберите папку. Изменения сохраняются сразу.",
                14,
            ),
            ft.Row([self.name, ft.FilledButton("Создать", icon="add", on_click=self.create)]),
            ft.Column([self.board, self.query, self.chats], scroll="auto", expand=True, spacing=16),
        ]
        self.render()

    def create(self, _):
        self.change("create", name=self.name.value or "")

    def change(self, action, **kwargs):
        try:
            self.store.change(action, **kwargs)
            if action == "create":
                self.name.value = ""
            self.render()
            self.update()
            ui.snack(self.host, "Сохранено" if action != "delete" else "Папка удалена. Чаты сохранены.")
        except Exception as err:
            ui.report_error(self.host, err)

    def dialog(self, heading, body, buttons):
        def choose(fn):
            self.host.close(box)
            if fn:
                fn()

        box = ft.AlertDialog(
            title=ft.Text(heading),
            content=body,
            scrollable=True,
            actions=[
                ft.TextButton(label, on_click=lambda _, f=fn: choose(f))
                for label, fn in [("Отмена", None), *buttons]
            ],
        )
        self.host.open(box)

    def edit(self, key, delete=False):
        name = ft.TextField(label="Название", value=self.names[key])
        if delete:
            self.dialog(
                "Удалить папку?",
                ft.Text("Все её чаты перейдут в «Без папки»."),
                [("Удалить", lambda: self.change("delete", folder=key))],
            )
        else:
            self.dialog(
                "Переименовать",
                name,
                [("Сохранить", lambda: self.change("rename", folder=key, name=name.value))],
            )

    def pick(self, chat, title):
        self.dialog(
            title,
            ft.Text("Куда переместить чат?"),
            [(v, lambda k=k: self.change("move", folder=k, chat=chat)) for k, v in self.names.items()],
        )

    def target(self, key, name, count):
        def drop(event):
            source = self.host.get_control(event.src_id)
            if isinstance(source, ft.Draggable):
                self.change("move", folder=key, chat=source.data)

        def highlight(active):
            panel.bgcolor = ft.Colors.PRIMARY_CONTAINER if active else ui.SURFACE
            panel.update()

        actions = [
            ft.IconButton("edit_outlined", tooltip="Переименовать", on_click=lambda _: self.edit(key)),
            ft.IconButton("delete_outline", tooltip="Удалить папку", on_click=lambda _: self.edit(key, True)),
        ]
        panel = ft.Container(
            ft.Column(
                [
                    ft.Row(
                        [
                            ft.Icon("folder_outlined" if key else "inbox", color=ui.TEAL),
                            ft.Text(str(count), weight="bold", expand=True),
                            *(actions if key else []),
                        ],
                        spacing=0,
                        height=40,
                    ),
                    ft.Text(name, weight="bold", max_lines=2, overflow="ellipsis", tooltip=name),
                ],
                spacing=5,
            ),
            bgcolor=ui.SURFACE,
            border_radius=16,
            border=ft.border.all(1, ui.LINE),
            width=218,
            height=114,
            padding=12,
        )
        return ft.DragTarget(
            panel,
            group="chat",
            on_accept=drop,
            on_will_accept=lambda _: highlight(True),
            on_leave=lambda _: highlight(False),
        )

    def render(self):
        names, self.items = self.store.snapshot()
        self.names = {0: "Без папки", **names}
        counts = Counter(item[2] for item in self.items)
        self.board.controls = [self.target(k, v, counts[k]) for k, v in self.names.items()]
        self.render_chats(False)

    def render_chats(self, update=True):
        controls = []
        for chat, name, key, n in self.items:
            if (self.query.value or "").strip().casefold() not in name.casefold():
                continue
            tile = ft.Container(
                ft.Row(
                    [
                        ft.Icon("drag_indicator", color=ui.MUTED),
                        ft.Column(
                            [
                                ft.Text(name, weight="w600", max_lines=2, overflow="ellipsis"),
                                ui.muted(f"{self.names[key]} · {n} сообщ. · #{chat}"),
                            ],
                            expand=True,
                            spacing=4,
                        ),
                    ]
                ),
                width=255,
                padding=12,
                bgcolor=ui.SURFACE,
                border_radius=12,
                on_click=lambda _, c=chat, t=name: self.pick(c, t),
            )
            controls.append(
                ft.Draggable(
                    tile,
                    group="chat",
                    data=chat,
                    content_feedback=ft.Container(
                        ft.Text(ui.short(name, 26), color=ui.ON_TEAL),
                        padding=14,
                        bgcolor=ui.TEAL,
                        border_radius=12,
                    ),
                )
            )
        self.chats.controls = controls or [
            ui.muted("Нет чатов. Проверьте поиск или загрузите JSON в разделе «Импорт».")
        ]
        if update:
            self.chats.update()
