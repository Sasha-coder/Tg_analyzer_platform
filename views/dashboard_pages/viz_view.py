import flet as ft

import config
import telegram_report
from context import Account, SessionExpired
from views.ui import (GREEN, RED, AMBER, card, empty_state, error_state, error_text, hint, is_dark, muted,
                      report_error, snack, title)

MODES = {"summary": "Сводка", "single": "Одной картинкой"}
STATUS = {"sent": ("отправлено", GREEN), "failed": ("ошибка", RED), "sending": ("идёт отправка", AMBER),
          "new": ("в очереди", AMBER)}


class VizView(ft.Column):
    """
    Визуализация: период, ключевые цифры, четыре графика, сравнение последнего дня со средним
    и отправка дайджеста в Telegram
    """

    def __init__(self, page: ft.Page, account: Account):
        super().__init__(spacing=14, expand=True, scroll=ft.ScrollMode.AUTO)
        self.app_page = page
        self.account = account
        self.active = False
        self.sending = False
        self.days = config.STATS_DAYS if config.STATS_DAYS in config.VIZ_PERIODS else config.VIZ_PERIODS[-1]
        self.mode = "summary"
        self.stats = None
        self.spinner = ft.ProgressRing(width=28, height=28)
        self.toggles = ft.Row(spacing=8, wrap=True, run_spacing=8)
        self.result = ft.Column(spacing=14)
        self.status_text = muted("", 13)
        self.send_button = ft.FilledButton("Отправить в Telegram", icon="send",
                                           on_click=lambda e: self.app_page.run_thread(self.send))
        self.journal = ft.Column(spacing=6)
        self.build_toggles()
        self.controls = [
            ft.Row([title("Визуализация"), ft.Container(expand=True),
                    ft.IconButton("refresh", tooltip="Обновить графики", on_click=lambda e: self.load())]),
            hint("Активность в чатах за выбранный период. «Сводка» показывает ключевые цифры и отдельные графики, "
                 "«Одной картинкой» — все четыре графика вместе."),
            self.toggles, self.spinner, self.result,
            card(ft.Column([
                ft.Text("Дайджест в Telegram", size=15, weight=ft.FontWeight.W_600),
                muted("Бот пришлёт в ваш чат график и ключевые цифры. Тот же отчёт за тот же день "
                      "повторно не отправляется.", 13),
                ft.Row([self.send_button, self.status_text], spacing=12, wrap=True),
                self.journal,
            ], spacing=8)),
        ]

    # ---------- жизненный цикл ----------
    def did_mount(self):
        self.active = True
        self.app_page.run_thread(self.load)

    def will_unmount(self):
        self.active = False

    # ---------- переключатели ----------
    def build_toggles(self):
        def chip(label, selected, on_click):
            button = ft.FilledButton if selected else ft.OutlinedButton
            return button(label, on_click=on_click)

        self.toggles.controls = [
            *[chip(f"{days} дн.", days == self.days, lambda e, d=days: self.pick_period(d))
              for days in config.VIZ_PERIODS],
            ft.Container(width=12),
            *[chip(label, key == self.mode, lambda e, k=key: self.pick_mode(k)) for key, label in MODES.items()],
        ]

    def pick_period(self, days: int):
        if days == self.days:
            return
        self.days = days
        self.build_toggles()
        self.load()

    def pick_mode(self, mode: str):
        if mode == self.mode:
            return
        self.mode = mode
        self.build_toggles()
        self.result.controls = self.render_stats(self.stats)
        self.update()

    # ---------- загрузка ----------
    def load(self):
        if not self.active:
            return
        self.spinner.visible = True
        self.update()
        try:
            self.stats = self.account.radar().stats(dark=is_dark(self.app_page), days=self.days)
            controls = self.render_stats(self.stats)
            self.render_journal()
        except SessionExpired as error:
            if self.active:
                report_error(self.app_page, error)
            return
        except Exception as error:
            controls = [error_state(error_text(error), lambda e: self.load())]
        if self.active:
            self.result.controls = controls
            self.spinner.visible = False
            self.update()

    # ---------- отрисовка ----------
    @staticmethod
    def kpi_card(label: str, value: str, note: str = "") -> ft.Container:
        return card(ft.Column([muted(label, 12),
                               ft.Text(value, size=20, weight=ft.FontWeight.W_700, max_lines=2,
                                       overflow=ft.TextOverflow.ELLIPSIS),
                               muted(note, 12)], spacing=2), width=210)

    def kpi_row(self, stats: dict) -> ft.Control:
        kpi, days = stats["kpi"], stats["days"]
        cards = [self.kpi_card("Сообщений", str(kpi["total"]), f"за {days} дн."),
                 self.kpi_card("Важных", str(kpi["important"]), f"{kpi['important_pct']}% от всех")]
        if kpi["peak_day"]:
            cards.append(self.kpi_card("Пик по дням", kpi["peak_day"]["day"][5:],
                                       f"{kpi['peak_day']['count']} сообщений"))
        if kpi["peak_hour"]:
            cards.append(self.kpi_card("Пик по часам", f"{kpi['peak_hour']['hour']:02d}:00",
                                       f"{kpi['peak_hour']['count']} сообщений"))
        if kpi["top_place"]:
            cards.append(self.kpi_card("Главный чат или тема", kpi["top_place"]["name"],
                                       f"{kpi['top_place']['count']} сообщений"))
        if kpi["top_sender"]:
            cards.append(self.kpi_card("Самый активный участник", kpi["top_sender"]["name"],
                                       f"{kpi['top_sender']['count']} сообщений"))
        return ft.Row(cards, wrap=True, spacing=12, run_spacing=12)

    @staticmethod
    def benchmark_card(bench: dict) -> ft.Control:
        diff = bench["diff"]
        word = "больше" if diff > 0 else "меньше"
        return card(ft.Row([
            ft.Icon("trending_up" if diff > 0 else "trending_down", color=GREEN if diff > 0 else RED),
            ft.Column([
                ft.Text(f"{bench['day'][5:]}: {bench['count']} сообщений — на {abs(diff)} {word} среднего",
                        size=15, weight=ft.FontWeight.W_600),
                muted(f"Среднее за остальные дни периода: {bench['average']}", 13)], spacing=2),
        ], spacing=12))

    def render_stats(self, stats):
        if stats is None:
            return [empty_state("Нет данных для графиков. Сначала загрузите экспорт в профиле.",
                                "Открыть профиль", lambda e: self.app_page.go("/dashboard/profile"))]
        controls = []
        if self.mode == "summary":
            controls.append(self.kpi_row(stats))
        if stats["benchmark"]:
            controls.append(self.benchmark_card(stats["benchmark"]))
        if self.mode == "summary":
            for name in ("days", "hours", "places", "senders"):
                controls.append(card(ft.Image(src_base64=stats["charts"][name], fit=ft.ImageFit.CONTAIN), padding=8))
        else:
            controls.append(card(ft.Image(src_base64=stats["png"], fit=ft.ImageFit.CONTAIN), padding=8))
        return controls

    # ---------- Telegram ----------
    def render_journal(self):
        rows = []
        for item in self.account.radar().report_history():
            label, color = STATUS.get(item["status"], (item["status"], None))
            line = [ft.Text(f"{item['updated_at'][5:16]}  ·  {item['report_key']}", size=13),
                    ft.Text(label, size=13, color=color, weight=ft.FontWeight.W_600),
                    muted(f"попыток: {item['attempts']}", 12)]
            if item["telegram_message_id"]:
                line.append(muted(f"сообщение №{item['telegram_message_id']}", 12))
            rows.append(ft.Row(line, spacing=10, wrap=True))
            if item["error"]:
                rows.append(ft.Text(item["error"], size=12, color=RED))
        self.journal.controls = ([muted("Журнал отправок", 12), *rows] if rows
                                 else [muted("Отправок пока не было.", 12)])
        if not telegram_report.configured():
            self.status_text.value = "Telegram не настроен: задайте TG_BOT_TOKEN и TG_REPORT_CHAT_ID."
        else:
            self.status_text.value = ""

    def send(self):
        if self.sending or not self.active:
            return
        self.sending = True
        self.send_button.disabled = True
        self.update()
        try:
            result = self.account.radar().send_report(self.days)
            status = result["status"]
            if status == "sent":
                snack(self.app_page, f"Отправлено в Telegram (сообщение №{result['message_id']}).")
            elif status == "duplicate":
                snack(self.app_page, f"Этот отчёт уже отправлен (сообщение №{result['message_id']}). "
                                     "Повторно не отправляем.")
            elif status == "busy":
                snack(self.app_page, "Отправка уже идёт. Подождите минуту и проверьте журнал.", error=True)
            else:
                snack(self.app_page, result["error"], error=True)
        except SessionExpired as error:
            report_error(self.app_page, error)
            return
        except Exception as error:
            snack(self.app_page, error_text(error), error=True)
        finally:
            self.sending = False
            self.send_button.disabled = False
            if self.active:
                try:
                    self.render_journal()
                except Exception:
                    pass
                self.update()
