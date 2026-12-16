import flet as ft

from features.insights import telegram_report
from features.insights.viz_charts import short_date
from core.context import Account, SessionExpired
from shell.ui import (GREEN, RED, AMBER, card, empty_state, error_state, error_text, hint, is_dark, muted,
                      report_error, snack, title)

MODES = {"summary": "Сводка", "single": "Одной картинкой"}
STATUS = {"sent": ("отправлено", GREEN), "failed": ("ошибка", RED), "sending": ("идёт отправка", AMBER),
          "new": ("в очереди", AMBER)}


class VizView(ft.Container):
    """
    Статистика: период, ключевые цифры, четыре графика, сравнение последнего дня со средним
    и отправка дайджеста в Telegram
    """

    def __init__(self, page: ft.Page, account: Account):
        super().__init__(expand=True, alignment=ft.alignment.top_left)
        self.app_page = page
        self.account = account
        self.active = False
        self.sending = False
        options = account.radar().options()
        self.days = options.STATS_DAYS
        self.periods = sorted(set([self.days, *options.VIZ_PERIODS]))
        self.mode = "summary"
        self.stats = None
        self.load_version = 0
        self.spinner = ft.ProgressRing(width=28, height=28)
        self.toggles = ft.Row(spacing=8, wrap=True, run_spacing=8)
        self.result = ft.Column(spacing=14)
        self.status_text = muted("", 13)
        self.send_button = ft.FilledButton("Отправить в Telegram", icon="send", disabled=True,
                                           on_click=lambda e: self.app_page.run_thread(self.send))
        self.journal = ft.Column(spacing=6)
        self.build_toggles()
        self.content = ft.Column([
            ft.Row([title("Статистика"), ft.Container(expand=True),
                    ft.IconButton("refresh", tooltip="Обновить графики", on_click=lambda e: self.load())]),
            hint("Активность в чатах за выбранный период. «Сводка» показывает ключевые цифры и отдельные графики, "
                 "«Одной картинкой» — все четыре графика вместе."),
            self.toggles, self.spinner, self.result,
            card(ft.Column([
                ft.Text("Дайджест в Telegram", size=15, weight=ft.FontWeight.W_600),
                muted("Бот отправит график и ключевые цифры в чат, заданный в настройках сервера. Тот же отчёт за тот же день "
                      "повторно не отправляется.", 13),
                ft.Row([self.send_button, self.status_text], spacing=12, wrap=True),
                self.journal,
            ], spacing=8)),
        ], spacing=14, expand=True, scroll=ft.ScrollMode.AUTO)

    # ---------- жизненный цикл ----------
    def did_mount(self):
        self.active = True
        self.app_page.run_thread(self.load)

    def will_unmount(self):
        self.active = False
        self.load_version += 1

    # ---------- переключатели ----------
    def build_toggles(self):
        def chip(label, selected, on_click):
            button = ft.FilledButton if selected else ft.OutlinedButton
            return button(label, on_click=on_click)

        self.toggles.controls = [
            *[chip(f"{days} дн.", days == self.days, lambda e, d=days: self.pick_period(d))
              for days in self.periods],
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
        if self.stats is not None:
            self.result.controls = self.render_stats(self.stats)
        self.update()

    # ---------- загрузка ----------
    def load(self):
        if not self.active:
            return
        self.load_version += 1
        version, days = self.load_version, self.days
        self.stats = None
        self.result.controls = []
        self.send_button.disabled = True
        self.spinner.visible = True
        self.update()
        try:
            stats = self.account.radar().stats(dark=is_dark(self.app_page), days=days)
            if version != self.load_version or not self.active:
                return
            self.render_journal()
            controls = self.render_stats(stats)
        except SessionExpired as error:
            if self.active and version == self.load_version:
                report_error(self.app_page, error)
            return
        except Exception as error:
            stats = None
            controls = [error_state(error_text(error), lambda e: self.load())]
        if self.active and version == self.load_version:
            self.stats = stats
            self.send_button.disabled = self.sending or stats is None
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
            cards.append(self.kpi_card("Пик по дням", short_date(kpi["peak_day"]["day"]),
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
        comparison = f"на {abs(diff)} {word} среднего" if diff else "на уровне среднего"
        icon = "trending_up" if diff > 0 else "trending_down" if diff < 0 else "trending_flat"
        return card(ft.Row([
            ft.Icon(icon, color=GREEN if diff > 0 else RED if diff < 0 else None),
            ft.Column([
                ft.Text(f"{short_date(bench['day'])}: {bench['count']} сообщений — {comparison}",
                        size=15, weight=ft.FontWeight.W_600),
                muted(f"Среднее за остальные дни периода: {bench['average']}", 13)], spacing=2, expand=True),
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
            when = f"{short_date(item['updated_at'])} {item['updated_at'][11:16]}"
            line = [ft.Text(f"{when}  ·  {item['report_key']}", size=13),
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
        if self.sending or not self.active or self.stats is None:
            return
        days = self.stats["days"]
        self.sending = True
        self.send_button.disabled = True
        self.update()
        try:
            result = self.account.radar().send_report(days)
            if not self.active:
                return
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
            self.send_button.disabled = self.stats is None
            if self.active:
                try:
                    self.render_journal()
                except SessionExpired:
                    self.app_page.go("/login")
                except Exception as error:
                    self.journal.controls = [error_state(error_text(error), lambda e: self.load())]
                self.update()
