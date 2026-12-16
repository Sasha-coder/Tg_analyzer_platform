import flet as ft

from core import context
from shell.ui import RED, card, muted, palette, report_error, title


class LoginView(ft.Container):
    """
    Вход и регистрация. После входа сервер выдаёт токен сессии.
    """

    def __init__(self, page: ft.Page, notice: str = ""):
        super().__init__()
        self.app_page = page
        self.register_mode = False
        self.expand = True
        self.bgcolor = palette(page)["PAPER"]
        self.alignment = ft.alignment.center

        self.name = ft.TextField(label="Имя", visible=False, on_submit=self.submit)
        self.login = ft.TextField(label="Логин", autofocus=True, on_submit=self.submit)
        self.password = ft.TextField(label="Пароль", password=True, can_reveal_password=True, on_submit=self.submit)
        self.password2 = ft.TextField(label="Повторите пароль", password=True, can_reveal_password=True,
                                      visible=False, on_submit=self.submit)
        self.error = ft.Text(notice, color=RED, size=13)
        self.heading = title("Вход в TG Radar")
        self.submit_button = ft.FilledButton("Войти", on_click=self.submit, width=320, height=42)
        self.switch_button = ft.TextButton("Нет аккаунта? Зарегистрироваться", on_click=self.toggle_mode)

        self.content = card(ft.Column([
            ft.Icon("radar",size=40,color=ft.Colors.PRIMARY), self.heading,
            muted("Соберите учебные чаты в папки, найдите сроки и сохраните их в календарь."),
            ft.Container(height=8),
            self.name, self.login, self.password, self.password2,
            self.error,
            self.submit_button,
            self.switch_button,
        ], spacing=10, width=320, tight=True), padding=28)

    def toggle_mode(self, e):
        self.register_mode = not self.register_mode
        self.name.visible = self.password2.visible = self.register_mode
        self.heading.value = "Регистрация" if self.register_mode else "Вход в TG Radar"
        self.submit_button.text = "Создать аккаунт" if self.register_mode else "Войти"
        self.switch_button.text = "Уже есть аккаунт? Войти" if self.register_mode else "Нет аккаунта? Зарегистрироваться"
        self.error.value = ""
        self.update()

    def submit(self, e):
        login, password = self.login.value or "", self.password.value or ""
        try:
            if self.register_mode:
                if password != (self.password2.value or ""):
                    self.show_error("Пароли не совпадают")
                    return
                user, error = context.users.register(login, password, self.name.value or "")
            else:
                user, error = context.users.authenticate(login, password)
            if user is None:
                self.show_error(error)
                return
            context.start_session(self.app_page, user)
        except Exception as error:
            report_error(self.app_page, error, self.show_error)
            return
        self.app_page.go("/dashboard/radar")

    def show_error(self, message: str):
        self.error.value = message
        self.update()
