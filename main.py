import importlib
import json
import os
import re
import sqlite3
import sys
from datetime import datetime, timedelta

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt

from features.settings.preferences import config
from core.database import CLI_OWNER, Telegram_DB
from features.radar.filters import Message_Filters
from features.radar.tg_import import NotTelegramExport, Telegram_Export_Parser


class RadarError(Exception):
    """Ошибка ввода или настройки, которую можно показать пользователю."""


class TG_Radar:
    def __init__(self, owner_id: int = CLI_OWNER, db_path: str = None):
        """
        Главный класс: связывает импорт, базу данных и фильтры, выполняет команды из терминала
        """
        self.db = Telegram_DB(db_path or config.DB_PATH, owner_id)

    def short(self, text, length: int = config.TEXT_WIDTH) -> str:
        """
        Текст в одну строку, обрезанный до length символов
        """
        text = " ".join(str(text or "").split())
        return text if len(text) <= length else text[:length - 1] + "…"

    def parse_day(self, value: str, last_day: str) -> str:
        """
        Дата из ввода пользователя -> "ГГГГ-ММ-ДД".
        Понимает 22.10, 22.10.2026 и 2026-10-22; год по умолчанию — год последнего дня в базе (last_day)
        Исключения:
            ValueError — если дата написана неправильно или не существует (40.10)
        """
        if "-" in value:
            return datetime.strptime(value, config.DAY_FORMAT).strftime(config.DAY_FORMAT)
        parts = value.split(".")
        if len(parts) not in (2, 3):
            raise ValueError(f"неверный формат даты: {value}")
        year = int(parts[2]) if len(parts) == 3 else int(last_day[:4])
        try:
            return datetime(year, int(parts[1]), int(parts[0])).strftime(config.DAY_FORMAT)
        except OverflowError:
            raise ValueError("Дата вне допустимого диапазона") from None

    def require_data(self):
        """
        Дата последнего сообщения в базе. Если база пустая — сообщение пользователю и None
        """
        last_day = self.db.get_last_date()
        if last_day is None:
            print("База пустая, сначала import")
        return last_day

    def kind_label(self, kind: str) -> str:
        """
        Подпись вида даты для вывода
        """
        return "дедлайн" if kind == "deadline" else "событие"

    def print_rows(self, rows, empty_text: str, with_reasons: bool = False):
        """
        Вывод списка сообщений: (id, дата, место, отправитель, текст, баллы[, причины])
        with_reasons — показать третьей строкой, почему сообщение важное
        """
        if not rows:
            print(empty_text)
            return
        for row in rows:
            ref, date, place, sender, text, score = row[:6]
            print(f"#{ref:<5} [{score:>2}] {date[:16]}  {self.short(place, config.PLACE_WIDTH)} · "
                  f"{self.short(sender, config.NAME_WIDTH)}")
            print(f"        {self.short(text) or '(без текста)'}")
            if with_reasons:
                print(f"        почему: {self.short(row[6])}")

    def print_deadline(self, row, mark: str = " "):
        """
        Одна строка дедлайна: (id, дата, вид, место, текст); mark — цветной кружок срочности
        """
        deadline_id, date, kind, place, text = row
        print(f"{mark} {deadline_id:<4} {date}  {self.kind_label(kind):<8} "
              f"{self.short(place, config.PLACE_WIDTH):<{config.PLACE_WIDTH}} {self.short(text, config.SHORT_TEXT_WIDTH)}")

    def score_messages(self, only_new: bool = True) -> int:
        """
        Оценка сообщений фильтрами.
        only_new=True — только что импортированные (у них ещё нет оценки), заодно сохраняются их дедлайны.
        only_new=False — пересчёт всех оценок (rescore); дедлайны не трогаются, чтобы не потерять отметки done
        Возвращает:
            сколько сообщений оценено
        """
        filters = Message_Filters(self.db.get_my_message_keys())
        messages = self.db.get_messages_for_scoring(only_new)
        for msg in messages:
            verdict = filters.score(msg)
            self.db.save_score(msg["id"], verdict["score"], verdict["reasons"], verdict["is_question"])
            if only_new:
                self.db.insert_deadlines(msg["id"], verdict["deadlines"])
        self.db.update_answered()
        return len(messages)

    def cmd_import(self, args):
        print(self.import_file(" ".join(args) if args else config.EXPORT_PATH))

    def import_file(self, path: str) -> str:
        """
        Импорт result.json: сообщения -> база -> админы -> оценка новых сообщений
        """
        lines = []
        parser = Telegram_Export_Parser(config.MY_USER_ID)
        try:
            chats = parser.parse(path)
        except FileNotFoundError as e:
            raise RadarError("Файл не найден. Выберите result.json ещё раз.") from e
        except OSError as e:
            raise RadarError("Не удалось прочитать файл. Проверьте доступ к нему и повторите загрузку.") from e
        except UnicodeDecodeError as e:
            raise RadarError("Файл должен быть в кодировке UTF-8.") from e
        except json.JSONDecodeError as e:
            raise RadarError("Файл повреждён или имеет другой формат. В Telegram выберите «Машиночитаемый JSON».") from e
        except NotTelegramExport as e:
            raise RadarError("Это не экспорт Telegram. Подойдёт result.json из экспорта одного чата или из "
                             "полного экспорта (Настройки → Продвинутые → «Экспорт данных из Telegram»).") from e
        except (KeyError, TypeError, AttributeError, ValueError, RecursionError) as e:
            raise RadarError("Структура файла не соответствует экспорту Telegram Desktop.") from e
        if not any(records for _, _, records, _ in chats):
            if parser.kind == "full" and (config.WATCH_CHATS or not config.WATCH_ALL_PERSONAL):
                raise RadarError("Нет подходящих чатов. Проверьте фильтры импорта и типы чатов в настройках.")
            if parser.kind == "full":
                raise RadarError("В полном экспорте нет чатов с сообщениями. При экспорте отметьте "
                                 "«Личные чаты» и/или «Группы» и формат «Машиночитаемый JSON».")
            raise RadarError("В экспорте нет сообщений. Выберите чат с перепиской и повторите экспорт.")
        if parser.kind == "full":
            lines.append(f"Полный экспорт аккаунта: чатов для анализа {len(chats)}, "
                         f"пропущено {len(parser.skipped)} (Избранное, боты, чаты без сообщений).")
        if parser.my_id is None:
            lines.append("Telegram ID не задан в настройках: определение ответов ограничено.")

        try:
            with self.db.transaction():
                for chat_id, name, records, admins in chats:
                    added = self.db.insert_messages(records)
                    self.db.mark_admins(chat_id, admins)
                    lines.append(f"{self.short(name, config.PLACE_WIDTH):<{config.PLACE_WIDTH}} "
                                 f"сообщений: {len(records)}, новых: {added}, админов: {len(admins)}")
                scored = self.score_messages(only_new=True)
        except (ValueError, OverflowError, sqlite3.IntegrityError, sqlite3.InterfaceError,
                sqlite3.ProgrammingError, sqlite3.DataError) as e:
            raise RadarError("В экспорте есть некорректные данные. Импорт отменён. Попробуйте новый экспорт.") from e
        if not scored:
            lines.append("Все сообщения уже были в архиве. Дубликатов не добавлено.")
        lines.append(f"Оценено новых сообщений: {scored}")
        return "\n".join(lines)

    def cmd_day(self, args):
        """
        Главная команда — сводка за день: где сколько писали, что важного, новые дедлайны, кто ждёт ответа.
        day — последний день в базе, day 22.10 — конкретный день
        """
        last_day = self.require_data()
        if last_day is None:
            return
        try:
            day = self.parse_day(args[0], last_day) if args else last_day
        except ValueError:
            print("Не понял дату. Примеры: day 22.10, day 22.10.2026")
            return
        overview = self.db.get_day_overview(day, config.IMPORTANT_SCORE)
        total = sum(row[1] for row in overview)
        print(f"===== Сводка за {datetime.strptime(day, config.DAY_FORMAT):%d.%m.%Y}: {total} сообщений =====")
        if not overview:
            return

        print("\nГде писали (всего / важных):")
        for place, count, important in overview:
            print(f"  {self.short(place, config.PLACE_WIDTH):<{config.PLACE_WIDTH}} {count:>4} / {important}")

        print("\nВажное:")
        important = self.db.get_important(config.IMPORTANT_SCORE, day, day, limit=config.DAY_IMPORTANT_LIMIT)
        self.print_rows(important, "Ничего важного", with_reasons=True)

        deadlines = self.db.get_deadlines(created_on=day)
        if deadlines:
            print("\nНовые даты из сообщений этого дня:")
            for row in deadlines:
                self.print_deadline(row)

        unanswered = self.db.get_unanswered(day)
        if unanswered:
            print("\nЖдут моего ответа:")
            self.print_rows(unanswered, "")

    def cmd_important(self, args):
        """
        Важные сообщения за последние N дней до последнего сообщения в базе (по умолчанию IMPORTANT_DEFAULT_DAYS)
        """
        if args and (not args[0].isdigit() or int(args[0]) < 1):
            print("Пример: important 3 (число дней больше нуля)")
            return
        days = int(args[0]) if args else config.IMPORTANT_DEFAULT_DAYS
        last = self.require_data()
        if last is None:
            return
        first_day = datetime.strptime(last, config.DAY_FORMAT) - timedelta(days=days - 1)
        first = first_day.strftime(config.DAY_FORMAT)
        rows = self.db.get_important(config.IMPORTANT_SCORE, first, last)
        self.print_rows(rows, f"За {days} дн. важного нет")

    def cmd_show(self, args):
        """
        Сообщение целиком + почему у него такая оценка + найденные даты
        """
        if not args or not args[0].isdigit():
            print("Пример: show 12")
            return
        row = self.db.get_message(int(args[0]))
        if row is None:
            print("Нет такого сообщения")
            return
        ref, date, chat, topic, sender, text, score, reasons = row
        place = f"{chat} / {topic}" if topic else chat
        print(f"#{ref} {date[:16]}  {place} · {sender}  [{score} баллов]\n")
        print(text or "(без текста)")
        print("\nПочему:")
        for reason in (reasons or "ни один фильтр не сработал").split("; "):
            print(f"  • {reason}")
        for deadline_date, kind, raw in self.db.get_message_deadlines(ref):
            print(f"  📅 {deadline_date} ({kind}): «{raw}»")

    def cmd_deadlines(self, args):
        """
        Невыполненные дедлайны и события начиная с сегодняшнего дня.
        По умолчанию — только из важных сообщений, deadlines all — из всех.
        ⚪ — уже прошёл сегодня, 🔴 — меньше URGENT_DAYS дней, 🟡 — меньше SOON_DAYS, 🟢 — позже
        """
        now = datetime.now()
        min_score = None if "all" in args else config.IMPORTANT_SCORE
        today = now.replace(hour=0, minute=0).strftime(config.DEADLINE_FORMAT)
        rows = self.db.get_deadlines(date_from=today, min_score=min_score)
        if not rows:
            print("Дедлайнов нет")
            return
        for row in rows:
            deadline_time = datetime.strptime(row[1], config.DEADLINE_FORMAT)
            days_left = (deadline_time - now).days
            if deadline_time < now:
                mark = "⚪"
            elif days_left < config.URGENT_DAYS:
                mark = "🔴"
            elif days_left < config.SOON_DAYS:
                mark = "🟡"
            else:
                mark = "🟢"
            self.print_deadline(row, mark)
        print("Отметить выполненным: done <номер>")

    def cmd_done(self, args):
        """
        Отметить дедлайн выполненным (вместе с остальными датами из того же сообщения)
        """
        if not args or not args[0].isdigit():
            print("Пример: done 4")
            return
        closed = self.db.mark_deadline_done(int(args[0]))
        if closed:
            print(f"Готово ✓ (отмечено дат из этого сообщения: {closed})")
        else:
            print("Нет такого дедлайна")

    def cmd_unanswered(self, args):
        """
        Вопросы ко мне без ответа за всё время
        """
        self.print_rows(self.db.get_unanswered(), "Все вопросы отвечены")

    def cmd_search(self, args):
        """
        Поиск по тексту сообщений
        """
        if not args:
            print("Пример: search экзамен")
            return
        self.print_rows(self.db.search(" ".join(args)), "Ничего не найдено")

    def cmd_senders(self, args):
        """
        Самые активные участники с id — чтобы выбрать преподавателей для VIP_SENDERS
        """
        width = config.NAME_WIDTH
        print(f"{'имя':<{width}} {'id':<16} {'сообщ.':>6} {'важных':>6}")
        for sender, sender_id, total, important, is_admin in self.db.get_senders(config.IMPORTANT_SCORE):
            mark = " (админ)" if is_admin else ""
            print(f"{self.short(sender, width):<{width}} {sender_id:<16} {total:>6} {important:>6}{mark}")

    def cmd_stats(self, args):
        """
        Четыре графика на одной картинке: активность по дням, темы/чаты, участники, часы.
        Картинка сохраняется в STATS_DIR и сразу открывается
        """
        last = self.require_data()
        if last is None:
            return
        by_day = self.db.get_activity_by_day(config.IMPORTANT_SCORE, last, config.STATS_DAYS)
        places = self.db.get_top_places(config.IMPORTANT_SCORE)[::-1]
        senders = self.db.get_senders(config.IMPORTANT_SCORE, limit=config.TOP_LIMIT)[::-1]
        by_hour = dict(self.db.get_activity_by_hour())

        fig, ((ax1, ax2), (ax3, ax4)) = plt.subplots(2, 2, figsize=config.STATS_FIGSIZE)
        days = [row[0][5:] for row in by_day]
        ax1.plot(days, [row[1] for row in by_day], marker="o", label="все")
        ax1.plot(days, [row[2] for row in by_day], marker="o", color="crimson", label="важные")
        ax1.set_title(f"Сообщения по дням ({config.STATS_DAYS} дн.)")
        ax1.tick_params(axis="x", rotation=70, labelsize=8)
        ax1.legend()

        names = [self.short(row[0], config.PLACE_WIDTH) for row in places]
        ax2.barh(names, [row[1] for row in places], label="все")
        ax2.barh(names, [row[2] for row in places], color="crimson", label="важные")
        ax2.set_title("Темы и чаты")
        ax2.legend()

        names = [self.short(row[0], config.NAME_WIDTH) for row in senders]
        ax3.barh(names, [row[2] for row in senders], label="все")
        ax3.barh(names, [row[3] for row in senders], color="crimson", label="важные")
        ax3.set_title("Самые активные участники")
        ax3.legend()

        ax4.bar(range(24), [by_hour.get(hour, 0) for hour in range(24)])
        ax4.set_xticks(range(24))
        ax4.set_title("Активность по часам")

        path = os.path.join(config.STATS_DIR, f"stats_{datetime.now():%Y%m%d_%H%M%S}.png")
        fig.tight_layout()
        try:
            os.makedirs(config.STATS_DIR, exist_ok=True)
            fig.savefig(path, dpi=config.STATS_DPI)
        except OSError as e:
            print(f"Не удалось сохранить график в {config.STATS_DIR}: {e}")
            return
        finally:
            plt.close(fig)
        print(f"График сохранён: {path}")
        if hasattr(os, "startfile"):
            try:
                os.startfile(path)
            except OSError:
                print("Не удалось открыть картинку автоматически — откройте файл вручную")

    def cmd_rescore(self, args):
        print(self.rescore())

    def rescore(self) -> str:
        """
        Перечитать config.py и пересчитать оценки всех сообщений — без перезапуска программы
        """
        try:
            if self.db.owner_id == CLI_OWNER:
                from core import config as defaults
                importlib.reload(defaults)
        except (SyntaxError, NameError) as e:
            raise RadarError("Не удалось перечитать config.py. Проверьте настройки и повторите пересчёт.") from e
        with self.db.transaction():
            count = self.score_messages(only_new=False)
        return f"Пересчитано сообщений: {count}"

    def cmd_help(self, args):
        """
        Список команд
        """
        for name, (_, description) in self.get_commands().items():
            print(f"  {name:<11} {description}")

    def get_commands(self) -> dict:
        """
        Команда -> (функция, описание)
        """
        return {
            "import": (self.cmd_import, "import [путь] — загрузить result.json (по умолчанию EXPORT_PATH)"),
            "day": (self.cmd_day, "day [22.10] — сводка за день (по умолчанию последний день)"),
            "important": (self.cmd_important,
                          f"important [N] — важное за N дней (по умолчанию {config.IMPORTANT_DEFAULT_DAYS})"),
            "show": (self.cmd_show, "show <id> — сообщение целиком и почему оно важное"),
            "deadlines": (self.cmd_deadlines, "ближайшие дедлайны из важных сообщений (deadlines all — из всех)"),
            "done": (self.cmd_done, "done <номер> — дедлайн выполнен"),
            "unanswered": (self.cmd_unanswered, "вопросы ко мне без ответа"),
            "search": (self.cmd_search, "search <текст> — поиск"),
            "senders": (self.cmd_senders, "самые активные участники с id (для VIP_SENDERS)"),
            "stats": (self.cmd_stats, "графики статистики"),
            "rescore": (self.cmd_rescore, "перечитать config.py и пересчитать оценки"),
            "help": (self.cmd_help, "список команд"),
            "exit": (None, "выход"),
        }

    def run(self):
        """
        Главный цикл
        """
        commands = self.get_commands()
        count, chats, first, last = self.db.get_totals()
        if count:
            print(f"В базе {count} сообщений из {chats} чат(ов), с {first[:10]} по {last[:10]}")
        else:
            print("База пустая. Загрузите экспорт: import result.json")
        print("help — список команд, exit — выход\n")

        while True:
            try:
                line = input("> ").strip()
            except (EOFError, KeyboardInterrupt):
                break
            if not line:
                continue
            name, *args = line.split()
            if name == "exit":
                break
            if name not in commands:
                print("Неизвестная команда, help — список команд")
                continue
            try:
                commands[name][0](args)
            except RadarError as e:
                print(f"! {e}")
            except sqlite3.Error as e:
                print(f"! Ошибка базы данных: {e}")
            except re.error as e:
                print(f"! Неправильное регулярное выражение в config.py (KEYWORDS или MY_NAMES): {e}")
            except KeyboardInterrupt:
                print("\nКоманда прервана")
            print()


def main():
    """
    Точка входа: открыть базу, проверить таблицы, запустить цикл команд
    """
    try:
        app = TG_Radar()
    except sqlite3.Error as e:
        print(f"Не удалось открыть базу {config.DB_PATH}: {e}")
        sys.exit(1)
    try:
        app.db.initialize()
        app.run()
    except sqlite3.Error as e:
        print(f"Ошибка базы данных {config.DB_PATH}: {e}")
        sys.exit(1)
    finally:
        app.db.close()


if __name__ == "__main__":
    main()
