import asyncio
from datetime import datetime

import flet as ft

import neural_analysis as ai
import neural_study as study
from context import SessionExpired
from views import ui


def source(stamp, label, body):
    when = datetime.fromisoformat(stamp).strftime("%d.%m.%Y %H:%M")
    return ft.ExpansionTile(
        title=ft.Text(label, size=13), subtitle=ui.muted(when),
        controls=[ft.Container(ft.Text(body, selectable=True), padding=12)])


def problem(page, error):
    if isinstance(error, SessionExpired):
        page.go("/login")
        return "Войдите снова."
    return str(error) if isinstance(error, ai.AnalysisError) else ui.error_text(error)


def assistant(page, account):
    history = []
    feed = ft.Column(horizontal_alignment=ft.CrossAxisAlignment.STRETCH)
    field = ft.TextField(label="Вопрос по переписке", hint_text="Например, что нужно сдать по Python?",
                         max_length=1500, dense=True)
    notice = ft.Text(size=13, visible=False)

    def clear(e):
        history.clear()
        feed.controls.clear()
        notice.visible = False
        field.value = ""
        box.update()

    async def send(e):
        if button.disabled or not (field.value or "").strip():
            return
        question = field.value.strip()
        notice.value, notice.color = "Ищу сообщения и проверяю источники…", ui.TEAL
        notice.visible = field.disabled = button.disabled = reset.disabled = examples.disabled = True
        box.update()
        try:
            answer, refs = await asyncio.to_thread(study.ask, account.radar(), question, history)
            account.user()
            history.append((question, answer))
            controls = [ui.title(question, 16), ft.Text(answer, selectable=True)]
            if refs:
                controls.extend([ft.Divider(height=8), ui.muted("Источники · нажмите, чтобы прочитать")])
                controls.extend(source(stamp, label, text) for stamp, label, _, text in refs)
            feed.controls.insert(0, ui.card(ft.Column(controls)))
            field.value = ""
            notice.visible = False
        except Exception as error:
            notice.value, notice.color = problem(page, error), ui.RED
        finally:
            field.disabled = button.disabled = reset.disabled = examples.disabled = False
            if box.page:
                box.update()

    def fill(e):
        field.value = e.control.data
        field.update()
        field.focus()

    field.on_submit = send
    button = ft.FilledButton("Спросить", icon="send", on_click=send)
    reset = ft.TextButton("Новый диалог", icon="refresh", on_click=clear)
    examples = ft.Row([
        ft.TextButton("Критерии оценки", data="Какие критерии оценки объявили по предмету ", on_click=fill),
        ft.TextButton("Переносы", data="Какие сроки сдачи или встречи перенесли?", on_click=fill),
        ft.TextButton("Экзамены", data="Что известно о формате экзаменов и условиях допуска?", on_click=fill),
    ], wrap=True, spacing=2)
    box = ft.Column([
        ui.card(ft.Column([
            ui.title("Спросить по архиву", 18),
            ui.hint("Поиск по всем чатам и датам. Можно задавать уточняющие вопросы."),
            examples, field, ft.Row([button, reset], wrap=True), notice,
        ], spacing=12)),
        feed,
    ], horizontal_alignment=ft.CrossAxisAlignment.STRETCH)
    return box


def task_tools(page, account, issue, existing):
    plan = ft.Column(visible=False, spacing=2)
    result = ft.Text(selectable=True, visible=False)
    draft = ft.TextField(label="Текст черновика", multiline=True, min_lines=3, max_lines=7,
                         max_length=8000, visible=False)
    waiting = ft.ProgressBar(visible=False)

    def build_plan(steps):
        if not steps:
            return
        heading = ft.Text(size=13, weight="bold", color=ui.TEAL)
        progress = ft.ProgressBar(color=ui.TEAL)
        boxes = []

        def refresh():
            done = sum(bool(check.value) for check in boxes)
            heading.value = f"Этапы · {done} из {len(boxes)}"
            progress.value = done / len(boxes)

        def toggle(e):
            try:
                study.tick(account.radar(), issue, e.control.data, e.control.value)
            except Exception as error:
                e.control.value = not e.control.value
                ui.report_error(page, error)
            refresh()
            plan.update()

        for index, (text, done) in enumerate(steps):
            boxes.append(ft.Checkbox(label=text, data=index, value=done, on_change=toggle))
        refresh()
        plan.controls = [heading, progress, *boxes]
        plan.visible = True
        split.visible = False

    async def run(e):
        if buttons.disabled:
            return
        action = e.control.data
        if action == "review" and not draft.visible:
            draft.visible = True
            review.text = "Проверить текст"
            box.update()
            draft.focus()
            return
        result.visible = False
        waiting.visible = buttons.disabled = draft.disabled = True
        box.update()
        try:
            answer = await asyncio.to_thread(study.task_help, account.radar(), issue, action, draft.value or "")
            radar = account.radar()
            if action == "steps":
                study.create_plan(radar, issue, answer)
                build_plan(study.plans(radar)[issue])
            else:
                result.value, result.visible, result.color = answer, True, ui.NAVY
        except Exception as error:
            result.value, result.visible, result.color = problem(page, error), True, ui.RED
        finally:
            waiting.visible = buttons.disabled = draft.disabled = False
            if box.page:
                box.update()

    split = ft.TextButton("Разбить на этапы", icon="checklist", data="steps", on_click=run)
    review = ft.TextButton("Проверить черновик", icon="fact_check", data="review", on_click=run)
    buttons = ft.Row([
        ft.TextButton("Объяснить проще", icon="lightbulb_outline", data="explain", on_click=run),
        split, review,
    ], wrap=True, spacing=4)
    build_plan(existing)
    box = ft.Column([plan, buttons, draft, waiting, result], spacing=8)
    return box


