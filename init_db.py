import argparse
import sqlite3

from core import config
from core.app_db import Users
from core.database import CLI_OWNER, Telegram_DB


YES_ANSWERS = ("y", "yes", "д", "да")


def main() -> int:
    parser = argparse.ArgumentParser(description="Подготовка локальной базы TG Radar")
    actions = parser.add_mutually_exclusive_group()
    actions.add_argument("--assign-to", metavar="LOGIN", help="передать архив CLI указанному веб-аккаунту")
    actions.add_argument("--reset-cli", action="store_true", help="очистить архив CLI после подтверждения")
    args = parser.parse_args()

    try:
        db = Telegram_DB(config.DB_PATH)
    except sqlite3.Error as e:
        print(f"Не удалось открыть базу {config.DB_PATH}: {e}")
        return 1
    try:
        db.initialize()
        if args.assign_to:
            Users(config.DB_PATH)
            with db.transaction():
                user = db.conn.execute("SELECT id FROM users WHERE login = ?;",
                                       (args.assign_to.strip().lower(),)).fetchone()
                if user is None:
                    print("Веб-аккаунт с таким логином не найден.")
                    return 1
                result = db.conn.execute("UPDATE messages SET owner_id = ? WHERE owner_id = ?;", (user[0], CLI_OWNER))
            print(f"Передано сообщений: {result.rowcount}. Связанные даты и отметки выполнения сохранены.")
        elif args.reset_cli:
            answer = input("Удалить все сообщения и дедлайны из архива CLI? [y/N] ")
            if answer.strip().lower() not in YES_ANSWERS:
                print("Отменено")
                return 0
            with db.transaction():
                result = db.conn.execute("DELETE FROM messages WHERE owner_id = ?;", (CLI_OWNER,))
            print(f"Удалено сообщений из архива CLI: {result.rowcount}")
        else:
            print(f"База {config.DB_PATH} готова.")
    except (EOFError, KeyboardInterrupt):
        print("\nОтменено")
    except sqlite3.IntegrityError as e:
        if args.assign_to and getattr(e, "sqlite_errorcode", None) == sqlite3.SQLITE_CONSTRAINT_UNIQUE:
            print("В аккаунте уже есть совпадающие сообщения. Передача отменена, оба архива сохранены.")
        else:
            print(f"Ошибка целостности базы данных: {e}")
        return 1
    except sqlite3.Error as e:
        print(f"Ошибка базы данных: {e}")
        return 1
    finally:
        db.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
