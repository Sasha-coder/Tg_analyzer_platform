import logging
import re
import sqlite3

import flet as ft

from core.context import SessionExpired
from main import RadarError

# ---------- темы ----------
# Режим: светлая, тёмная или как в системе. Акцент: цвет кнопок, значков и полос.
# Выбор хранится в браузере (client_storage), поэтому сохраняется между запусками.
THEME_MODES = {"light": "Светлая", "dark": "Тёмная", "system": "Как в системе"}
ACCENTS = {  # ключ: (название, цвет на светлой теме, цвет на тёмной теме)
    "teal": ("Бирюзовая", "#006F69", "#3FB6C0"),
    "blue": ("Синяя", "#2F6FDE", "#6FA0FF"),
    "violet": ("Фиолетовая", "#7B4FD6", "#B08CFF"),
    "green": ("Зелёная", "#2E9A5F", "#5BD08E"),
    "orange": ("Оранжевая", "#D9731E", "#F0A15A"),
}
PALETTES = {
    "light": {"NAVY": "#12243C", "PAPER": "#F2F6FB", "SURFACE": "#FFFFFF", "MUTED": "#667085", "LINE": "#D8DEE6",
              "SIDEBAR": "#12243C", "SIDEBAR_ACTIVE": "#244760", "ON_TEAL": "#FFFFFF"},
    "dark": {"NAVY": "#E6EAF2", "PAPER": "#0F141C", "SURFACE": "#1A222E", "MUTED": "#9AA6B8", "LINE": "#2C3748",
             "SIDEBAR": "#0A0E14", "SIDEBAR_ACTIVE": "#1B2638", "ON_TEAL": "#0F141C"},
}

# Роли цветов разрешаются из темы текущей страницы Flet.
NAVY = ft.Colors.ON_SURFACE
SURFACE = ft.Colors.SURFACE
MUTED = ft.Colors.ON_SURFACE_VARIANT
LINE = ft.Colors.OUTLINE
SIDEBAR = ft.Colors.INVERSE_SURFACE
ON_TEAL = ft.Colors.ON_PRIMARY
TEAL = ft.Colors.PRIMARY

# Цвета статусов одинаково читаются на любой теме
AMBER = "#E3A02F"
RED = "#C8423B"
GREEN = "#3E9B6B"
HIGH_BADGE = "#3B4FB8"

LEVEL_COLORS = {"past": "#9AA3AF", "urgent": RED, "soon": AMBER, "later": GREEN}
LEVEL_LABELS = {"past": "прошёл", "urgent": "срочно", "soon": "скоро", "later": "позже"}
KIND_LABELS = {"deadline": "дедлайн", "event": "событие"}

def saved_theme(page: ft.Page) -> tuple[str, str]:
    mode = page.client_storage.get("theme_mode")
    accent = page.client_storage.get("theme_accent")
    return (mode if mode in THEME_MODES else "light"), (accent if accent in ACCENTS else "teal")


def is_dark(page: ft.Page) -> bool:
    return page.theme_mode == ft.ThemeMode.DARK


def palette(page: ft.Page) -> dict[str, str]:
    return PALETTES["dark" if is_dark(page) else "light"]


def apply_theme(page: ft.Page):
    """
    Читает сохранённый выбор, обновляет палитру и тему страницы
    """
    mode, accent = saved_theme(page)
    dark = mode == "dark" or (mode == "system" and page.platform_brightness == ft.Brightness.DARK)
    page.theme_mode = ft.ThemeMode.DARK if dark else ft.ThemeMode.LIGHT
    colors = palette(page)
    primary = ACCENTS[accent][2 if dark else 1]
    theme = ft.Theme(color_scheme_seed=primary, color_scheme=ft.ColorScheme(
        primary=primary, on_primary=colors["ON_TEAL"], background=colors["PAPER"],
        surface=colors["SURFACE"], on_surface=colors["NAVY"], on_surface_variant=colors["MUTED"],
        outline=colors["LINE"], inverse_surface=colors["SIDEBAR"],
    ))
    page.theme = theme
    page.dark_theme = theme
    page.bgcolor = colors["PAPER"]


def set_theme(page: ft.Page, mode: str = None, accent: str = None):
    """
    Сохранить выбор, применить и перестроить экран
    """
    if mode in THEME_MODES:
        page.client_storage.set("theme_mode", mode)
    if accent in ACCENTS:
        page.client_storage.set("theme_accent", accent)
    apply_theme(page)
    if page.on_route_change is not None:
        page.on_route_change(ft.RouteChangeEvent(route=page.route))
    else:
        page.update()


