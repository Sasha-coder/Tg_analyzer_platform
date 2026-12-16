import flet as ft

from core.context import Account
from features.profile.profile_panel import ProfilePanel
from features.profile.profile_view import ProfileView
from features.radar.radar_view import RadarView
from features.ai.neural_view import neural_view
from features.alerts.reminder_view import ReminderView, ReminderBanner
from features.insights.viz_view import VizView
from shell import ui
from features.folders.view import FolderView
from features.settings.view import SettingsView
from features.guide.view import guide

MENU = [
    ("Радар", "radar", "/dashboard/radar", RadarView),
    ("Папки чатов", "folder_open", "/dashboard/folders", FolderView),
    ("Импорт и профиль", "file_upload_outlined", "/dashboard/profile", ProfileView),
    ("Анализ ИИ", "auto_awesome", "/dashboard/neural", neural_view),
    ("Напоминания", "notifications_active", "/dashboard/reminder", ReminderView),
    ("Статистика", "insights", "/dashboard/viz", VizView),
    ("Настройки", "tune", "/dashboard/settings", SettingsView),
    ("Руководство", "help_outline", "/dashboard/guide", guide),
]
OTHER_ROUTES = {"/dashboard/profile": ProfileView}
SIDEBAR_TEXT = "#C9D3E3"


COMPACT_WIDTH = 700  # уже этого (телефон ~375 px) меню прячется за кнопку ☰
TOP_BAR_HEIGHT = 56


def is_compact(page: ft.Page) -> bool:
    return bool(page.width) and page.width < COMPACT_WIDTH


