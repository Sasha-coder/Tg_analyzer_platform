from collections import Counter
from datetime import date, datetime
from threading import Lock

import flet as ft

import neural_analysis as ai
from context import SessionExpired
from views import ui


def duration(minutes):
    hours, rest = divmod(minutes, 60)
    return " ".join(x for x in (f"{hours} ч" if hours else "", f"{rest} мин" if rest else "") if x)


def display_time(stamp):
    return datetime.fromisoformat(stamp).strftime("%d.%m.%Y %H:%M")


def neural_view(page, account):
    chats = ai.archive(account.radar())
    if not chats:
        return ft.Column([ui.title("Нейронка"), ui.empty_state(
            "Чтобы увидеть сводку и задания, загрузите переписку с текстовыми сообщениями.",
            "Открыть профиль", lambda e: page.go("/dashboard/profile"))])

    counts = Counter(name for _, name, _ in chats)
    names = {key: name if counts[name] == 1 else f"{name} · {key}" for key, name, _ in chats}
    latest = date.fromisoformat(chats[0][2][:10]).strftime("%d.%m.%Y")
    start = ft.TextField(label="Дата начала", value=latest, dense=True, expand=True)
    end = ft.TextField(label="До включительно", hint_text="ДД.ММ.ГГГГ", dense=True, expand=True)
    chat = ft.Dropdown(label="Чат", value="all", dense=True,
                       options=[ft.dropdown.Option("all", "Все чаты")] +
                               [ft.dropdown.Option(str(k), v) for k, v in names.items()])
    status = ft.Text(color=ui.MUTED, size=13)
    progress = ft.ProgressBar(visible=False, color=ui.TEAL)
    summaries, tasks = [], []
    results = ft.Column(spacing=10, horizontal_alignment=ft.CrossAxisAlignment.STRETCH)
    lock = Lock()
    stopped = False

    def stop():
        nonlocal stopped
        stopped = True

    class Panel(ft.Column):
        def will_unmount(self):
            stop()

    def render(e=None):
        items = tasks if tabs.selected_index else summaries
        results.controls = list(items)
        if tabs.selected_index and not tasks:
            text = ("В обработанных сообщениях заданий не найдено." if summaries else
                    "Здесь появятся задания с объяснениями, оценкой времени и исходным сообщением.")
            results.controls = [ui.hint(text)]
        if e:
            results.update()

    tabs = ft.Tabs(selected_index=0, height=46, on_change=render,
                   tabs=[ft.Tab(text="Сводка по чатам"), ft.Tab(text="Задания")])

    def add_result(label, rows, data):
        sources = ai.messages_by_number(rows)
        times = dict.fromkeys(display_time(row[1]) for row in (rows[0], rows[-1]))
        summaries.append(ui.card(ft.Column([
            ui.title(label, 16), ui.muted(" — ".join(times)),
            ft.Text(data["summary"], selectable=True),
        ])))
        for task in data["tasks"]:
            _, stamp, original = sources[task["source"]]
            details = [ui.muted(label), ui.title(task["title"], 16),
                       ft.Text(task["explanation"], selectable=True),
                       ft.Text("Примерно " + duration(task["minutes"]), color=ui.TEAL, weight="bold")]
            if task["deadline"]:
                details.append(ft.Text("Срок из сообщения — " + task["deadline"]))
            details.append(ft.ExpansionTile(title=ft.Text("Сообщение от " + display_time(stamp), size=13),
                                            controls=[ft.Text(original, selectable=True)]))
            tasks.append(ui.card(ft.Column(details)))

    def show_error(error):
        status.value, status.color = error, ui.RED
        status.update()

    def analyze(e):
        if not lock.acquire(False):
            return
        try:
            parts = ai.batches(account.radar(), start.value, end.value.strip(), chat.value)
            ai.credentials()
            period = start.value + (" — " + end.value if end.value.strip() else "")
        except Exception as error:
            lock.release()
            if isinstance(error, ai.AnalysisError):
                show_error(str(error))
            else:
                ui.report_error(page, error, show_error)
            return
        lock.release()
        totals = Counter(k for k, _ in parts)

        def run(e):
            if not lock.acquire(False):
                return
            try:
                page.close(dialog)
                if stopped:
                    return
                filters.disabled = progress.visible = True
                status.color = ui.MUTED
                progress.value = 0
                summaries.clear()
                tasks.clear()
                render()
                seen = Counter()
                for i, (key, rows) in enumerate(parts, 1):
                    if stopped:
                        return
                    account.user()
                    status.value = f"{period}  ·  {i} из {len(parts)}  ·  {names[key]}"
                    panel.update()
                    data = ai.complete(rows)
                    if stopped:
                        return
                    account.user()
                    seen[key] += 1
                    suffix = f" · часть {seen[key]} из {totals[key]}" if totals[key] > 1 else ""
                    add_result(names[key] + suffix, rows, data)
                    progress.value = i / len(parts)
                    render()
                status.value = f"{period}  ·  Чатов — {len(totals)}  ·  Заданий — {len(tasks)}"
            except SessionExpired:
                if not stopped:
                    page.go("/login")
            except Exception as error:
                if not stopped:
                    message = str(error) if isinstance(error, ai.AnalysisError) else ui.error_text(error)
                    show_error(f"Анализ прерван. Обработано {len(summaries)} из {len(parts)}. {message}")
            finally:
                lock.release()
                if not stopped:
                    filters.disabled = progress.visible = False
                    panel.update()

        dialog = ft.AlertDialog(
            modal=True, title=ui.title("Отправить переписку в Yandex AI Studio?", 18),
            content=ft.Text(f"{period}\nЧатов — {len(totals)}. Запросов — {len(parts)}.\n\n"
                            "Модель получит текст и даты сообщений. Запросы могут быть платными. "
                            "Длинные переписки анализируются по частям."),
            actions=[ft.TextButton("Отмена", on_click=lambda e: page.close(dialog)),
                     ft.FilledButton("Отправить", on_click=run)])
        page.open(dialog)

    filters = ft.Column([
        chat, ft.Row([start, end]),
        ui.muted("ДД.ММ.ГГГГ · Для одного дня оставьте вторую дату пустой."),
        ft.FilledButton("Анализировать", icon="auto_awesome", height=40, on_click=analyze),
    ], spacing=14, horizontal_alignment=ft.CrossAxisAlignment.STRETCH)
    panel = Panel([
        ui.title("Нейронка"),
        ui.hint("YandexGPT выделит главное в каждом чате, объяснит задания и оценит время работы."),
        ui.card(filters), progress, status, tabs, results,
    ], expand=True, scroll=ft.ScrollMode.AUTO, horizontal_alignment=ft.CrossAxisAlignment.STRETCH)
    return ft.Container(content=panel, alignment=ft.alignment.top_left)
