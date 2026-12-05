import sqlite3
from datetime import datetime, timedelta, timezone

DB_PATH = "members_tracker.db"


def now_utc() -> datetime:
    return datetime.now(timezone.utc)


def get_conn():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def init_db():
    with get_conn() as conn:
        conn.executescript("""
        CREATE TABLE IF NOT EXISTS chats (
            chat_id INTEGER PRIMARY KEY,
            title TEXT NOT NULL,
            default_days INTEGER DEFAULT 30,
            auto_ban INTEGER DEFAULT 1,
            ban_only INTEGER DEFAULT 1,
            tracking INTEGER DEFAULT 1,
            created_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS members (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            chat_id INTEGER NOT NULL,
            user_id INTEGER NOT NULL,
            full_name TEXT DEFAULT '',
            username TEXT DEFAULT '',
            status TEXT DEFAULT 'active',
            is_lifetime INTEGER DEFAULT 0,
            joined_at TEXT NOT NULL,
            expires_at TEXT,
            note TEXT DEFAULT '',
            UNIQUE(chat_id, user_id)
        );

        CREATE TABLE IF NOT EXISTS invite_links (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            chat_id INTEGER NOT NULL,
            invite_link TEXT UNIQUE NOT NULL,
            label TEXT DEFAULT '',
            duration_days INTEGER,
            is_lifetime INTEGER DEFAULT 0,
            created_at TEXT NOT NULL
        );
        """)


def add_or_update_chat(chat_id: int, title: str):
    with get_conn() as conn:
        conn.execute("""
            INSERT INTO chats (chat_id, title, created_at)
            VALUES (?, ?, ?)
            ON CONFLICT(chat_id) DO UPDATE SET title = excluded.title
        """, (chat_id, title, now_utc().isoformat()))


def list_chats():
    with get_conn() as conn:
        return conn.execute("SELECT * FROM chats ORDER BY title ASC").fetchall()


def get_chat(chat_id: int):
    with get_conn() as conn:
        return conn.execute("SELECT * FROM chats WHERE chat_id = ?", (chat_id,)).fetchone()


def toggle_chat_setting(chat_id: int, field: str):
    allowed = {"auto_ban", "ban_only", "tracking"}
    if field not in allowed:
        return
    with get_conn() as conn:
        row = conn.execute(f"SELECT {field} FROM chats WHERE chat_id = ?", (chat_id,)).fetchone()
        if row:
            new_val = 0 if row[field] else 1
            conn.execute(f"UPDATE chats SET {field} = ? WHERE chat_id = ?", (new_val, chat_id))


def upsert_member(chat_id: int, user_id: int, full_name: str = "", username: str = "",
                  days: int | None = 30, lifetime: bool = False, note: str = ""):
    joined = now_utc()
    if lifetime:
        is_life = 1
        exp_iso = None
    else:
        is_life = 0
        d = 30 if days is None else days
        exp_iso = (joined + timedelta(days=d)).isoformat()

    with get_conn() as conn:
        conn.execute("""
            INSERT INTO members (chat_id, user_id, full_name, username, status, is_lifetime, joined_at, expires_at, note)
            VALUES (?, ?, ?, ?, 'active', ?, ?, ?, ?)
            ON CONFLICT(chat_id, user_id) DO UPDATE SET
                full_name = CASE WHEN excluded.full_name != '' THEN excluded.full_name ELSE members.full_name END,
                username = CASE WHEN excluded.username != '' THEN excluded.username ELSE members.username END,
                status = 'active',
                is_lifetime = excluded.is_lifetime,
                expires_at = excluded.expires_at,
                note = CASE WHEN excluded.note != '' THEN excluded.note ELSE members.note END
        """, (chat_id, user_id, full_name, username.lstrip("@"), is_life, joined.isoformat(), exp_iso, note))


def extend_member(chat_id: int, user_id: int, add_days: int | None = None, lifetime: bool = False):
    with get_conn() as conn:
        m = conn.execute(
            "SELECT * FROM members WHERE chat_id = ? AND user_id = ?", (chat_id, user_id)
        ).fetchone()
        if not m:
            return

        if lifetime:
            conn.execute("""
                UPDATE members SET status = 'active', is_lifetime = 1, expires_at = NULL
                WHERE chat_id = ? AND user_id = ?
            """, (chat_id, user_id))
            return

        base = now_utc()
        if m["expires_at"]:
            try:
                old_exp = datetime.fromisoformat(m["expires_at"])
                if old_exp > base:
                    base = old_exp
            except ValueError:
                pass

        new_exp = (base + timedelta(days=add_days or 30)).isoformat()
        conn.execute("""
            UPDATE members SET status = 'active', is_lifetime = 0, expires_at = ?
            WHERE chat_id = ? AND user_id = ?
        """, (new_exp, chat_id, user_id))


def mark_member_banned(chat_id: int, user_id: int):
    with get_conn() as conn:
        conn.execute(
            "UPDATE members SET status = 'banned' WHERE chat_id = ? AND user_id = ?",
            (chat_id, user_id)
        )


def get_member(chat_id: int, user_id: int):
    with get_conn() as conn:
        return conn.execute(
            "SELECT * FROM members WHERE chat_id = ? AND user_id = ?", (chat_id, user_id)
        ).fetchone()


def get_members_filtered(chat_id: int, filter_type: str = "active"):
    now = now_utc()
    soon = now + timedelta(days=7)
    with get_conn() as conn:
        rows = conn.execute("SELECT * FROM members WHERE chat_id = ? ORDER BY id DESC", (chat_id,)).fetchall()

    result = []
    for r in rows:
        if filter_type == "lifetime":
            if r["is_lifetime"] and r["status"] == "active":
                result.append(r)
        elif filter_type == "past":
            if r["status"] in ("expired", "banned"):
                result.append(r)
            elif not r["is_lifetime"] and r["expires_at"]:
                if datetime.fromisoformat(r["expires_at"]) <= now:
                    result.append(r)
        elif filter_type == "expiring":
            if r["status"] == "active" and not r["is_lifetime"] and r["expires_at"]:
                exp = datetime.fromisoformat(r["expires_at"])
                if now < exp <= soon:
                    result.append(r)
        else:  # active
            if r["status"] == "active":
                if r["is_lifetime"]:
                    result.append(r)
                elif r["expires_at"] and datetime.fromisoformat(r["expires_at"]) > now:
                    result.append(r)
    return result


def get_dashboard_counts(chat_id: int):
    return {
        "active": len(get_members_filtered(chat_id, "active")),
        "lifetime": len(get_members_filtered(chat_id, "lifetime")),
        "expiring": len(get_members_filtered(chat_id, "expiring")),
        "past": len(get_members_filtered(chat_id, "past")),
    }


def save_invite_link(chat_id: int, link: str, label: str, days: int | None, lifetime: bool):
    with get_conn() as conn:
        conn.execute("""
            INSERT INTO invite_links (chat_id, invite_link, label, duration_days, is_lifetime, created_at)
            VALUES (?, ?, ?, ?, ?, ?)
        """, (chat_id, link, label, days, 1 if lifetime else 0, now_utc().isoformat()))


def get_invite_link(link: str):
    with get_conn() as conn:
        return conn.execute("SELECT * FROM invite_links WHERE invite_link = ?", (link,)).fetchone()


def list_invite_links(chat_id: int):
    with get_conn() as conn:
        return conn.execute("SELECT * FROM invite_links WHERE chat_id = ? ORDER BY id DESC", (chat_id,)).fetchall()
          
