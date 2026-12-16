import base64
import contextlib
from datetime import datetime, timedelta
from uuid import uuid4

from features.settings.preferences import config
from features.alerts import mac_notifications
from features.insights import telegram_report
from features.insights import viz_charts
from features.settings import preferences
from features.folders.store import scope
from main import RadarError, TG_Radar


class RadarService:
    """
    Слой между веб-интерфейсом и существующим кодом проекта: вызывает TG_Radar / Telegram_DB
    и возвращает данные (словари и списки), а не печатает в терминал.
    Соединение с базой открывается на каждую операцию — обработчики Flet идут в разных потоках.
    """

    def __init__(self, owner_id: int, db_path: str):
        self.owner_id = owner_id
        self.db_path = db_path
        self.folder = None

    def filtered(self, folder):
        service = RadarService(self.owner_id, self.db_path)
        service.folder = folder
        return service

    def options(self):
        with self.radar():
            return preferences.options({key: getattr(config, key) for key in preferences.KEYS})

    @contextlib.contextmanager
    def radar(self):
        radar = TG_Radar(self.owner_id, self.db_path)
        try:
            scope(radar.db, self.folder)
            with preferences.using(preferences.read(radar.db)):
                yield radar
        finally:
            radar.db.close()

    @staticmethod
    def message_dict(row) -> dict:
        """
        (id, дата, место, отправитель, текст, баллы[, причины]) -> словарь
        """
        return {
            "id": row[0],
            "date": row[1][:16],
            "place": row[2],
            "sender": row[3],
            "text": row[4] or "",
            "score": row[5],
            "reasons": row[6] if len(row) > 6 else "",
        }

    # ---------- общее ----------
    def totals(self) -> dict | None:
        with self.radar() as radar:
            count, chats, first, last = radar.db.get_totals()
        if not count:
            return None
        return {"messages": count, "chats": chats, "first": first[:10], "last": last[:10]}

    def import_file(self, path: str) -> str:
        with self.radar() as radar:
            return radar.import_file(path)

    def rescore(self) -> str:
        with self.radar() as radar:
            return radar.rescore()

    # ---------- сводка и списки ----------
    def day_summary(self, day: str = None) -> dict | None:
        """
        Сводка за день (по умолчанию последний день в базе). ValueError — если дата написана неправильно
        """
        with self.radar() as radar:
            last = radar.db.get_last_date()
            if last is None:
                return None
            day = radar.parse_day(day.strip(), last) if day and day.strip() else last
            min_score = config.IMPORTANT_SCORE
            overview = radar.db.get_day_overview(day, min_score)
            important = radar.db.get_important(min_score, day, day, limit=config.DAY_IMPORTANT_LIMIT)
            deadlines = radar.db.get_deadlines(created_on=day, with_reminders=True)
            unanswered = radar.db.get_unanswered(day)
            dates = [self.deadline_dict(r) for r in deadlines]
        return {
            "day": day,
            "day_label": datetime.strptime(day, config.DAY_FORMAT).strftime("%d.%m.%Y"),
            "total": sum(row[1] for row in overview),
            "places": [{"place": r[0], "total": r[1], "important": r[2] or 0} for r in overview],
            "important": [self.message_dict(r) for r in important],
            "deadlines": dates,
            "unanswered": [self.message_dict(r) for r in unanswered],
        }

    def important(self, days: int, threshold=None, *, with_deadline=False) -> list[dict]:
        days = min(days, config.MAX_IMPORTANT_DAYS)
        with self.radar() as radar:
            last = radar.db.get_last_date()
            if last is None:
                return []
            start = (datetime.strptime(last, config.DAY_FORMAT) - timedelta(days=days - 1)).strftime(
                config.DAY_FORMAT
            )
            rows = radar.db.get_important(
                config.IMPORTANT_SCORE if threshold is None else threshold,
                start,
                last,
                with_deadline=with_deadline,
            )
        return [self.message_dict(r) for r in rows]

    def unanswered(self) -> list[dict]:
        with self.radar() as radar:
            return [self.message_dict(r) for r in radar.db.get_unanswered()]

    def find_posts(self, query):
        from features.search.query import find

        with self.radar() as radar:
            return find(radar.db, query, config.IMPORTANT_SCORE, config.LIST_LIMIT)

    def search(self, text: str) -> list[dict]:
        with self.radar() as radar:
            return [self.message_dict(r) for r in radar.db.search(text)]

    def message(self, ref: int) -> dict | None:
        with self.radar() as radar:
            row = radar.db.get_message(ref)
            if row is None:
                return None
            found = radar.db.get_message_deadlines(ref)
        ref, date, chat, topic, sender, text, score, reasons = row
        return {
            "id": ref,
            "date": date[:16],
            "place": f"{chat} / {topic}" if topic else chat,
            "sender": sender,
            "text": text or "",
            "score": score,
            "reasons": [x for x in (reasons or "").split("; ") if x],
            "deadlines": [{"date": d[0], "kind": d[1], "raw": d[2]} for d in found],
        }

    def senders(self) -> list[dict]:
        with self.radar() as radar:
            rows = radar.db.get_senders(config.IMPORTANT_SCORE)
        return [
            {"name": r[0], "id": r[1], "total": r[2], "important": r[3] or 0, "admin": bool(r[4])}
            for r in rows
        ]

    # ---------- дедлайны ----------
    @staticmethod
    def deadline_dict(row) -> dict:
        deadline_id, date, kind, place, text, message_ref, remind_at, mac_key, mac_label, push_id = row
        return {
            "id": deadline_id,
            "date": date,
            "kind": kind,
            "place": place,
            "text": text or "",
            "message_ref": message_ref,
            "remind_at": remind_at,
            "mac_key": mac_key,
            "mac_label": mac_label,
            "push_id": push_id,
            "level": RadarService.deadline_level(date),
        }

    @staticmethod
    def deadline_level(date: str) -> str:
        """
        past — прошёл, urgent — меньше URGENT_DAYS дней, soon — меньше SOON_DAYS, later — позже
        """
        now = datetime.now()
        when = datetime.strptime(date, config.DEADLINE_FORMAT)
        if when < now:
            return "past"
        days_left = (when - now).days
        if days_left < config.URGENT_DAYS:
            return "urgent"
        return "soon" if days_left < config.SOON_DAYS else "later"

    def deadlines(self, from_all_messages: bool = False, include_past: bool = False) -> list[dict]:
        date_from = None if include_past else datetime.now().strftime(config.DEADLINE_FORMAT)
        with self.radar() as radar:
            min_score = None if from_all_messages else config.IMPORTANT_SCORE
            rows = radar.db.get_deadlines(date_from=date_from, min_score=min_score, with_reminders=True)
            return [self.deadline_dict(r) for r in rows]

    def done(self, deadline_id: int) -> int:
        with self.radar() as radar, radar.db.transaction():
            keys = radar.db.message_mac_keys(deadline_id)
            closed = radar.db.mark_deadline_done(deadline_id, commit=False)
            if closed and keys:
                mac_notifications.cancel(keys)
            return closed

    # ---------- персональные напоминания ----------
    def reminders(self) -> list[dict]:
        """Напоминания остаются в списке до подтверждения, даже если приложение было закрыто."""
        with self.radar() as radar:
            rows = radar.db.get_deadlines(reminders_only=True)
            items = [self.deadline_dict(row) for row in rows]
        now = datetime.now().strftime(config.DATETIME_FORMAT)
        for item in items:
            item["due"] = item["remind_at"] <= now
        return items

    def set_reminder(
        self,
        deadline_id: int,
        choice: str,
        custom: str = "",
        *,
        mac: bool = False,
        push: bool = False,
        label: str = "",
    ) -> str:
        """Один сигнал на выбранный срок. Как и дедлайны, привязан к местному времени."""
        # На экран блокировки не передаём переписку. Подпись задаёт только сам пользователь.
        if push:
            from features.alerts import push_server

            if mac or not push_server.active or push_server.active.db_path != self.db_path:
                raise RadarError("Для системных уведомлений откройте TG Radar в режиме Web Push.")
            from features.alerts import push_delivery

            if not push_delivery.count_devices(self.db_path, self.owner_id):
                raise RadarError("Сначала подключите устройство в разделе «Напоминания».")
        if mac and (not isinstance(label, str) or len(label) > 80):
            raise RadarError("Введите название длиной до 80 символов.")
        mac_label = " ".join(label.split()) if mac else ""
        with self.radar() as radar, radar.db.transaction():
            row = radar.db.get_open_deadline(deadline_id)
            if not row:
                raise RadarError("Дедлайн недоступен или уже закрыт.")
            deadline = datetime.strptime(row["date"], config.DEADLINE_FORMAT)
            now = datetime.now().replace(microsecond=0)
            if deadline <= now:
                raise RadarError("Срок уже прошёл. Выберите другой дедлайн.")
            if choice == "quick":
                when = now + timedelta(seconds=15)
            elif choice == "minute":
                when = now + timedelta(minutes=1)
            elif choice == "hour":
                when = deadline - timedelta(hours=1)
            elif choice == "day":
                when = deadline - timedelta(days=1)
            elif choice == "custom":
                fmt = "%d.%m.%Y %H:%M"
                try:
                    when = datetime.strptime(custom, fmt)
                    if when.strftime(fmt) != custom:
                        raise ValueError
                except (TypeError, ValueError):
                    raise RadarError("Введите дату и время в формате ДД.ММ.ГГГГ ЧЧ:ММ.") from None
            else:
                raise RadarError("Выберите время напоминания.")
            if when <= now:
                raise RadarError("Это время уже прошло. Выберите более позднее время.")
            if when >= deadline:
                raise RadarError("Напоминание должно быть раньше дедлайна.")
            saved = when.strftime(config.DATETIME_FORMAT)
            old_key = row["mac_key"]
            key = (old_key or uuid4().hex) if mac else None
            if not radar.db.update_reminder(
                deadline_id, saved, mac_key=key, mac_label=mac_label, push_id=uuid4().hex if push else None
            ):
                raise RadarError("Дедлайн недоступен или уже закрыт.")
            # При переносе macOS заменит сигнал с прежним ID. При отказе откатываем запись в архиве.
            if key:
                mac_notifications.schedule(key, when, deadline, mac_label)
            elif old_key:
                mac_notifications.cancel([old_key])
            return saved

    def cancel_reminder(self, deadline_id: int, expected: str) -> bool:
        """Отмена и подтверждение снимают только сигнал, само задание остаётся открытым."""
        with self.radar() as radar, radar.db.transaction():
            row = radar.db.get_open_deadline(deadline_id)
            if not row or not radar.db.update_reminder(deadline_id, None, expected):
                return False
            if row["mac_key"]:
                mac_notifications.cancel([row["mac_key"]])
            return True

    # ---------- визуализация ----------
    def stats(self, dark: bool = False, days: int = None) -> dict | None:
        """
        Данные вкладки «Статистика» за последние days дней (по умолчанию config.STATS_DAYS):
        PNG всех графиков в base64, ключевые цифры (kpi) и сравнение последнего дня со средним
        """
        with self.radar() as radar:
            days = days or config.STATS_DAYS
            min_score = config.IMPORTANT_SCORE
            last = radar.db.get_last_date()
            if last is None:
                return None
            date_from = (datetime.strptime(last, config.DAY_FORMAT) - timedelta(days=days - 1)).strftime(
                config.DAY_FORMAT
            )
            by_day = radar.db.get_activity_by_day(min_score, last, days)
            places = radar.db.get_places_since(min_score, date_from)
            senders = radar.db.get_senders_since(min_score, date_from)
            by_hour = dict(radar.db.get_hours_since(date_from))
            short = radar.short

        images = viz_charts.render(by_day, places[::-1], senders[::-1], by_hour, days, dark)
        counts = [row[1] for row in by_day]
        benchmark = None
        if len(counts) >= 2:
            average = sum(counts[:-1]) / len(counts[:-1])
            benchmark = {
                "day": by_day[-1][0],
                "count": counts[-1],
                "average": round(average, 1),
                "diff": round(counts[-1] - average),
            }
        return {
            "png": base64.b64encode(images["all"]).decode("ascii"),
            "charts": {
                name: base64.b64encode(data).decode("ascii") for name, data in images.items() if name != "all"
            },
            "kpi": viz_charts.kpi(by_day, places, senders, by_hour, short),
            "benchmark": benchmark,
            "days": days,
            "last": last,
        }

    @staticmethod
    def report_caption(stats: dict) -> str:
        kpi = stats["kpi"]

        last = viz_charts.short_date(stats["last"])
        lines = [
            f"TG Radar · дайджест за {stats['days']} дн. (по {last}.{stats['last'][:4]})",
            f"Сообщений: {kpi['total']}, важных: {kpi['important']} ({kpi['important_pct']}%)",
        ]
        if kpi["peak_day"]:
            lines.append(
                f"Пик: {viz_charts.short_date(kpi['peak_day']['day'])} — {kpi['peak_day']['count']} сообщений"
            )
        if kpi["top_place"]:
            lines.append(f"Главный чат: {kpi['top_place']['name']} ({kpi['top_place']['count']})")
        if kpi["top_sender"]:
            lines.append(f"Самый активный: {kpi['top_sender']['name']} ({kpi['top_sender']['count']})")
        if kpi["peak_hour"]:
            lines.append(f"Пик по часам: {kpi['peak_hour']['hour']:02d}:00")
        return "\n".join(lines)

    def send_report(self, days: int = None, sender=None) -> dict:
        """
        Интеграция с Telegram: график + подпись уходят в чат. Один отчёт (аккаунт + последний день + период)
        отправляется один раз, повторный вызов вернёт status = duplicate. См. telegram_report.deliver
        """
        stats = self.stats(dark=False, days=days)
        if stats is None:
            raise RadarError("Нет данных для отчёта. Сначала загрузите экспорт в профиле.")
        key = f"{stats['last']}:{stats['days']}d"
        return telegram_report.deliver(
            self.db_path,
            self.owner_id,
            key,
            base64.b64decode(stats["png"]),
            self.report_caption(stats),
            sender,
        )

    def report_history(self, limit: int = 5) -> list[dict]:
        return telegram_report.history(self.db_path, self.owner_id, limit)
