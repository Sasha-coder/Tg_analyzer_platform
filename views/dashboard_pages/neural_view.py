import asyncio
from collections import Counter
from datetime import date, datetime, timedelta

import flet as ft

import neural_analysis as ai
import neural_study as study
from context import SessionExpired
from views import ui
from views.dashboard_pages import study_view
from views.dashboard_pages.neural_calendar import open_calendar, period_text
from views.dashboard_pages.task_check import TaskCheck


def duration(minutes):
    hours, rest = divmod(minutes, 60)
    return " ".join(x for x in (f"{hours} ч" if hours else "", f"{rest} мин" if rest else "") if x)


def display_time(stamp):
    return datetime.fromisoformat(stamp).strftime("%d.%m.%Y %H:%M")


def task_card(page, account, issue, state, task, label, stamp, original, changed, steps):
    def change_state(e):
        nonlocal state
        try:
            ai.save_state(account.radar(), issue, e.control.value)
            state = e.control.value
            changed()
        except Exception as error:
            e.control.value = state
            e.control.update()
            ui.report_error(page, error)

    dropdown = ft.Dropdown(
        value=state, dense=True, width=196, label="Статус", on_change=change_state,
        options=[ft.dropdown.Option(s) for s in ai.STATES])

    def field(name, value):
        return ft.Column([ui.muted(name), ft.Text(value, selectable=True)], spacing=3, tight=True)

    details = [
        ui.muted(label),
        ft.Row([ft.Row([ft.Icon("assignment_outlined", color=ui.TEAL, size=19),
                        ft.Text(issue, weight="bold", color=ui.TEAL)], tight=True), dropdown],
               wrap=True, alignment=ft.MainAxisAlignment.SPACE_BETWEEN),
    ]
    if (task is None or task.get("priority") not in ai.PRIORITIES
            or type(task.get("minutes")) is not int or task["minutes"] <= 0
            or not isinstance(task.get("deadline"), str) or not isinstance(task.get("explanation"), str)
            or not isinstance(task.get("criteria"), list) or not all(isinstance(s, str) for s in task["criteria"])):
        details.append(ui.muted("Нет полного описания. Чтобы восстановить его, повторите анализ в «Сводке»."))
        details.extend([ui.muted("Исходное сообщение · " + display_time(stamp)),
                        ft.Text(original, selectable=True), study_view.task_tools(page, account, issue, steps)])
        return ui.card(ft.Column(details, spacing=12))
    icon, color = {"Высокий": ("keyboard_double_arrow_up", ui.RED),
                   "Средний": ("drag_handle", ui.AMBER),
                   "Низкий": ("keyboard_double_arrow_down", ui.TEAL)}[task["priority"]]
    details.extend([
        ui.title(task["title"], 18),
        ft.Row([
            ft.Column([ui.muted("Приоритет"), ft.Row([ft.Icon(icon, color=color, size=18),
                       ft.Text(task["priority"])], tight=True, spacing=4)], spacing=3, tight=True),
            field("Оценка времени", "≈ " + duration(task["minutes"])),
            field("Срок", task["deadline"] or "Не указан"),
        ], wrap=True, spacing=32),
        ft.Divider(height=8, color=ui.LINE),
        field("Описание", task["explanation"]),
    ])
    if task["criteria"]:
        details.append(field("Критерии приёмки", "\n".join("• " + line for line in task["criteria"])))
    details.append(study_view.task_tools(page, account, issue, steps))
    details.append(ft.ExpansionTile(title=ft.Text("Источник · " + display_time(stamp), size=13),
                                    controls=[ft.Text(original, selectable=True)]))
    return ui.card(ft.Column(details, spacing=12))


