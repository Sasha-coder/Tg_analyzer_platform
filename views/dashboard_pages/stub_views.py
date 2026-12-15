import flet as ft

from views import ui
from views.ui import card, muted, title


class StubView(ft.Column):
    """
    Заглушка раздела: что здесь будет в следующей версии
    """

    def __init__(self, heading: str, icon: str, summary: str, plans: list[str]):
        super().__init__(spacing=14, expand=True, scroll=ft.ScrollMode.AUTO)
        self.controls = [
            ft.Row([ft.Icon(icon, color=ui.TEAL, size=28), title(heading)], spacing=10),
            ft.Text("Раздел в разработке", size=13, color=ui.TEAL, weight=ft.FontWeight.W_600),
            card(ft.Column([
                ft.Text(summary, size=14, color=ui.NAVY),
                ft.Container(height=4),
                ft.Text("Что планируется", size=13, weight=ft.FontWeight.W_600, color=ui.NAVY),
                *[muted(f"•  {item}", 13) for item in plans],
            ], spacing=6), padding=20),
        ]


def neural_view(page=None, account=None):
    return StubView(
        "Нейронка", "auto_awesome",
        "Находит среди сообщений и вложений задания и помогает с ними разобраться.",
        ["определить, что вложение — это задание, а не мем (по описанию и картинке)",
         "распознать файл в текст (OCR) и отправить в локальную или облачную модель",
         "оценить примерное время выполнения задания и сохранить его в базу данных",
         "показать, какие задания из чата модель может решить"])


def parser_view(page=None, account=None):
    return StubView(
        "Парсер", "event_note",
        "Собирает все даты из базы сообщений в наглядный еженедельник.",
        ["вытащить даты из общей базы данных (парсер дат уже есть в filters.py)",
         "показать недельный календарь с дедлайнами и событиями",
         "подставлять время выполнения из раздела «Нейронка» (когда начинать, чтобы успеть)"])