class DashboardView(ft.Stack):
    """
    Рабочая область.
    Широкий экран: слева меню, справа содержимое раздела, внизу слева круглая кнопка профиля.
    Узкий экран (телефон): сверху строка с кнопкой ☰, названием раздела и профилем,
    меню выезжает слева поверх содержимого и закрывается выбором раздела или тапом мимо
    """

    def __init__(self, page: ft.Page, user: dict, account: Account):
        super().__init__()
        self.app_page = page
        self.user = user
        self.account = account
        self.expand = True
        self.menu_width = 232
        self.active_route = "/dashboard/radar" if page.route == "/dashboard/radar/deadlines" else page.route
        self.banner = ReminderBanner(page, account, self.refresh_reminders)
        self.compact = is_compact(page)

        pad = 14 if self.compact else 28
        self.content_area = ft.Container(
            content=self.route_to_view(self.active_route),
            expand=True,
            padding=ft.padding.only(left=pad, right=pad, top=16 if self.compact else 22, bottom=16),
        )
        self.menu = ft.Container(
            width=self.menu_width,
            bgcolor=ui.SIDEBAR,
            padding=ft.padding.only(top=18, left=10, right=10, bottom=16 if self.compact else 76),
            content=ft.Column(
                [
                    ft.Row(
                        [
                            ft.Icon("radar", color="#68E5CC", size=28),
                            ft.Text(
                                "TG Radar", size=20, weight=ft.FontWeight.W_700, color="white", expand=True
                            ),
                            *(
                                [
                                    ft.IconButton(
                                        "close",
                                        icon_color=SIDEBAR_TEXT,
                                        tooltip="Закрыть меню",
                                        on_click=lambda e: self.close_overlays(),
                                    )
                                ]
                                if self.compact
                                else []
                            ),
                        ]
                    ),
                    ft.Container(height=15),
                    *[self.menu_button(label, icon, route) for label, icon, route, _ in MENU],
                ],
                spacing=6,
                scroll="auto",
            ),
        )
        paper = ft.Container(content=self.content_area, expand=True, bgcolor=ui.palette(page)["PAPER"])

        self.profile_panel = ProfilePanel(page, user, account, on_close=self.close_panel)
        avatar = ft.CircleAvatar(
            content=ft.Text(self.initials(), size=14, weight=ft.FontWeight.BOLD, color=ui.ON_TEAL),
            bgcolor=ui.TEAL,
            radius=18 if self.compact else 22,
        )
        # слой под панелями: тап мимо закрывает меню и профиль; на телефоне ещё и затемняет экран
        self.dismiss_layer = ft.Container(
            top=0,
            left=0,
            right=0,
            bottom=0,
            visible=False,
            bgcolor="#66000000" if self.compact else None,
            on_click=lambda e: self.close_overlays(),
        )

        if self.compact:
            self.menu.left, self.menu.top, self.menu.bottom, self.menu.visible = 0, 0, 0, False
            self.profile_panel_container = ft.Container(
                content=self.profile_panel, right=8, top=TOP_BAR_HEIGHT + 4, visible=False
            )
            self.profile_button = ft.Container(
                content=avatar, on_click=self.toggle_panel, tooltip="Профиль", border_radius=20
            )
            top_bar = ft.Container(
                height=TOP_BAR_HEIGHT,
                bgcolor=ui.SIDEBAR,
                padding=ft.padding.symmetric(horizontal=6),
                content=ft.Row(
                    [
                        ft.IconButton("menu", icon_color="white", tooltip="Меню", on_click=self.open_menu),
                        ft.Text(
                            self.section_title(),
                            size=17,
                            weight=ft.FontWeight.W_600,
                            color="white",
                            expand=True,
                            no_wrap=True,
                            overflow=ft.TextOverflow.ELLIPSIS,
                        ),
                        self.profile_button,
                        ft.Container(width=6),
                    ],
                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                ),
            )
            main_area = ft.Column([top_bar, paper], spacing=0, expand=True)
            self.controls = [
                ft.Container(content=main_area, top=0, left=0, right=0, bottom=0),
                self.dismiss_layer,
                self.menu,
                self.profile_panel_container,
            ]
        else:
            self.profile_panel_container = ft.Container(
                content=self.profile_panel, left=12, bottom=72, visible=False
            )
            self.profile_button = ft.Container(
                content=avatar,
                left=12,
                bottom=12,
                on_click=self.toggle_panel,
                tooltip="Профиль",
                border_radius=24,
            )
            main_row = ft.Row(
                [self.menu, paper], expand=True, spacing=0, vertical_alignment=ft.CrossAxisAlignment.STRETCH
            )
            self.controls = [
                ft.Container(content=main_row, top=0, left=0, right=0, bottom=0),
                self.dismiss_layer,
                self.profile_panel_container,
                self.profile_button,
            ]

        self.controls.insert(1, self.banner)

    def refresh_reminders(self, items):
        view = self.content_area.content
        if isinstance(view, ReminderView):
            view.render(items)
            view.update()
        elif isinstance(view, RadarView) and view.tabs.selected_index in (0, 2, 3):
            view.refresh()

    def section_title(self) -> str:
        for label, _, route, _ in MENU:
            if route == self.active_route:
                return label
        return "Профиль" if self.active_route == "/dashboard/profile" else "TG Radar"

    def open_menu(self, e):
        self.profile_panel_container.visible = False
        self.menu.visible = self.dismiss_layer.visible = True
        self.update()

    def close_overlays(self):
        self.menu.visible = not self.compact
        self.close_panel()

    def navigate(self, route: str):
        if self.compact:
            self.menu.visible = self.dismiss_layer.visible = False
            self.update()
        self.app_page.go(route)

    def initials(self) -> str:
        words = (self.user["display_name"] or self.user["login"]).split()
        return "".join(word[0].upper() for word in words[:2]) or "?"

    def menu_button(self, label: str, icon: str, route: str) -> ft.Container:
        active = self.active_route == route
        return ft.Container(
            content=ft.Row(
                [
                    ft.Icon(icon, size=19, color="white" if active else SIDEBAR_TEXT),
                    ft.Text(
                        label,
                        size=14,
                        color="white" if active else SIDEBAR_TEXT,
                        weight=ft.FontWeight.W_600 if active else ft.FontWeight.W_400,
                    ),
                ],
                spacing=12,
            ),
            padding=ft.padding.symmetric(horizontal=12, vertical=10),
            border_radius=13,
            ink=True,
            bgcolor=ui.palette(self.app_page)["SIDEBAR_ACTIVE"] if active else None,
            border=ft.border.only(left=ft.BorderSide(3, ui.TEAL if active else "transparent")),
            on_click=lambda e: self.navigate(route),
        )

    def toggle_panel(self, e):
        if self.profile_panel_container.visible:
            self.close_panel()
        else:
            if self.compact:
                self.menu.visible = False
            self.dismiss_layer.visible = self.profile_panel_container.visible = True
            self.update()

    def close_panel(self):
        self.dismiss_layer.visible = self.profile_panel_container.visible = False
        self.update()

    def route_to_view(self, route: str):
        for _, _, menu_route, factory in MENU:
            if route == menu_route:
                if factory in (RadarView, ReminderView):
                    return factory(self.app_page, self.account, self.banner.changed)
                return factory(self.app_page, self.account)
        if route in OTHER_ROUTES:
            return OTHER_ROUTES[route](self.app_page, self.account)
        return RadarView(self.app_page, self.account)
