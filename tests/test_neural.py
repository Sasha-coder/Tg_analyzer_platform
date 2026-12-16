import asyncio
import json
import sqlite3
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from threading import Event
from types import SimpleNamespace
from unittest.mock import patch

import neural_analysis as ai


class NeuralTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.radar = SimpleNamespace(db_path=str(Path(temp.name) / "test.db"), owner_id=1)
        db = sqlite3.connect(self.radar.db_path)
        self.addCleanup(db.close)
        with db:
            db.execute("CREATE TABLE messages(id INTEGER PRIMARY KEY, owner_id, chat_id, chat_name, date, text, topic, chat_type)")
            db.executemany("INSERT INTO messages(owner_id,chat_id,chat_name,date,text) VALUES(?,?,'Чат',?,?)", [
                (1, 5, "2026-02-01 00:00:00", "А"),
                (2, 5, "2026-02-01 10:00:00", "Чужое"),
                (1, 6, "2026-02-01 14:15:00", "Б"),
                (1, 5, "2026-02-02 23:59:59", "В"),
                (1, 5, "2026-02-03 00:00:00", "Г"),
                (1, 7, "2026-02-03 00:00:00", "  "),
            ])

    def test_owner_single_date_and_same_name(self):
        self.assertEqual(len(ai.archive(self.radar)), 2)
        parts = ai.batches(self.radar, "01.02.2026", "")
        self.assertEqual([(k, [r[2] for r in rows]) for k, rows in parts],
                         [((5, None), ["А"]), ((6, None), ["Б"])])

    def test_inclusive_range_and_chunks(self):
        parts = ai.batches(self.radar, "01.02.2026", "02.02.2026", (5, None), limit=20)
        self.assertEqual([rows[0][2] for _, rows in parts], ["А", "В"])

    def test_separate_topics_and_repeat_period(self):
        with closing(sqlite3.connect(self.radar.db_path)) as db, db:
            db.execute("UPDATE messages SET topic='Общая' WHERE chat_id=5")
            db.execute("UPDATE messages SET topic='Практика' WHERE text='В'")
        parts = ai.batches(self.radar, "01.02.2026", "03.02.2026", (5,))
        self.assertEqual({k: [r[2] for r in rows] for k, rows in parts},
                         {(5, "Общая"): ["А", "Г"], (5, "Практика"): ["В"]})
        for day, expected in [("01", "А"), ("03", "Г")]:
            rows = ai.batches(self.radar, day + ".02.2026", "", (5, "Общая"))[0][1]
            self.assertEqual([r[2] for r in rows], [expected])
        with self.assertRaises(ai.AnalysisError):
            ai.batches(self.radar, "02.02.2026", "", (5, "Общая"))

    def test_states_are_private_and_persistent(self):
        other = SimpleNamespace(db_path=self.radar.db_path, owner_id=2)
        self.assertEqual(ai.task_states(self.radar), {})
        ai.save_state(self.radar, "TG-1-1", "В работе")
        self.assertEqual(ai.task_states(other), {})
        self.assertEqual(ai.task_states(self.radar), {"TG-1-1": "В работе"})
        with self.assertRaises(ValueError):
            ai.save_state(self.radar, "TG-1-1", "wrong")

    def test_saved_tasks_across_periods_and_accounts(self):
        first = ai.batches(self.radar, "01.02.2026", "", (5,))[0][1]
        last = ai.batches(self.radar, "03.02.2026", "", (5,))[0][1]
        issue, second = ai.save_tasks(self.radar, first, [
            {"source": 1, "title": "Сделать отчёт"}, {"source": 1, "title": "Прислать график"}])
        ai.save_state(self.radar, issue, "В работе")
        ai.save_tasks(self.radar, last, [{"source": 1, "title": "Сдать тест"}])
        ai.save_tasks(self.radar, first, [{"source": 1, "title": "Подготовить отчёт"}])
        saved = ai.saved_tasks(self.radar)
        self.assertEqual(len(saved), 3)
        self.assertEqual(saved[0][-1], "Г")
        self.assertEqual(saved[1][:3], (issue, "В работе", {"source": 1, "title": "Подготовить отчёт"}))
        ai.save_state(self.radar, second, "Готово")
        self.assertEqual(ai.saved_tasks(self.radar)[2][1], "Готово")
        self.assertFalse(ai.saved_tasks(SimpleNamespace(db_path=self.radar.db_path, owner_id=2)))

    def test_legacy_task_requires_owned_message(self):
        ai.save_state(self.radar, "TG-1-1", "Готово")
        ai.save_state(self.radar, "TG-2-1", "В работе")  # сообщение другого аккаунта
        saved = ai.saved_tasks(self.radar)
        self.assertEqual(len(saved), 1)
        self.assertEqual(saved[0][:3], ("TG-1-1", "Готово", None))
        self.assertEqual(saved[0][-1], "А")

    def test_check_only_adds_missing_tasks(self):
        rows = ai.batches(self.radar, "01.02.2026", "", (5,))[0][1]
        original = {"source": 1, "title": "Сделать отчёт"}
        issue, = ai.save_tasks(self.radar, rows, [original])
        ai.save_state(self.radar, issue, "Готово")
        found = [{"source": 1, "title": "Подготовить отчёт"}, {"source": 1, "title": "Отправить график"}]
        added = ai.save_tasks(self.radar, rows, found, only_new=True)
        self.assertEqual(len(added), 1)
        self.assertEqual(ai.save_tasks(self.radar, rows, found, only_new=True), [])
        saved = ai.saved_tasks(self.radar)
        self.assertEqual(saved[0][:3], (issue, "Готово", original))
        self.assertEqual(saved[1][:3], (added[0], "К выполнению", found[1]))

    def test_reordered_tasks_keep_status_and_plan(self):
        import neural_study as study
        rows = ai.batches(self.radar, "01.02.2026", "", (5,))[0][1]
        report = {"source": 1, "title": "Сдать отчёт"}
        chart = {"source": 1, "title": "Отправить график"}
        original, = ai.save_tasks(self.radar, rows, [chart])
        ai.save_state(self.radar, original, "Готово")
        study.plans(self.radar)
        study.create_plan(self.radar, original, ["Проверить оси"])
        study.tick(self.radar, original, 0, True)
        added, = ai.save_tasks(self.radar, rows, [report, chart], only_new=True)
        self.assertEqual(ai.saved_tasks(self.radar)[1][:3], (added, ai.STATES[0], report))
        revised = dict(chart, title=" ОТПРАВИТЬ  график. ")
        self.assertEqual(ai.save_tasks(self.radar, rows, [report, revised]), [added, original])
        self.assertEqual(ai.save_tasks(self.radar, rows, [report]), [added])
        self.assertEqual(ai.saved_tasks(self.radar)[0][:3], (original, "Готово", revised))
        self.assertEqual(study.plans(self.radar)[original], [("Проверить оси", True)])

    def test_summary_opens_first_and_tabs_show_matching_content(self):
        from views.dashboard_pages.neural_view import neural_view
        panel = neural_view(None, SimpleNamespace(radar=lambda: self.radar)).content
        _, tabs, filters, _, status, assistant, tasks, results = panel.controls
        self.assertEqual([tab.text for tab in tabs.tabs], ["Сводка", "Ассистент", "Все задания"])
        self.assertEqual(tabs.selected_index, 0)
        with patch.object(panel, "update"):
            for index in (0, 1, 2, 0):
                if index != tabs.selected_index:
                    tabs.selected_index = index
                    tabs.on_change(None)
                for control in (filters, status, results):
                    self.assertEqual(control.visible, index == 0)
                self.assertEqual(assistant.visible, index == 1)
                self.assertEqual(tasks.visible, index == 2)

    def test_broken_task_does_not_block_other_cards_or_recovery(self):
        from views.dashboard_pages.neural_view import neural_view
        rows = ai.batches(self.radar, "01.02.2026", "", (5,))[0][1]
        tasks = [dict(source=1, title=title, priority="Средний", explanation="Описание",
                      minutes=15, deadline="", criteria=[]) for title in ("Отчёт", "График")]
        first, second = ai.save_tasks(self.radar, rows, tasks)
        ai.save_state(self.radar, first, "В работе")
        account = SimpleNamespace(radar=lambda: self.radar)
        panel = neural_view(None, account).content
        tabs, cards = panel.controls[1], panel.controls[-2]
        tabs.selected_index = 2
        for damaged in ("{", "null", '{"title":"Отчёт"}'):
            with closing(sqlite3.connect(self.radar.db_path)) as db, db:
                db.execute("UPDATE neural_tasks SET details=? WHERE issue=?", (damaged, first))
            with patch.object(panel, "update"):
                tabs.on_change(None)
            self.assertEqual(len(cards.controls), 5)
            self.assertEqual(ai.save_tasks(self.radar, rows, tasks), [first, second])
            self.assertEqual(ai.saved_tasks(self.radar)[0][:3], (first, "В работе", tasks[0]))

    def test_task_check_can_retry_after_partial_failure(self):
        from datetime import date
        from views.dashboard_pages.task_check import TaskCheck
        account = SimpleNamespace(radar=lambda: self.radar, user=lambda: {})
        names = {None: "Все", (5, None): "Чат", (6, None): "Чат 2"}
        day = date(2026, 2, 1)
        check = TaskCheck(None, account, names, day, day, lambda: None, lambda _: None)
        result = {"tasks": [{"source": 1, "title": "Отчёт"}]}
        with patch.object(check, "update"), patch.object(ai, "complete", side_effect=[
                result, ai.AnalysisError("Нет подключения"), result, result]):
            asyncio.run(check.run(None))
            self.assertIn("Нет подключения", check.report.value)
            self.assertFalse(check.run_button.disabled)
            self.assertFalse(check.progress.visible)
            self.assertEqual(len(ai.saved_tasks(self.radar)), 1)
            asyncio.run(check.run(None))
        self.assertEqual(len(check.added), 1)
        self.assertEqual(len(ai.saved_tasks(self.radar)), 2)

    def test_concurrent_checks_add_once(self):
        rows = ai.batches(self.radar, "01.02.2026", "", (5,))[0][1]
        tasks = [dict(source=1, title=title) for title in ("Отчёт", "График")]
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = [pool.submit(ai.save_tasks, self.radar, rows, group, only_new=True)
                       for group in (tasks, tasks[::-1])]
        self.assertEqual(sorted(len(result.result()) for result in results), [0, 2])
        self.assertEqual({row[2]["title"] for row in ai.saved_tasks(self.radar)}, {"Отчёт", "График"})

    def test_new_thread_imported_in_another_tab(self):
        from views.dashboard_pages.neural_view import neural_view
        account = SimpleNamespace(radar=lambda: self.radar, user=lambda: {})
        panel = neural_view(None, account).content
        with closing(sqlite3.connect(self.radar.db_path)) as db, db:
            db.execute("INSERT INTO messages(owner_id,chat_id,chat_name,date,text) "
                       "VALUES(1,8,'Новый чат','2026-02-03 02:00:00','Новость')")
        button = panel.controls[2].content.controls[2].controls[0]
        with patch.object(panel, "update"), patch.object(ai, "generate", side_effect=[
                {"summary": "Первая часть", "tasks": []},
                {"summary": "Новость", "tasks": [], "events": [{"source": 1, "text": "Новость"}]},
                {"summary": "Итог", "ids": [1]}]):
            asyncio.run(button.on_click(None))
        self.assertIn("Переписок — 2", panel.controls[4].value)
        self.assertEqual(len(panel.controls[-1].controls), 2)

    def test_retry_after_database_error(self):
        from views.dashboard_pages.neural_view import neural_view
        account = SimpleNamespace(radar=lambda: self.radar)
        panel = neural_view(None, account).content
        tabs, cards = panel.controls[1], panel.controls[-2]
        tabs.selected_index = 2
        with patch.object(panel, "update"):
            with self.assertLogs("views.ui", level="ERROR"), patch.object(
                    ai, "saved_tasks", side_effect=sqlite3.OperationalError("locked")):
                tabs.on_change(None)
            retry = cards.controls[-1].content.controls[-1]
            self.assertEqual(retry.text, "Повторить")
            retry.on_click(None)
        self.assertIn("Найдено 0", cards.controls[2].value)

    def test_check_stop_ignores_late_answer(self):
        from datetime import date
        from views.dashboard_pages.task_check import TaskCheck
        account = SimpleNamespace(radar=lambda: self.radar, user=lambda: {})
        names = {None: "Все", (5, None): "Чат", (6, None): "Чат 2"}
        check = TaskCheck(None, account, names, date(2026, 2, 1), date(2026, 2, 3), lambda: None, lambda _: None)
        running, release = Event(), Event()

        def fake_complete(rows, **kwargs):
            self.assertTrue(kwargs["check"])
            self.assertIs(kwargs["radar"], self.radar)
            if rows[0][2] == "Б":
                running.set()
                release.wait(timeout=5)
            return {"tasks": [{"source": 1, "title": "Задание"}]}

        async def run():
            pending = asyncio.create_task(check.run(None))
            try:
                self.assertTrue(await asyncio.to_thread(running.wait, 3))
                check.stop(None)
            finally:
                release.set()
                await pending

        with patch.object(check, "update"), patch.object(ai, "complete", fake_complete):
            asyncio.run(run())
        self.assertFalse(check.run_button.disabled)
        self.assertEqual(len(ai.saved_tasks(self.radar)), 1)
        self.assertIn("остановлена", check.report.value)

    def test_one_summary_and_verified_chronology(self):
        parts = ai.batches(self.radar, "01.02.2026", "", None)
        digests = [ai.digest(key, rows, {
            "summary": "Часть", "events": [{"source": 1, "text": rows[0][2]},
                                           {"source": 111, "text": "Ложная ссылка"}]})
                   for key, rows in reversed(parts)]
        with patch.object(ai, "generate", return_value={"summary": "Итог", "ids": [2, 1, 1, 777]}):
            result = ai.merge_digests(digests)
        self.assertEqual(result["summary"], "Итог")
        self.assertEqual(result["events"], [
            ("2026-02-01 00:00:00", (5, None), "А"),
            ("2026-02-01 14:15:00", (6, None), "Б")])

    def test_late_response_cannot_replace_new_period(self):
        from views.dashboard_pages.neural_view import neural_view
        account = SimpleNamespace(radar=lambda: self.radar, user=lambda: {})
        panel = neural_view(None, account).content
        filters = panel.controls[2].content.controls
        analyze = filters[2].controls[0].on_click
        last_day = filters[1].controls[1].on_click
        results = panel.controls[-1]
        running, release = Event(), Event()

        def fake_complete(rows, *, radar):
            self.assertIs(radar, self.radar)
            body = rows[0][2]
            if body == "А":
                running.set()
                release.wait(timeout=5)
            return {"summary": body, "tasks": []}

        async def repeat():
            filters[1].controls[3].on_click(None)  # весь период
            previous = asyncio.create_task(analyze(None))
            try:
                self.assertTrue(await asyncio.to_thread(running.wait, 3))
                last_day(None)
                await analyze(None)
            finally:
                release.set()
                await previous
            self.assertEqual([card.content.controls[-1].value for card in results.controls], ["Г"])
            filters[0].value = "2"  # в этом чате за последний день нет сообщений
            await analyze(None)
            self.assertFalse(results.controls)

        with patch.object(panel, "update"), patch.object(ai, "complete", fake_complete):
            asyncio.run(repeat())

    def test_invalid_or_empty_period(self):
        for start, end in [("31.02.2026", ""), ("02.02.2026", "01.02.2026"), ("01.01.2026", "")]:
            with self.assertRaises(ai.AnalysisError):
                ai.batches(self.radar, start, end)

    def test_merge_failure_keeps_partial_results(self):
        from views.dashboard_pages.neural_view import neural_view
        account = SimpleNamespace(radar=lambda: self.radar, user=lambda: {})
        panel = neural_view(None, account).content
        filters = panel.controls[2].content.controls
        button = filters[2].controls[0]
        with patch.object(panel, "update"), patch.object(ai, "generate", side_effect=[
                {"summary": "Первая часть", "tasks": []},
                {"summary": "Вторая часть", "tasks": []},
                ai.AnalysisError("Лимит запросов")]) as generate:
            filters[1].controls[3].on_click(None)
            asyncio.run(button.on_click(None))
        self.assertIn("Лимит запросов", panel.controls[4].value)
        self.assertFalse(button.disabled)
        controls = panel.controls[-1].controls[0].content.controls
        self.assertEqual([item.value for item in controls[1:]], ["Первая часть", "Вторая часть"])
        self.assertEqual(generate.call_count, 3)
        self.assertTrue(all(call.kwargs["radar"] is self.radar for call in generate.call_args_list))

    @patch("yandex_gpt.credentials", return_value=("test-key", "test-folder"))
    @patch("yandex_gpt.requests.post")
    def test_api_validation(self, post, credentials):
        response = post.return_value
        response.status_code = 200
        task = dict(source=1, title="Сдать", explanation="Сдать отчёт", minutes=90, deadline="завтра")
        rows = [[1, "2026-02-01 12:00:00", "Сдать отчёт", 89123, 0]]

        def send():
            text = json.dumps(dict(summary="Отчёт", tasks=[task]))
            response.json.return_value = {"result": {"alternatives": [{"message": {"text": text}}]}}
            return ai.complete(rows)

        result = send()["tasks"][0]
        self.assertEqual(result["deadline"], "")
        self.assertEqual(result["priority"], "Средний")
        self.assertEqual(result["criteria"], [])
        self.assertNotIn("89123", str(post.call_args.kwargs["json"]))
        self.assertNotIn("test-key", str(post.call_args.kwargs["json"]))
        for key, bad in [("source", 2), ("minutes", -1), ("minutes", True), ("title", "")]:
            with patch.dict(task, {key: bad}), self.assertRaises(ai.AnalysisError):
                send()
        for code in (403, 429, 500):
            response.status_code = code
            with self.assertRaises(ai.AnalysisError):
                send()