def library(page, account, threads, names):
    primary, extra = study.subjects(threads)
    options = primary + extra
    chapters = ft.Column(horizontal_alignment=ft.CrossAxisAlignment.STRETCH)
    notice = ft.Text(size=13, color=ui.MUTED)
    progress = ft.ProgressBar(visible=False, color=ui.TEAL)
    generation = 0

    class Library(ft.Column):
        def will_unmount(self):
            nonlocal generation
            generation += 1

    def selected():
        return options[int(subject.value)]

    def render(e=None):
        key = selected()
        try:
            facts = study.knowledge(account.radar(), key)
        except Exception as error:
            ui.report_error(page, error)
            return
        cards = []
        query = (search.value or "").strip().casefold()
        for category in study.CATEGORIES:
            entries = []
            for items, stamp, body in facts.get(category, []):
                matched = [s for s in items if query in (s + " " + category).casefold()]
                if matched:
                    entries.extend([ft.Text("\n".join("• " + s for s in matched), selectable=True),
                                    source(stamp, "Исходное сообщение", body)])
            if entries:
                cards.append(ui.card(ft.Column([ui.title(category, 16), *entries])))
        if not cards:
            cards = [ui.hint("Совпадений нет." if query else
                             "Пока нет записей. Соберите предмет из архива или запустите «Сводку».")]
        chapters.controls = cards
        if box.page:
            box.update()

    def change(e):
        search.value = ""
        if not progress.visible:
            notice.value = ""
        render()

    def stop(e):
        nonlocal generation
        generation += 1
        notice.value = "Сбор остановлен. Уже обработанные сообщения сохранены."
        busy(False)

    def busy(active):
        buttons.disabled = progress.visible = cancel.visible = active
        box.update()

    async def build(e):
        nonlocal generation
        if buttons.disabled:
            return
        generation += 1
        current = generation
        single = e.control.data == "one"
        keys = [selected()] if single else primary
        notice.value, notice.color = "Проверяю архив…", ui.MUTED
        progress.value = 0
        busy(True)
        try:
            radar = account.radar()
            parts = await asyncio.to_thread(study.knowledge_parts, radar, threads, keys, single)
            if current != generation:
                return
            for i, (key, rows) in enumerate(parts, 1):
                account.user()
                notice.value = f"{i} из {len(parts)} · {names[key]}"
                box.update()
                data = await asyncio.to_thread(study.extract_facts, rows)
                if current != generation:
                    return
                account.user()
                study.save_facts(radar, rows, data, scanned=True)
                progress.value = i / len(parts)
                if key == selected():
                    render()
            notice.value = (f"Сбор завершён. Обработано частей — {len(parts)}."
                            if parts else "Все предметы уже обновлены.")
            render()
        except Exception as error:
            if current == generation:
                notice.value, notice.color = problem(page, error), ui.RED
        finally:
            if current == generation:
                busy(False)

    subject = ft.Dropdown(
        label="Предмет или ветка", value="0", dense=True, width=720, menu_height=340, on_change=change,
        options=[ft.dropdown.Option(str(i), names[key]) for i, key in enumerate(options)])
    search = ft.TextField(label="Поиск по предмету", prefix_icon="search", dense=True, on_change=render)
    buttons = ft.Row([
        ft.FilledButton("Собрать предмет", icon="auto_stories", data="one", on_click=build),
        ft.OutlinedButton(f"Обновить все предметы ({len(primary)})", icon="sync", data="all",
                          on_click=build, visible=bool(primary)),
    ], wrap=True)
    cancel = ft.TextButton("Остановить", on_click=stop, visible=False)
    box = Library([
        ui.card(ft.Column([
            ui.title("База знаний", 18),
            ui.hint("Сводки пополняют базу автоматически. Здесь можно обработать весь архив. "
                    "Общие ветки доступны по отдельности."),
            subject, buttons, cancel, progress, notice, search,
        ], spacing=12)),
        chapters,
    ], visible=False, spacing=12, horizontal_alignment=ft.CrossAxisAlignment.STRETCH)
    return box, render
