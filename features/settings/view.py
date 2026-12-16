import json
from threading import Lock
import flet as ft
from main import RadarError
from shell import ui
from features.settings import preferences as prefs


def slider(label, value, low, high, done=None):
    caption = ft.Text(f"{label}  ·  {value}", weight="w600", size=13)

    def show(e):
        caption.value = f"{label}  ·  {round(e.control.value)}"
        caption.update()

    def commit(e):
        # Flet may emit change_end before it synchronizes control.value on a single click.
        e.control.value = round(float(e.data))
        if done:
            done(e)
        else:
            show(e)

    bar = ft.Slider(
        min=low,
        max=high,
        divisions=high - low,
        value=value,
        round=0,
        label="{value}",
        on_change=show,
        on_change_end=commit,
    )
    return ft.Column([caption, bar], spacing=0, width=255), bar


class SettingsView(ft.Column):
    def __init__(self, page, account):
        super().__init__(expand=True, spacing=14)
        self.host = page
        self.account = account
        self.lock = Lock()
        self.form = ft.Column(expand=True, scroll="auto", spacing=16)
        self.status = ft.Text(size=13)
        self.button = ft.FilledButton("Сохранить", icon="check", on_click=self.save)
        self.controls = [
            ui.title("Настройки"),
            ft.Row([self.button, ft.TextButton("Вернуть стандартные", on_click=self.reset)], wrap=True),
            self.status,
            self.form,
        ]
        self.build_fields(account.radar().options())

    def reset(self, _):
        self.build_fields(prefs.options({}))
        self.status.value = "Стандартные значения в форме. Нажмите «Сохранить», чтобы применить."
        self.update()

    def build_fields(self, values):
        self.fields = {}
        self.weights = {}

        def group(title, children):
            return ui.card(ft.Column([ui.title(title, 17), *children], spacing=14))

        def field(k):
            value = getattr(values, k)
            label = prefs.LABELS[k]
            if isinstance(value, bool):
                control = ft.Switch(label=label, value=value)
            else:
                multi = isinstance(value, dict)
                if multi:
                    value = json.dumps(value, ensure_ascii=False, indent=2)
                    label += " · JSON"
                elif isinstance(value, (list, tuple)):
                    value = ", ".join(map(str, value))
                    label += " · через запятую"
                control = ft.TextField(
                    label=label,
                    value=str(value or ""),
                    dense=True,
                    multiline=multi,
                    min_lines=3 if multi else 1,
                    max_lines=8 if multi else 1,
                )
            self.fields[k] = control
            return control

        bars = []
        for key, (low, high, label) in prefs.RANGES.items():
            box, self.fields[key] = slider(label, getattr(values, key), low, high)
            bars.append(box)
        weights = []
        for key, label in prefs.WEIGHT_NAMES.items():
            box, self.weights[key] = slider(label, values.WEIGHTS[key], -20, 20)
            weights.append(box)
        self.form.controls = [
            ui.hint(
                "Настройки действуют в вашем аккаунте. При сохранении пересчитываются баллы. "
                "Выбор чатов, авторство, подписи и распознавание дат действуют для новых сообщений. Старые сроки и напоминания сохраняются."
            ),
            group("Важность и выдача", [ft.Row(bars[:5], wrap=True)]),
            group(
                "Профиль и импорт",
                [field(k) for k in list(prefs.LABELS)[:7]]
                + [
                    ui.muted(
                        "Пустой список групп включает все группы. Telegram ID из полного экспорта имеет приоритет."
                    )
                ],
            ),
            group("Сроки и правила", [ft.Row(bars[5:13], wrap=True)]),
            group(
                "Вес каждого признака",
                [
                    ui.muted("Ноль отключает признак. Отрицательные значения снижают оценку."),
                    ft.Row(weights, wrap=True),
                ],
            ),
            group(
                "Словари и подписи",
                [
                    ui.muted(
                        "В словарях укажите целые веса от −20 до 20. В шаблонах JSON удваивайте обратный слеш."
                    ),
                    *[field(k) for k in list(prefs.LABELS)[7:]],
                ],
            ),
            group("Графики и длина текста", [ft.Row(bars[13:], wrap=True)]),
            ui.hint(
                "Оформление и ключ Yandex доступны в профиле. Путь базы, ключи сервера, форматы SQLite и параметры терминала общие для установки."
            ),
            ft.OutlinedButton("Открыть профиль", on_click=lambda _: self.host.go("/dashboard/profile")),
        ]

    def collect(self):
        values = {"WEIGHTS": {k: round(c.value) for k, c in self.weights.items()}}
        for k, control in self.fields.items():
            x = control.value
            try:
                if k in prefs.RANGES:
                    x = round(x)
                elif k == "MY_USER_ID":
                    x = int(x) if x.strip() else None
                elif k in ("TOPIC_WEIGHTS", "KEYWORDS"):
                    x = json.loads(x)
                elif k in ("MY_NAMES", "VIP_SENDERS", "WATCH_CHATS", "NOISE_WORDS", "VIZ_PERIODS"):
                    x = [s.strip() for s in x.split(",") if s.strip()]
                    if k == "VIZ_PERIODS":
                        x = list(map(int, x))
                values[k] = x
            except (ValueError, RecursionError):
                raise RadarError(f"Проверьте формат поля «{prefs.LABELS[k]}».") from None
        return values

    def save(self, _):
        if not self.lock.acquire(False):
            return
        try:
            self.button.disabled = True
            self.status.value = "Пересчитываем оценки…"
            self.update()
            n = prefs.save(self.account.radar(), self.collect())
            self.status.value = f"Сохранено. Пересчитано сообщений — {n}."
            self.status.color = ui.TEAL
        except Exception as err:
            self.status.color = ui.RED
            ui.report_error(self.host, err, lambda msg: setattr(self.status, "value", msg))
        finally:
            self.lock.release()
            self.button.disabled = False
            if self.page:
                self.update()
