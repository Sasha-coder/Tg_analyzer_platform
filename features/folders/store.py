"""One local folder per chat. Removing a folder only removes its links."""

import sqlite3
from main import RadarError


def install(conn):
    conn.execute("""CREATE TABLE IF NOT EXISTS folders(
        id INTEGER PRIMARY KEY AUTOINCREMENT, owner INTEGER NOT NULL,
        name TEXT NOT NULL, folded TEXT NOT NULL,
        UNIQUE(owner, folded), UNIQUE(owner, id))""")
    conn.execute("""CREATE TABLE IF NOT EXISTS placements(
        owner INTEGER NOT NULL, chat INTEGER NOT NULL, folder INTEGER NOT NULL,
        PRIMARY KEY(owner,chat),
        FOREIGN KEY(owner,folder) REFERENCES folders(owner,id) ON DELETE CASCADE)""")
    conn.execute("CREATE INDEX IF NOT EXISTS by_folder ON placements(owner,folder)")


def scope(db, folder):
    """Connection-local projection filters before aggregation, ranking and LIMIT."""
    if folder is None:
        return
    conn = db.conn
    conn.execute("CREATE TEMP TABLE selection(owner INTEGER, folder INTEGER)")
    conn.execute("INSERT INTO selection VALUES (?,?)", (db.owner_id, folder))
    conn.execute("""CREATE TEMP VIEW messages AS
        SELECT m.* FROM main.messages m JOIN selection s ON m.owner_id=s.owner
        LEFT JOIN main.placements p ON p.owner=m.owner_id AND p.chat=m.chat_id
        WHERE COALESCE(p.folder,0)=s.folder""")
    conn.commit()
    conn.execute("PRAGMA query_only=ON")


class Folders:
    def __init__(self, account):
        self.account = account

    def snapshot(self):
        service = self.account.radar()
        with service.radar() as r:
            conn = r.db.conn
            conn.execute("BEGIN")
            folders = dict(
                conn.execute("SELECT id,name FROM folders WHERE owner=? ORDER BY folded", (service.owner_id,))
            )
            chats = conn.execute(
                """SELECT m.chat_id, COALESCE(m.chat_name,'Без названия'), COALESCE(p.folder,0), COUNT(*), MAX(m.id)
                FROM messages m LEFT JOIN placements p ON p.chat=m.chat_id AND p.owner=m.owner_id
                WHERE m.owner_id=? GROUP BY m.chat_id ORDER BY py_lower(m.chat_name)""",
                (service.owner_id,),
            )
            return folders, [tuple(row)[:4] for row in chats]

    def change(self, action, folder=0, name="", chat=None):
        service = self.account.radar()
        owner = service.owner_id
        with service.radar() as r, r.db.transaction():
            run = r.db.conn.execute
            if folder or action in ("rename", "delete"):
                if not run("SELECT 1 FROM folders WHERE owner=? AND id=?", (owner, folder)).fetchone():
                    raise RadarError("Папка удалена. Откройте раздел заново.")
            if action == "delete":
                run("DELETE FROM folders WHERE owner=? AND id=?", (owner, folder))
            elif action == "move":
                if not run("SELECT 1 FROM messages WHERE owner_id=? AND chat_id=?", (owner, chat)).fetchone():
                    raise RadarError("Чат недоступен. Обновите список.")
                if folder:
                    run(
                        """INSERT INTO placements VALUES(?,?,?) ON CONFLICT(owner,chat)
                        DO UPDATE SET folder=excluded.folder""",
                        (owner, chat, folder),
                    )
                else:
                    run("DELETE FROM placements WHERE owner=? AND chat=?", (owner, chat))
            elif action in ("create", "rename"):
                name = " ".join(name.split())
                if not 1 <= len(name) <= 42 or name.casefold() in ("все чаты", "без папки"):
                    raise RadarError("Введите другое название длиной от 1 до 42 символов.")
                try:
                    if action == "create":
                        return run(
                            "INSERT INTO folders(owner,name,folded) VALUES(?,?,?)",
                            (owner, name, name.casefold()),
                        ).lastrowid
                    run(
                        "UPDATE folders SET name=?,folded=? WHERE owner=? AND id=?",
                        (name, name.casefold(), owner, folder),
                    )
                except sqlite3.IntegrityError:
                    raise RadarError("Такая папка уже есть. Выберите другое название.") from None
            else:
                raise RadarError("Неизвестная операция с папкой.")
