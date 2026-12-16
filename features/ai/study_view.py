import asyncio
from datetime import datetime

import flet as ft

from features.ai import neural_analysis as ai
from features.ai import neural_study as study
from core.context import SessionExpired
from shell import ui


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
    field = ft.TextField(label="Вопрос по переписке", max_length=1500, dense=True)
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
        notice.visible = field.disabled = button.disabled = reset.disabled = True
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
            field.disabled = button.disabled = reset.disabled = False
            if box.page:
                box.update()

    field.on_submit = send
    button = ft.FilledButton("Спросить", icon="send", on_click=send)
    reset = ft.TextButton("Новый диалог", icon="refresh", on_click=clear)
    box = ft.Column([
        ui.card(ft.Column([
            field, ft.Row([button, reset], wrap=True), notice,
        ], spacing=12), padding=20),
        feed,
    ], horizontal_alignment=ft.CrossAxisAlignment.STRETCH)
    return box


def task_tools(page, account, issue, existing):
    plan = ft.Column(visible=False, spacing=2)
    result = ft.Text(selectable=True, visible=False)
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
        result.visible = False
        waiting.visible = buttons.disabled = True
        box.update()
        try:
            answer = await asyncio.to_thread(study.task_help, account.radar(), issue, action)
            radar = account.radar()
            if action == "steps":
                study.create_plan(radar, issue, answer)
                build_plan(study.plans(radar)[issue])
            else:
                result.value, result.visible, result.color = answer, True, ui.NAVY
        except Exception as error:
            result.value, result.visible, result.color = problem(page, error), True, ui.RED
        finally:
            waiting.visible = buttons.disabled = False
            if box.page:
                box.update()

    split = ft.TextButton("Разбить на этапы", icon="checklist", data="steps", on_click=run)
    buttons = ft.Row([
        ft.TextButton("Объяснить проще", icon="lightbulb_outline", data="explain", on_click=run),
        split,
    ], wrap=True, spacing=4)
    build_plan(existing)
    box = ft.Column([plan, buttons, waiting, result], spacing=8)
    return box