def overview(result, names, period):
    cards = [ui.card(ft.Column([
        ui.title("Главное за период", 18), ui.muted(period),
        ft.Text(result["summary"], selectable=True, size=15),
    ]))]
    timeline = [ui.title("Хронология событий", 17)]
    previous = None
    for stamp, key, text in result["events"]:
        day, time = display_time(stamp).split()
        if day != previous:
            timeline.append(ft.Text(day, color=ui.TEAL, weight="bold", size=14))
            previous = day
        timeline.append(ft.Row([
            ft.Column([ft.Icon("radio_button_checked", size=14, color=ui.TEAL),
                       ft.Container(width=2, height=28, bgcolor=ui.LINE)],
                      horizontal_alignment=ft.CrossAxisAlignment.CENTER, spacing=3),
            ft.Column([ui.muted(f"{time} · {names[key]}"), ft.Text(text, selectable=True)],
                      expand=True, spacing=4),
        ], vertical_alignment=ft.CrossAxisAlignment.START))
    if result["events"]:
        cards.append(ui.card(ft.Column(timeline, spacing=12)))
    return cards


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
    completed = 0
    limit = 15
    results = ft.Column(spacing=10, horizontal_alignment=ft.CrossAxisAlignment.STRETCH)
    tasks = ft.Column(visible=False, spacing=12, horizontal_alignment=ft.CrossAxisAlignment.STRETCH)

    class Panel(ft.Column):
        def will_unmount(self):
            nonlocal generation
            generation += 1

    def show_tasks(e=None):
        nonlocal limit
        if e is not None:
            limit = 15
        try:
            radar = account.radar()
            saved = ai.saved_tasks(radar)
            plans = study.plans(radar)
        except SessionExpired:
            page.go("/login")
            return
        except Exception as error:
            tasks.controls = [check, state_filter, ui.error_state(ui.error_text(error), show_tasks)]
            panel.update()
            return
        filtered = [row for row in saved if state_filter.value in ("all", row[1])
                    and (not check.only_new.value or row[0] in check.added)]
        filtered.sort(key=lambda row: row[0] not in check.added)
        cards = [ui.muted(f"Все переписки и периоды · Найдено {len(filtered)} из {len(saved)}")]
        for issue, state, task, key, stamp, original in filtered[:limit]:
            label = names.get(key, "Переписка")
            if issue in check.added:
                label = "Добавлено при проверке · " + label
            cards.append(task_card(page, account, issue, state, task, label,
                                   stamp, original, show_tasks, plans.get(issue, [])))
        if len(filtered) > limit:
            cards.append(ft.TextButton("Показать ещё", on_click=more))
        if not filtered and not check.progress.visible:
            cards.append(ui.hint("Заданий с таким статусом пока нет." if saved else
                                 "Нажмите «Обновить» или запустите анализ на вкладке «Сводка»."))
        tasks.controls = [check, state_filter, *cards]
        panel.update()

    def more(e):
        nonlocal limit
        limit += 15
        show_tasks()

    assistant = study_view.assistant(page, account)

    def switch_tab(e):
        assistant.visible = tabs.selected_index == 0
        tasks.visible = tabs.selected_index == 1
        filter_card.visible = results.visible = status.visible = tabs.selected_index == 2
        if tasks.visible:
            show_tasks()
        else:
            panel.update()

    state_filter = ft.Dropdown(
        label="Статус", value="all", dense=True, width=220, on_change=show_tasks,
        options=[ft.dropdown.Option("all", "Все статусы"), *[ft.dropdown.Option(s) for s in ai.STATES]])
    tabs = ft.Tabs(selected_index=0, height=46, scrollable=True, on_change=switch_tab,
                   tabs=[ft.Tab(text="Ассистент"), ft.Tab(text="Все задания"),
                         ft.Tab(text="Сводка")])

    def checking(active):
        analyze_button.disabled = active
        if active:
            state_filter.value = "all"
        analyze_button.update()

    check = TaskCheck(page, account, names, earliest, latest, show_tasks, checking)

    def busy(active):
        progress.visible = cancel.visible = active
        analyze_button.disabled = check.run_button.disabled = active or check.progress.visible

    def reset(e=None):
        nonlocal generation, completed
        generation += 1
        busy(False)
        completed = 0
        results.controls = []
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
        status.value = f"{period_text(start, end)} · Анализ остановлен. Обработано частей — {completed}."
        panel.update()

    async def analyze(e):
        nonlocal completed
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
            if any(key not in names for key, _ in parts):
                # В другой вкладке могли импортировать новые ветки после открытия экрана.
                names.update(choices(ai.archive(radar)))
            digests, issues = [], set()
            for i, (key, rows) in enumerate(parts, 1):
                if current != generation:
                    return
                account.user()
                status.value = f"{period} · {i} из {len(parts)} · {names[key]}"
                panel.update()
                data = await asyncio.to_thread(ai.complete, rows, radar=radar)
                if current != generation:
                    return
                account.user()
                if data["tasks"]:
                    issues.update(ai.save_tasks(radar, rows, data["tasks"]))
                    if tasks.visible:
                        show_tasks()
                digests.append(ai.digest(key, rows, data))
                completed = i
                progress.value = i / (len(parts) + 1)

            # Ограничиваем размер каждого запроса, пока не останется один итог за период.
            if len(digests) > 1:
                status.value = f"{period} · Собираю общую сводку и хронологию…"
                panel.update()
            digests.sort(key=lambda item: item["start"])
            while len(digests) > 1:
                merged = []
                for offset in range(0, len(digests), 6):
                    group = digests[offset:offset + 6]
                    account.user()
                    result = group[0] if len(group) == 1 else await asyncio.to_thread(ai.merge_digests, group, radar=radar)
                    if current != generation:
                        return
                    merged.append(result)
                digests = merged
            account.user()
            results.controls = overview(digests[0], names, period)
            count = len({key for key, _ in parts})
            status.value = f"{period} · Переписок — {count} · Заданий за период — {len(issues)}"
        except SessionExpired:
            if current == generation:
                page.go("/login")
        except Exception as error:
            if current == generation:
                message = str(error) if isinstance(error, ai.AnalysisError) else ui.error_text(error)
                status.color = ui.RED
                status.value = f"{period} · {message}"
                if completed:
                    status.value += f" Обработано частей — {completed} из {len(parts)}. Найденные задания сохранены."
                    results.controls = [ui.card(ft.Column([
                        ui.title("Частичные результаты", 16),
                        *[ft.Text(item["summary"], selectable=True) for item in digests],
                    ]))]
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
    filter_card = ui.card(filters)
    filter_card.visible = status.visible = results.visible = False
    panel = Panel([
        ui.title("Нейронка"),
        tabs, filter_card, progress, status, assistant, tasks, results,
    ], expand=True, scroll=ft.ScrollMode.AUTO, horizontal_alignment=ft.CrossAxisAlignment.STRETCH)
    reset()
    return ft.Container(content=panel, alignment=ft.alignment.top_left)
