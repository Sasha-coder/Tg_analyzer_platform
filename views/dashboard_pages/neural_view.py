import asyncio
from collections import Counter
from datetime import date, datetime, timedelta

import flet as ft

import neural_analysis as ai
from context import SessionExpired
from views import ui
from views.dashboard_pages.neural_calendar import open_calendar, period_text


def duration(minutes):
    hours, rest = divmod(minutes, 60)
    return " ".join(x for x in (f"{hours} ч" if hours else "", f"{rest} мин" if rest else "") if x)


def display_time(stamp):
    return datetime.fromisoformat(stamp).strftime("%d.%m.%Y %H:%M")


def task_card(page, account, issue, state, task, label, source):
    _, stamp, original, _, _ = source

    def change_state(e):
        nonlocal state
        try:
            ai.save_state(account.radar(), issue, e.control.value)
            state = e.control.value
        except Exception as error:
            e.control.value = state
            e.control.update()
            ui.report_error(page, error)

    dropdown = ft.Dropdown(
        value=state, dense=True, width=196, label="Статус", on_change=change_state,
        options=[ft.dropdown.Option(s) for s in ai.STATES])
    icon, color = {"Высокий": ("keyboard_double_arrow_up", ui.RED),
                   "Средний": ("drag_handle", ui.AMBER),
                   "Низкий": ("keyboard_double_arrow_down", ui.TEAL)}[task["priority"]]

    def field(name, value):
        return ft.Column([ui.muted(name), ft.Text(value, selectable=True)], spacing=3, tight=True)

    details = [
        ui.muted(label),
        ft.Row([ft.Row([ft.Icon("assignment_outlined", color=ui.TEAL, size=19),
                        ft.Text(issue, weight="bold", color=ui.TEAL)], tight=True), dropdown],
               wrap=True, alignment=ft.MainAxisAlignment.SPACE_BETWEEN),
        ui.title(task["title"], 18),
        ft.Row([
            ft.Column([ui.muted("Приоритет"), ft.Row([ft.Icon(icon, color=color, size=18),
                       ft.Text(task["priority"])], tight=True, spacing=4)], spacing=3, tight=True),
            field("Оценка времени", "≈ " + duration(task["minutes"])),
            field("Срок", task["deadline"] or "Не указан"),
        ], wrap=True, spacing=32),
        ft.Divider(height=8, color=ui.LINE),
        field("Описание", task["explanation"]),
    ]
    if task["criteria"]:
        details.append(field("Критерии приёмки", "\n".join("• " + line for line in task["criteria"])))
    details.append(ft.ExpansionTile(title=ft.Text("Источник · " + display_time(stamp), size=13),
                                    controls=[ft.Text(original, selectable=True)]))
    return ui.card(ft.Column(details, spacing=12))


def choices(threads):
    chats = {chat: name for chat, name, *_ in threads}
    duplicates = Counter(chats.values())
    counts = Counter(chat for chat, *_ in threads)
    names = {None: "Все переписки"}
    for chat, _, topic, *_ in threads:
        name = chats[chat]
        if duplicates[name] > 1:
            name += f" · {chat}"
        if counts[chat] > 1:
            names[(chat,)] = name + " · Все ветки"
        names[chat, topic] = f"{name} / {topic or 'Без темы'}" if topic or counts[chat] > 1 else name
    return names


def bounds(threads, selected):
    rows = [row for row in threads if selected is None or
            (row[0], row[2])[:len(selected)] == selected]
    return (date.fromisoformat(min(row[3] for row in rows)[:10]),
            date.fromisoformat(max(row[4] for row in rows)[:10]))