# ---------- общие элементы ----------
def short(text: str, length: int = 160) -> str:
    text = " ".join(str(text or "").split())
    return text if len(text) <= length else text[:length - 1] + "…"


def card(content, padding: int = 16, expand=None, width=None) -> ft.Container:
    return ft.Container(
        content=content, padding=padding, bgcolor=SURFACE, border_radius=10,
        border=ft.border.all(1, LINE), expand=expand, width=width,
    )


def title(text: str, size: int = 22) -> ft.Text:
    return ft.Text(text, size=size, weight=ft.FontWeight.W_600, color=NAVY)


def muted(text: str, size: int = 12) -> ft.Text:
    return ft.Text(text, size=size, color=MUTED)


def hint(text: str, icon: str = "info_outline") -> ft.Control:
    """
    Строка-пояснение под заголовком вкладки: что здесь показано и как этим пользоваться
    """
    return ft.Row([ft.Icon(icon, size=16, color=MUTED), ft.Text(text, size=13, color=MUTED, expand=True)],
                  spacing=8, vertical_alignment=ft.CrossAxisAlignment.START)


def snack(page: ft.Page, text: str, error: bool = False):
    page.open(ft.SnackBar(ft.Text(text, color="white"), bgcolor=RED if error else SIDEBAR))


def error_text(error: Exception) -> str:
    if isinstance(error, RadarError):
        return str(error)
    if isinstance(error, re.error):
        return "Проверьте регулярные выражения в настройках и повторите действие."
    logging.getLogger(__name__).error("TG Radar operation failed", exc_info=error)
    if isinstance(error, sqlite3.Error):
        code = getattr(error, "sqlite_errorcode", 0) & 0xFF
        if code in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
            return "База данных занята. Подождите несколько секунд и повторите действие."
        return "Нет доступа к базе данных. Проверьте файл базы и повторите действие."
    return "Не удалось выполнить действие. Повторите попытку."


def report_error(page: ft.Page, error: Exception, show=None):
    if isinstance(error, SessionExpired):
        page.go("/login")
    elif show:
        show(error_text(error))
    else:
        snack(page, error_text(error), error=True)


def error_state(text: str, retry) -> ft.Control:
    return card(ft.Column([ft.Text(text, color=RED), ft.OutlinedButton("Повторить", on_click=retry)]))



def empty_state(text: str, action_text: str = None, on_action=None) -> ft.Control:
    controls = [ft.Text(text, color=MUTED)]
    if action_text:
        controls.append(ft.FilledButton(action_text, on_click=on_action))
    return ft.Container(
        content=ft.Column(controls, spacing=12, horizontal_alignment=ft.CrossAxisAlignment.START),
        padding=ft.padding.symmetric(vertical=24),
    )


def score_badge(score) -> ft.Container:
    return ft.Container(
        content=ft.Text(str(score if score is not None else "–"), size=13, weight=ft.FontWeight.W_700,
                        color="white" if (score or 0) >= 8 else ON_TEAL),
        width=34, height=34, border_radius=17, alignment=ft.alignment.center,
        bgcolor=TEAL if (score or 0) < 8 else HIGH_BADGE, tooltip="Баллы важности",
    )


def message_card(msg: dict, on_open) -> ft.Container:
    """
    Одно сообщение: баллы, где и кто написал, текст. Клик открывает подробности (почему оценка такая)
    """
    header = f"{msg['place']}  ·  {msg['sender']}  ·  {msg['date']}"
    return ft.Container(
        content=ft.Row([
            score_badge(msg["score"]),
            ft.Column([
                muted(header),
                ft.Text(short(msg["text"]) or "(без текста)", size=14, color=NAVY),
            ], spacing=3, expand=True),
        ], vertical_alignment=ft.CrossAxisAlignment.START, spacing=12),
        padding=12, bgcolor=SURFACE, border_radius=8, border=ft.border.all(1, LINE),
        on_click=lambda e, ref=msg["id"]: on_open(ref), ink=True,
    )


def message_list(messages: list, empty_text: str, on_open) -> list[ft.Control]:
    if not messages:
        return [empty_state(empty_text)]
    return [message_card(m, on_open) for m in messages]