def neural_view(page, account):
    threads = ai.archive(account.radar())
    if not threads:
        return ft.Column([ui.title("Нейронка"), ui.empty_state(
            "Чтобы увидеть сводку и задания, загрузите переписку с текстовыми сообщениями.",
            "Открыть профиль", lambda e: page.go("/dashboard/profile"))])

    names = choices(threads)
    options = list(names)
    earliest, latest = bounds(threads, None)
    start = end = latest
    generation = 0
    status = ft.Text(color=ui.MUTED, size=13)
    progress = ft.ProgressBar(visible=False, color=ui.TEAL)
    summaries, tasks = [], []
    results = ft.Column(spacing=10, horizontal_alignment=ft.CrossAxisAlignment.STRETCH)

    class Panel(ft.Column):
        def will_unmount(self):
            nonlocal generation
            generation += 1

    def render(e=None):
        results.controls = list(tasks if tabs.selected_index else summaries)
        if tabs.selected_index and not tasks:
            text = ("В обработанных сообщениях заданий не найдено." if summaries else
                    "Здесь появятся задания с приоритетом, статусом и критериями приёмки.")
            results.controls = [ui.hint(text)]
        if e:
            results.update()

    tabs = ft.Tabs(selected_index=0, height=46, on_change=render,
                   tabs=[ft.Tab(text="Сводка"), ft.Tab(text="Задания")])

    def add_result(label, rows, data, states):
        sources = ai.messages_by_number(rows)
        times = dict.fromkeys(display_time(row[1]) for row in (rows[0], rows[-1]))
        summaries.append(ui.card(ft.Column([
            ui.title(label, 16), ui.muted(" — ".join(times)),
            ft.Text(data["summary"], selectable=True),
        ])))
        ordinals = Counter()
        for task in data["tasks"]:
            source = sources[task["source"]]
            _, _, _, ref, offset = source
            ordinals[ref, offset] += 1
            issue = f"TG-{ref}" + (f".{offset}" if offset else "") + f"-{ordinals[ref, offset]}"
            state = states.get(issue, ai.STATES[0])
            tasks.append(task_card(page, account, issue, state, task, label, source))

    def busy(active):
        progress.visible = cancel.visible = analyze_button.disabled = active

    def reset(e=None):
        nonlocal generation
        generation += 1
        busy(False)
        summaries.clear()
        tasks.clear()
        render()
        status.color = ui.MUTED
        selected = options[int(chat.value)]
        first, last = bounds(threads, selected)
        status.value = f"{names[selected]} · В архиве · {period_text(first, last)}"
        if e:
            panel.update()

    def change_period(first, last):
        nonlocal start, end
        start, end = first, last
        calendar_button.text = period_text(start, end)
        reset()
        panel.update()

    def preset(days=None):
        first, last = bounds(threads, options[int(chat.value)])
        change_period(max(first, last - timedelta(days=days - 1)) if days else first, last)

    def stop(e):
        nonlocal generation
        generation += 1
        busy(False)
        status.value = f"{period_text(start, end)} · Анализ остановлен. Обработано частей — {len(summaries)}."
        panel.update()

    async def analyze(e):
        if analyze_button.disabled:
            return
        reset()
        current = generation
        period = period_text(start, end)
        selected = options[int(chat.value)]
        busy(True)
        progress.value = 0
        status.value = f"{period} · Подбираю сообщения…"
        panel.update()
        try:
            radar = account.radar()
            parts = await asyncio.to_thread(ai.batches, radar, start.strftime("%d.%m.%Y"),
                                            end.strftime("%d.%m.%Y"), selected)
            if current != generation:
                return
            states = ai.task_states(radar)
            totals = Counter(k for k, _ in parts)
            seen = Counter()
            for i, (key, rows) in enumerate(parts, 1):
                if current != generation:
                    return
                account.user()
                status.value = f"{period} · {i} из {len(parts)} · {names[key]}"
                panel.update()
                data = await asyncio.to_thread(ai.complete, rows)
                if current != generation:
                    return
                account.user()
                seen[key] += 1
                suffix = f" · часть {seen[key]} из {totals[key]}" if totals[key] > 1 else ""
                add_result(names[key] + suffix, rows, data, states)
                progress.value = i / len(parts)
                render()
            status.value = f"{period} · Переписок — {len(totals)} · Заданий — {len(tasks)}"
        except SessionExpired:
            if current == generation:
                page.go("/login")
        except Exception as error:
            if current == generation:
                message = str(error) if isinstance(error, ai.AnalysisError) else ui.error_text(error)
                status.color = ui.RED
                status.value = f"{period} · {message}"
                if summaries:
                    status.value += f" Обработано частей — {len(summaries)} из {len(parts)}."
        finally:
            if current == generation:
                busy(False)
                panel.update()

    chat = ft.Dropdown(
        label="Чат и ветка", value="0", dense=True, menu_height=360, width=720, on_change=reset,
        options=[ft.dropdown.Option(str(i), name) for i, name in enumerate(names.values())])
    calendar_button = ft.OutlinedButton(
        period_text(start, end), icon="calendar_month", height=40,
        on_click=lambda e: open_calendar(page, start, end, earliest, latest, change_period))
    analyze_button = ft.FilledButton("Анализировать", icon="auto_awesome", height=40, on_click=analyze)
    cancel = ft.TextButton("Остановить", icon="stop", on_click=stop, visible=False)
    filters = ft.Column([
        chat,
        ft.Row([calendar_button,
                ft.TextButton("Последний день", on_click=lambda e: preset(1)),
                ft.TextButton("7 дней", on_click=lambda e: preset(7)),
                ft.TextButton("Весь период", on_click=lambda e: preset())], wrap=True),
        ft.Row([analyze_button, cancel], wrap=True),
    ], spacing=12, horizontal_alignment=ft.CrossAxisAlignment.STRETCH)
    panel = Panel([
        ui.title("Нейронка"),
        ui.hint("YandexGPT подготовит отдельную сводку для каждой ветки и выделит задания."),
        ui.card(filters), progress, status, tabs, results,
    ], expand=True, scroll=ft.ScrollMode.AUTO, horizontal_alignment=ft.CrossAxisAlignment.STRETCH)
    reset()
    return ft.Container(content=panel, alignment=ft.alignment.top_left)
