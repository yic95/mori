# -*- coding: utf-8 -*-
"""Mori 單一 SQLite 資料庫與資料存取層。

所有帳號、Session、聊天、記憶、筆記與修訂資料都放在同一個資料庫檔案。
資料表皆以 user_id 作為租戶範圍；跨表關聯使用 (record_id, user_id)，
避免不同使用者以猜測到的 ID 讀取或關聯彼此的資料。
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
import uuid
import uuid
from pathlib import Path
from typing import Any

DEFAULT_DB_PATH = str(Path(__file__).resolve().parent.parent / "data" / "mori.db")
LEGACY_USER_ID = "legacy"


# 必須先建立 users，再建立 sessions，最後才建立所有使用者資料表。
AUTH_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS users (
    id TEXT PRIMARY KEY,
    email TEXT NOT NULL UNIQUE COLLATE NOCASE,
    display_name TEXT NOT NULL,
    password_hash TEXT NOT NULL,
    created_at TEXT NOT NULL,
    is_active INTEGER NOT NULL DEFAULT 1 CHECK (is_active IN (0, 1))
);

CREATE TABLE IF NOT EXISTS sessions (
    id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL,
    token_hash TEXT NOT NULL UNIQUE,
    created_at TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_sessions_user_id ON sessions(user_id);
CREATE INDEX IF NOT EXISTS idx_sessions_expires_at ON sessions(expires_at);
"""

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS conversations (
    id TEXT NOT NULL,
    user_id TEXT NOT NULL,
    started_at TEXT NOT NULL,
    PRIMARY KEY (id, user_id),
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS idx_conversations_user ON conversations(user_id, started_at);

CREATE TABLE IF NOT EXISTS messages (
    id TEXT NOT NULL,
    user_id TEXT NOT NULL,
    session_id TEXT NOT NULL,
    role TEXT NOT NULL CHECK(role IN ('user', 'assistant')),
    text TEXT NOT NULL,
    sent_at TEXT NOT NULL,
    PRIMARY KEY (id, user_id),
    FOREIGN KEY (session_id, user_id)
        REFERENCES conversations(id, user_id) ON DELETE CASCADE,
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS idx_messages_user_session
    ON messages(user_id, session_id, sent_at);

CREATE TABLE IF NOT EXISTS memories (
    id TEXT NOT NULL,
    user_id TEXT NOT NULL,
    logical_id TEXT NOT NULL,
    version INTEGER NOT NULL,
    topic_id TEXT NOT NULL,
    subject_id TEXT NOT NULL,
    event_id TEXT NOT NULL,
    relation TEXT NOT NULL,
    value TEXT NOT NULL,
    modality TEXT NOT NULL DEFAULT '已確定',
    status TEXT NOT NULL CHECK(status IN ('current', 'historical', 'corrected')),
    valid_from TEXT,
    valid_to TEXT,
    recorded_at TEXT NOT NULL,
    temporal_scope TEXT NOT NULL DEFAULT '未知',
    PRIMARY KEY (id, user_id),
    UNIQUE (user_id, logical_id, version),
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS idx_memories_user_status
    ON memories(user_id, status, valid_from, valid_to);

CREATE TABLE IF NOT EXISTS memory_sources (
    user_id TEXT NOT NULL,
    memory_id TEXT NOT NULL,
    message_id TEXT NOT NULL,
    quote TEXT,
    PRIMARY KEY (user_id, memory_id, message_id),
    FOREIGN KEY (memory_id, user_id)
        REFERENCES memories(id, user_id) ON DELETE CASCADE,
    FOREIGN KEY (message_id, user_id)
        REFERENCES messages(id, user_id) ON DELETE CASCADE,
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS notes (
    note_id TEXT NOT NULL,
    user_id TEXT NOT NULL,
    topic_id TEXT NOT NULL,
    title TEXT NOT NULL,
    event_date TEXT DEFAULT '2026-04-10',
    source_hash TEXT,
    memory_count INTEGER NOT NULL DEFAULT 0,
    message_count INTEGER NOT NULL DEFAULT 0,
    revision INTEGER NOT NULL DEFAULT 1,
    generator TEXT,
    dropped_sentences INTEGER NOT NULL DEFAULT 0,
    generated_at TEXT,
    user_edited_at TEXT,
    PRIMARY KEY (note_id, user_id),
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS idx_notes_user_topic ON notes(user_id, topic_id);

CREATE TABLE IF NOT EXISTS note_claims (
    claim_id TEXT NOT NULL,
    user_id TEXT NOT NULL,
    note_id TEXT NOT NULL,
    paragraph_no INTEGER NOT NULL,
    sentence_no INTEGER NOT NULL,
    sentence TEXT NOT NULL,
    version INTEGER NOT NULL DEFAULT 1,
    PRIMARY KEY (claim_id, user_id),
    UNIQUE (user_id, note_id, paragraph_no, sentence_no),
    FOREIGN KEY (note_id, user_id)
        REFERENCES notes(note_id, user_id) ON DELETE CASCADE,
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS claim_sources (
    user_id TEXT NOT NULL,
    claim_id TEXT NOT NULL,
    memory_id TEXT,
    message_id TEXT,
    PRIMARY KEY (user_id, claim_id, memory_id, message_id),
    CHECK ((memory_id IS NOT NULL AND message_id IS NULL) OR
           (memory_id IS NULL AND message_id IS NOT NULL)),
    FOREIGN KEY (claim_id, user_id)
        REFERENCES note_claims(claim_id, user_id) ON DELETE CASCADE,
    FOREIGN KEY (memory_id, user_id)
        REFERENCES memories(id, user_id) ON DELETE CASCADE,
    FOREIGN KEY (message_id, user_id)
        REFERENCES messages(id, user_id) ON DELETE CASCADE,
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_claim_sources_memory
    ON claim_sources(user_id, claim_id, memory_id) WHERE memory_id IS NOT NULL;
CREATE UNIQUE INDEX IF NOT EXISTS idx_claim_sources_message
    ON claim_sources(user_id, claim_id, message_id) WHERE message_id IS NOT NULL;

CREATE TABLE IF NOT EXISTS revisions (
    user_id TEXT NOT NULL,
    request_id TEXT NOT NULL,
    before_json TEXT NOT NULL,
    after_json TEXT NOT NULL,
    reason TEXT NOT NULL,
    recorded_at TEXT NOT NULL,
    PRIMARY KEY (user_id, request_id),
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS memory_search (
    user_id TEXT NOT NULL,
    memory_id TEXT NOT NULL,
    search_text TEXT NOT NULL,
    text_hash TEXT NOT NULL,
    tokens_json TEXT NOT NULL,
    vector_json TEXT NOT NULL,
    embedding_model TEXT NOT NULL,
    dimension INTEGER NOT NULL,
    prep_version TEXT NOT NULL,
    PRIMARY KEY (user_id, memory_id),
    FOREIGN KEY (memory_id, user_id)
        REFERENCES memories(id, user_id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS memory_recurrences (
    id TEXT NOT NULL,
    user_id TEXT NOT NULL,
    memory_id TEXT NOT NULL,
    frequency TEXT NOT NULL CHECK(frequency IN ('WEEKLY', 'MONTHLY')),
    interval_value INTEGER NOT NULL DEFAULT 1,
    weekdays_json TEXT,
    day_of_month INTEGER,
    start_date TEXT NOT NULL,
    end_date TEXT,
    timezone TEXT NOT NULL DEFAULT 'Asia/Taipei',
    PRIMARY KEY (id, user_id),
    FOREIGN KEY (memory_id, user_id)
        REFERENCES memories(id, user_id) ON DELETE CASCADE,
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS idx_recurrences_user_memory
    ON memory_recurrences(user_id, memory_id);

CREATE TABLE IF NOT EXISTS extraction_state (
    user_id TEXT NOT NULL,
    message_id TEXT NOT NULL,
    status TEXT NOT NULL CHECK(status IN ('done', 'skipped')),
    facts_found INTEGER NOT NULL DEFAULT 0,
    processed_at TEXT NOT NULL,
    PRIMARY KEY (user_id, message_id),
    FOREIGN KEY (message_id, user_id)
        REFERENCES messages(id, user_id) ON DELETE CASCADE,
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS memory_reviews (
    id TEXT NOT NULL,
    user_id TEXT NOT NULL,
    kind TEXT NOT NULL CHECK(kind IN ('uncertain', 'update_suspect')),
    status TEXT NOT NULL DEFAULT 'open'
        CHECK(status IN ('open', 'accepted', 'replaced', 'corrected', 'kept_both', 'rejected')),
    question TEXT NOT NULL,
    candidate_json TEXT NOT NULL,
    existing_memory_id TEXT,
    source_message_id TEXT,
    quote TEXT,
    created_at TEXT NOT NULL,
    resolved_at TEXT,
    PRIMARY KEY (id, user_id),
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS idx_reviews_user_status
    ON memory_reviews(user_id, status, created_at);

"""

# 舊程式相容名稱；聊天資料表不再使用另一個 DB。
CHAT_SCHEMA_SQL = SCHEMA_SQL

_USER_TABLES = (
    "conversations", "messages", "memories", "memory_sources", "notes",
    "note_claims", "claim_sources", "revisions", "memory_search",
    "memory_recurrences", "extraction_state", "memory_reviews",
)


def get_connection(db_path: str | None = None) -> sqlite3.Connection:
    """建立唯一資料庫的連線。呼叫端不得自行 sqlite3.connect。"""
    path = db_path or DEFAULT_DB_PATH
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, timeout=20)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA busy_timeout = 20000")
    return conn


def _execute_script(conn: sqlite3.Connection, script: str) -> None:
    for statement in script.split(";"):
        statement = statement.strip()
        if statement:
            conn.execute(statement)


def _table_exists(conn: sqlite3.Connection, table: str) -> bool:
    return conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
        (table,),
    ).fetchone() is not None


def _columns(conn: sqlite3.Connection, table: str) -> set[str]:
    if not _table_exists(conn, table):
        return set()
    return {row["name"] for row in conn.execute(f"PRAGMA table_info({table})")}


def _create_legacy_owner(conn: sqlite3.Connection) -> None:
    # 舊資料不應被任意併入第一個註冊者；放在停用的 legacy 帳號下保留。
    conn.execute(
        """INSERT OR IGNORE INTO users
           (id, email, display_name, password_hash, created_at, is_active)
           VALUES (?, ?, ?, ?, datetime('now'), 0)""",
        (LEGACY_USER_ID, "legacy@local.invalid", "舊版匯入資料", "!DISABLED!"),
    )


def _migrate_user_columns(conn: sqlite3.Connection) -> None:
    """將舊版沒有 user_id 的十張資料表搬到新版結構，舊資料歸屬停用 legacy 帳號。"""
    existing = [t for t in _USER_TABLES if _table_exists(conn, t)]
    if not existing:
        return
    needs_migration = any("user_id" not in _columns(conn, t) for t in existing)
    if not needs_migration:
        return

    _create_legacy_owner(conn)
    conn.commit()
    conn.execute("PRAGMA foreign_keys = OFF")
    try:
        conn.execute("BEGIN IMMEDIATE")
        renamed = {}
        for table in existing:
            old_name = f"_mori_old_{table}"
            if _table_exists(conn, old_name):
                conn.execute(f'DROP TABLE "{old_name}"')
            conn.execute(f'ALTER TABLE "{table}" RENAME TO "{old_name}"')
            renamed[table] = old_name

        _execute_script(conn, SCHEMA_SQL)

        # 依外鍵依賴順序搬移。僅複製新舊 schema 都存在的欄位。
        for table in _USER_TABLES:
            old_name = renamed.get(table)
            if not old_name:
                continue
            old_cols = _columns(conn, old_name)
            new_cols = _columns(conn, table)
            common = [c for c in old_cols if c in new_cols and c != "user_id"]
            has_user = "user_id" in old_cols
            insert_cols = common + ["user_id"]
            select_cols = [f'"{c}"' for c in common]
            if has_user:
                select_cols.append(
                    f"""CASE WHEN EXISTS (
                        SELECT 1 FROM users u WHERE u.id = "{old_name}".user_id
                    ) THEN "{old_name}".user_id ELSE '{LEGACY_USER_ID}' END"""
                )
            else:
                select_cols.append(f"'{LEGACY_USER_ID}'")
            if insert_cols:
                cols_sql = ", ".join(f'"{c}"' for c in insert_cols)
                vals_sql = ", ".join(select_cols)
                conn.execute(
                    f'INSERT OR IGNORE INTO "{table}" ({cols_sql}) '
                    f'SELECT {vals_sql} FROM "{old_name}"'
                )

        for old_name in renamed.values():
            conn.execute(f'DROP TABLE IF EXISTS "{old_name}"')
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.execute("PRAGMA foreign_keys = ON")


def _ensure_added_columns(conn: sqlite3.Connection) -> None:
    """既有資料庫補上後來新增的欄位（CREATE TABLE IF NOT EXISTS 不會改舊表）。"""
    if "temporal_scope" not in _columns(conn, "memories"):
        conn.execute("ALTER TABLE memories ADD COLUMN temporal_scope TEXT NOT NULL DEFAULT '未知'")
    if "quote" not in _columns(conn, "memory_sources"):
        conn.execute("ALTER TABLE memory_sources ADD COLUMN quote TEXT")
    if "user_edited_at" not in _columns(conn, "notes"):
        conn.execute("ALTER TABLE notes ADD COLUMN user_edited_at TEXT")


def _migrate_reviews_check(conn: sqlite3.Connection) -> None:
    """舊版 memory_reviews 的 status CHECK 不含 'corrected'；重建資料表（量很小）。"""
    row = conn.execute(
        "SELECT sql FROM sqlite_master WHERE type='table' AND name='memory_reviews'"
    ).fetchone()
    if not row or "'corrected'" in row["sql"]:
        return
    conn.execute("ALTER TABLE memory_reviews RENAME TO _mori_old_memory_reviews")
    conn.execute("DROP INDEX IF EXISTS idx_reviews_user_status")
    _execute_script(conn, SCHEMA_SQL)
    conn.execute("INSERT INTO memory_reviews SELECT * FROM _mori_old_memory_reviews")
    conn.execute("DROP TABLE _mori_old_memory_reviews")


def init_db(db_path: str | None = None, *, schema: str | None = None) -> None:
    """初始化單一 DB。先 users，再 sessions，再建立所有 user_id 業務資料表。"""
    with get_connection(db_path) as conn:
        _execute_script(conn, AUTH_SCHEMA_SQL)
        _migrate_user_columns(conn)
        _execute_script(conn, SCHEMA_SQL)
        _ensure_added_columns(conn)
        _migrate_reviews_check(conn)


# ---------------------------------------------------------------------
# 帳號 / Session 資料存取。密碼雜湊由 auth.py 計算，SQL 留在本模組。
# ---------------------------------------------------------------------

def db_insert_user(db_path: str | None, user: dict, password_hash: str) -> None:
    with get_connection(db_path) as conn:
        conn.execute(
            """INSERT INTO users
               (id, email, display_name, password_hash, created_at)
               VALUES (?, ?, ?, ?, ?)""",
            (user["id"], user["email"], user["display_name"],
             password_hash, user["created_at"]),
        )


def db_find_user_by_email(db_path: str | None, email: str):
    with get_connection(db_path) as conn:
        return conn.execute(
            """SELECT id, email, display_name, password_hash, is_active
               FROM users WHERE email = ? COLLATE NOCASE""",
            (email,),
        ).fetchone()


def db_insert_session(
    db_path: str | None, session_id: str, user_id: str,
    token_hash: str, created_at: str, expires_at: str
) -> None:
    with get_connection(db_path) as conn:
        conn.execute(
            """INSERT INTO sessions
               (id, user_id, token_hash, created_at, expires_at)
               VALUES (?, ?, ?, ?, ?)""",
            (session_id, user_id, token_hash, created_at, expires_at),
        )


def db_get_user_for_token(db_path: str | None, token_hash: str, now: str):
    with get_connection(db_path) as conn:
        conn.execute("DELETE FROM sessions WHERE expires_at <= ?", (now,))
        # Session 必須 JOIN 使用者，並確認帳號仍啟用。
        row = conn.execute(
            """SELECT u.id, u.email, u.display_name
               FROM sessions AS s
               INNER JOIN users AS u ON u.id = s.user_id
               WHERE s.token_hash = ?
                 AND s.expires_at > ?
                 AND u.is_active = 1""",
            (token_hash, now),
        ).fetchone()
        return dict(row) if row else None


def db_delete_session(db_path: str | None, token_hash: str) -> None:
    with get_connection(db_path) as conn:
        conn.execute("DELETE FROM sessions WHERE token_hash = ?", (token_hash,))


def compute_text_hash(search_text: str) -> str:
    return "sha256_" + hashlib.sha256(search_text.encode("utf-8")).hexdigest()[:16]


def build_search_text(mem: dict[str, Any]) -> str:
    return (
        f"人物：{mem['subject_id']}；事件：{mem['event_id']}；"
        f"關係：{mem['relation']}；值：{mem['value']}；"
        f"語氣：{mem.get('modality', '已確定')}"
    )


def export_snapshot(
    db_path: str | None, user_id: str
) -> dict[str, list[dict[str, Any]]]:
    """只匯出指定 user_id 的資料；每個 SELECT 都與 users JOIN 驗證所有權。"""
    tables = list(_USER_TABLES)
    result: dict[str, list[dict[str, Any]]] = {}
    with get_connection(db_path) as conn:
        for table in tables:
            rows = conn.execute(
                f"""SELECT t.* FROM "{table}" AS t
                    INNER JOIN users AS u ON u.id = t.user_id
                    WHERE t.user_id = ? AND u.is_active = 1""",
                (user_id,),
            ).fetchall()
            result[table] = [dict(row) for row in rows]
    return result


# ---------------------------------------------------------------------
# 領域資料存取 API：其餘模組不得自行撰寫 SQL。
# ---------------------------------------------------------------------

def db_load_chat_messages(db_path: str | None, user_id: str, session_id: str):
    with get_connection(db_path) as conn:
        rows = conn.execute(
            """SELECT m.id, m.session_id, m.role, m.text, m.sent_at
               FROM messages AS m
               INNER JOIN users AS u ON u.id = m.user_id
               WHERE m.user_id = ? AND m.session_id = ? AND u.is_active = 1
               ORDER BY m.sent_at, CASE m.role WHEN 'user' THEN 0 ELSE 1 END, m.id""",
            (user_id, session_id),
        ).fetchall()
        return [dict(row) for row in rows]


def db_existing_chat_messages(conn, user_id: str, session_id: str,
                              user_message_id: str, assistant_message_id: str):
    rows = conn.execute(
        """SELECT m.id, m.session_id, m.role, m.text, m.sent_at
           FROM messages AS m
           INNER JOIN users AS u ON u.id = m.user_id
           WHERE m.user_id = ? AND m.session_id = ? AND m.id IN (?, ?)
             AND u.is_active = 1
           ORDER BY m.sent_at, CASE m.role WHEN 'user' THEN 0 ELSE 1 END, m.id""",
        (user_id, session_id, user_message_id, assistant_message_id),
    ).fetchall()
    return [dict(row) for row in rows]


def db_find_existing_chat_messages(db_path: str | None, user_id: str, session_id: str,
                                    user_message_id: str, assistant_message_id: str):
    with get_connection(db_path) as conn:
        return db_existing_chat_messages(
            conn, user_id, session_id, user_message_id, assistant_message_id
        )


def db_recent_chat_messages(db_path: str | None, user_id: str, session_id: str, limit: int = 12):
    with get_connection(db_path) as conn:
        rows = conn.execute(
            """SELECT m.role, m.text FROM messages AS m
               INNER JOIN users AS u ON u.id = m.user_id
               WHERE m.user_id = ? AND m.session_id = ? AND u.is_active = 1
               ORDER BY m.sent_at DESC,
                        CASE m.role WHEN 'user' THEN 1 ELSE 0 END,
                        m.id DESC LIMIT ?""",
            (user_id, session_id, limit),
        ).fetchall()
        return [dict(row) for row in reversed(rows)]


def db_save_chat_turn(db_path: str | None, user_id: str, session_id: str,
                      sent_at: str, messages: list[dict]):
    with get_connection(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        existing = db_existing_chat_messages(
            conn, user_id, session_id, messages[0]["id"], messages[1]["id"]
        )
        if existing:
            user_row = next((row for row in existing if row["role"] == "user"), None)
            if not user_row or user_row["text"] != messages[0]["text"]:
                raise ValueError("這個送出識別碼已用於另一則訊息。")
            return existing
        conn.execute(
            "INSERT OR IGNORE INTO conversations (id, user_id, started_at) VALUES (?, ?, ?)",
            (session_id, user_id, sent_at),
        )
        conn.executemany(
            """INSERT INTO messages
               (id, user_id, session_id, role, text, sent_at)
               VALUES (:id, :user_id, :session_id, :role, :text, :sent_at)""",
            messages,
        )
        return messages




def db_store_memory(db_path: str | None, user_id: str, memory: dict,
                    search_record: dict, sources: list[dict] | None = None) -> dict:
    """以單一交易寫入一筆使用者記憶及其搜尋索引。"""
    init_db(db_path)
    with get_connection(db_path) as conn:
        try:
            conn.execute("BEGIN IMMEDIATE")
            user = conn.execute(
                "SELECT id FROM users WHERE id = ? AND is_active = 1",
                (user_id,),
            ).fetchone()
            if not user:
                raise ValueError("使用者不存在或帳號已停用。")
            conn.execute(
                """INSERT INTO memories (
                   id, user_id, logical_id, version, topic_id, subject_id,
                   event_id, relation, value, modality, status, valid_from,
                   valid_to, recorded_at, temporal_scope
                   ) VALUES (?, ?, ?, 1, ?, ?, ?, ?, ?, ?, 'current', ?, NULL, ?, ?)""",
                (memory["id"], user_id, memory["logical_id"], memory["topic_id"],
                 memory["subject_id"], memory["event_id"], memory["relation"],
                 memory["value"], memory["modality"], memory["valid_from"],
                 memory["recorded_at"], memory.get("temporal_scope", "未知")),
            )
            for src in sources or []:
                conn.execute(
                    "INSERT OR IGNORE INTO memory_sources (user_id, memory_id, message_id, quote) "
                    "VALUES (?, ?, ?, ?)",
                    (user_id, memory["id"], src["message_id"], src.get("quote")),
                )
            conn.execute(
                """INSERT INTO memory_search (
                   user_id, memory_id, search_text, text_hash, tokens_json,
                   vector_json, embedding_model, dimension, prep_version
                   ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (user_id, memory["id"], search_record["search_text"],
                 search_record["text_hash"], search_record["tokens_json"],
                 search_record["vector_json"], search_record["embedding_model"],
                 search_record["dimension"], search_record["prep_version"]),
            )
            conn.commit()
            return {**memory, "user_id": user_id, "version": 1,
                    "status": "current", "valid_to": None}
        except Exception:
            conn.rollback()
            raise


def db_fetch_memory_search_rows(db_path: str | None, user_id: str):
    with get_connection(db_path) as conn:
        rows = conn.execute(
            """SELECT m.*, ms.search_text, ms.text_hash, ms.tokens_json, ms.vector_json,
                      ms.embedding_model, ms.dimension
               FROM memories AS m
               INNER JOIN memory_search AS ms
                 ON m.id = ms.memory_id AND m.user_id = ms.user_id
               INNER JOIN users AS u ON u.id = m.user_id
               WHERE m.user_id = ? AND u.is_active = 1""",
            (user_id,),
        ).fetchall()
        return [dict(row) for row in rows]


def db_fetch_recurrences(db_path: str | None, user_id: str, memory_id: str):
    with get_connection(db_path) as conn:
        rows = conn.execute(
            """SELECT r.* FROM memory_recurrences AS r
               INNER JOIN users AS u ON u.id = r.user_id
               WHERE r.user_id = ? AND r.memory_id = ? AND u.is_active = 1""",
            (user_id, memory_id),
        ).fetchall()
        return [dict(row) for row in rows]


def db_import_case_rows(db_path: str | None, user_id: str, case_data: dict,
                        search_records: dict[str, dict]):
    init_db(db_path)
    with get_connection(db_path) as conn:
        try:
            conn.execute("BEGIN IMMEDIATE")
            for table in (
                "claim_sources", "note_claims", "notes", "memory_recurrences",
                "memory_search", "memory_sources", "memories", "messages",
                "conversations", "revisions",
            ):
                conn.execute(f'DELETE FROM "{table}" WHERE user_id = ?', (user_id,))

            for c in case_data.get("conversations", []):
                conn.execute(
                    "INSERT INTO conversations (id, user_id, started_at) VALUES (?, ?, ?)",
                    (f"{user_id}:{c['id']}", user_id, c["started_at"]),
                )

            for msg in case_data.get("messages", []):
                conn.execute(
                    """INSERT INTO messages
                       (id, user_id, session_id, role, text, sent_at)
                       VALUES (?, ?, ?, ?, ?, ?)""",
                    (msg["id"], user_id, f"{user_id}:{msg['session_id']}",
                     msg["role"], msg["text"], msg["sent_at"]),
                )

            for mem in case_data.get("memories", []):
                conn.execute(
                    """INSERT INTO memories (
                       id, user_id, logical_id, version, topic_id, subject_id,
                       event_id, relation, value, modality, status, valid_from,
                       valid_to, recorded_at
                       ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (mem["id"], user_id, mem["logical_id"], mem["version"],
                     mem["topic_id"], mem["subject_id"], mem["event_id"],
                     mem["relation"], mem["value"], mem.get("modality", "已確定"),
                     mem.get("status", "current"), mem.get("valid_from"),
                     mem.get("valid_to"), mem["recorded_at"]),
                )
                sr = search_records[mem["id"]]
                conn.execute(
                    """INSERT INTO memory_search (
                       user_id, memory_id, search_text, text_hash, tokens_json,
                       vector_json, embedding_model, dimension, prep_version
                       ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (user_id, mem["id"], sr["search_text"], sr["text_hash"],
                     sr["tokens_json"], sr["vector_json"], sr["embedding_model"],
                     sr["dimension"], sr["prep_version"]),
                )

            for row in case_data.get("memory_sources", []):
                conn.execute(
                    "INSERT INTO memory_sources (user_id, memory_id, message_id) VALUES (?, ?, ?)",
                    (user_id, row["memory_id"], row["message_id"]),
                )
            for note in case_data.get("notes", []):
                conn.execute(
                    """INSERT INTO notes
                       (note_id, user_id, topic_id, title, event_date)
                       VALUES (?, ?, ?, ?, ?)""",
                    (note["note_id"], user_id, note["topic_id"], note["title"],
                     note.get("event_date", "2026-04-10")),
                )
            for claim in case_data.get("note_claims", []):
                conn.execute(
                    """INSERT INTO note_claims
                       (claim_id, user_id, note_id, paragraph_no, sentence_no, sentence, version)
                       VALUES (?, ?, ?, ?, ?, ?, ?)""",
                    (claim["claim_id"], user_id, claim["note_id"], claim["paragraph_no"],
                     claim["sentence_no"], claim["sentence"], claim.get("version", 1)),
                )
            for ref in case_data.get("claim_refs", []):
                conn.execute(
                    "INSERT INTO claim_sources (user_id, claim_id, memory_id) VALUES (?, ?, ?)",
                    (user_id, ref["claim_id"], ref["memory_id"]),
                )
            for rec in case_data.get("memory_recurrences", []):
                conn.execute(
                    """INSERT INTO memory_recurrences (
                       id, user_id, memory_id, frequency, interval_value, weekdays_json,
                       day_of_month, start_date, end_date, timezone
                       ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (rec["id"], user_id, rec["memory_id"], rec["frequency"],
                     rec.get("interval_value", 1), rec.get("weekdays_json"),
                     rec.get("day_of_month"), rec["start_date"], rec.get("end_date"),
                     rec.get("timezone", "Asia/Taipei")),
                )
            conn.commit()
        except Exception:
            conn.rollback()
            raise


def db_get_correction_context(db_path: str | None, user_id: str, claim_id: str,
                              target_memory_id: str | None = None):
    with get_connection(db_path) as conn:
        claim = conn.execute(
            """SELECT nc.* FROM note_claims AS nc
               INNER JOIN users AS u ON u.id = nc.user_id
               WHERE nc.user_id = ? AND nc.claim_id = ? AND u.is_active = 1""",
            (user_id, claim_id),
        ).fetchone()
        if not claim:
            return None, [], None, []
        refs = conn.execute(
            """SELECT cr.memory_id FROM claim_sources AS cr
               INNER JOIN users AS u ON u.id = cr.user_id
               WHERE cr.user_id = ? AND cr.claim_id = ? AND cr.memory_id IS NOT NULL AND u.is_active = 1""",
            (user_id, claim_id),
        ).fetchall()
        if not refs:
            return dict(claim), [], None, []
        selected_id = target_memory_id or refs[0]["memory_id"]
        target = conn.execute(
            """SELECT m.* FROM memories AS m
               INNER JOIN users AS u ON u.id = m.user_id
               WHERE m.user_id = ? AND m.id = ? AND u.is_active = 1""",
            (user_id, selected_id),
        ).fetchone()
        if not target and selected_id != refs[0]["memory_id"]:
            target = conn.execute(
                """SELECT m.* FROM memories AS m
                   INNER JOIN users AS u ON u.id = m.user_id
                   WHERE m.user_id = ? AND m.id = ? AND u.is_active = 1""",
                (user_id, refs[0]["memory_id"]),
            ).fetchone()
        direct = []
        if target:
            direct = conn.execute(
                """SELECT nc.* FROM note_claims AS nc
                   INNER JOIN claim_sources AS cr
                     ON nc.claim_id = cr.claim_id AND nc.user_id = cr.user_id
                   INNER JOIN users AS u ON u.id = nc.user_id
                   WHERE nc.user_id = ? AND cr.memory_id = ? AND u.is_active = 1
                   ORDER BY nc.note_id, nc.paragraph_no, nc.sentence_no LIMIT 4""",
                (user_id, target["id"]),
            ).fetchall()
        return dict(claim), [dict(r) for r in refs], dict(target) if target else None, [dict(r) for r in direct]


def db_get_revision(db_path: str | None, user_id: str, request_id: str):
    with get_connection(db_path) as conn:
        row = conn.execute(
            """SELECT r.* FROM revisions AS r
               INNER JOIN users AS u ON u.id = r.user_id
               WHERE r.user_id = ? AND r.request_id = ? AND u.is_active = 1""",
            (user_id, request_id),
        ).fetchone()
        return dict(row) if row else None


def db_commit_correction(
    db_path: str | None, user_id: str, draft: dict, request_id: str,
    search_data: dict, now_str: str, simulate_failure_step: str | None = None
):
    if draft.get("user_id") != user_id:
        raise ValueError("找不到預覽草稿。")
    with get_connection(db_path) as conn:
        try:
            conn.execute("BEGIN IMMEDIATE")
            already_done = conn.execute(
                """SELECT r.* FROM revisions AS r
                   INNER JOIN users AS u ON u.id = r.user_id
                   WHERE r.user_id = ? AND r.request_id = ? AND u.is_active = 1""",
                (user_id, request_id),
            ).fetchone()
            if already_done:
                return {
                    "status": "idempotent_replay",
                    "request_id": request_id,
                    "message": "此 request_id 已完成提交，直接返回原結果（未重複寫入）",
                    "revision": dict(already_done),
                }
            cur_mem = conn.execute(
                """SELECT m.* FROM memories AS m
                   INNER JOIN users AS u ON u.id = m.user_id
                   WHERE m.user_id = ? AND m.id = ? AND u.is_active = 1""",
                (user_id, draft["target"]["memory_id"]),
            ).fetchone()
            if not cur_mem or cur_mem["version"] != draft["target"]["expected_version"]:
                raise RuntimeError("VERSION_CONFLICT: 目標記憶版本已改變，請重新產生預覽")

            last_conv = conn.execute(
                """SELECT c.id FROM conversations AS c
                   INNER JOIN users AS u ON u.id = c.user_id
                   WHERE c.user_id = ? AND u.is_active = 1
                   ORDER BY c.started_at DESC LIMIT 1""",
                (user_id,),
            ).fetchone()
            session_id = last_conv["id"] if last_conv else f"{user_id}:S01"
            conn.execute(
                "INSERT OR IGNORE INTO conversations (id, user_id, started_at) VALUES (?, ?, ?)",
                (session_id, user_id, now_str),
            )
            correction_message_id = "U_CORR_" + uuid.uuid4().hex[:6].upper()
            conn.execute(
                """INSERT INTO messages
                   (id, user_id, session_id, role, text, sent_at)
                   VALUES (?, ?, ?, 'user', ?, ?)""",
                (correction_message_id, user_id, session_id, draft["correction_text"], now_str),
            )

            operation = draft["operation"]
            new_memory_id = cur_mem["id"]
            if operation == "reword":
                pass
            elif operation == "direct_overwrite_B":
                conn.execute(
                    """UPDATE memories SET subject_id = ?, value = ?, valid_from = ?, recorded_at = ?
                       WHERE id = ? AND user_id = ?""",
                    (draft["after"]["subject_id"], draft["after"]["value"],
                     draft["after"]["valid_from"], now_str, cur_mem["id"], user_id),
                )
                conn.execute(
                    """UPDATE memory_search
                       SET search_text = ?, text_hash = ?, tokens_json = ?, vector_json = ?
                       WHERE memory_id = ? AND user_id = ?""",
                    (search_data["search_text"], search_data["text_hash"],
                     search_data["tokens_json"], search_data["vector_json"],
                     cur_mem["id"], user_id),
                )
                conn.execute(
                    """INSERT OR IGNORE INTO memory_sources
                       (user_id, memory_id, message_id) VALUES (?, ?, ?)""",
                    (user_id, cur_mem["id"], correction_message_id),
                )
            else:
                if operation == "correct":
                    conn.execute(
                        "UPDATE memories SET status = 'corrected' WHERE id = ? AND user_id = ?",
                        (cur_mem["id"], user_id),
                    )
                elif operation == "successor":
                    conn.execute(
                        """UPDATE memories SET status = 'historical', valid_to = ?
                           WHERE id = ? AND user_id = ?""",
                        (draft["after"]["valid_from"], cur_mem["id"], user_id),
                    )

                next_version = int(cur_mem["version"]) + 1
                prefix = cur_mem["id"].split("_v")[0]
                new_memory_id = f"{prefix}_v{next_version}"
                conn.execute(
                    """INSERT INTO memories (
                       id, user_id, logical_id, version, topic_id, subject_id, event_id,
                       relation, value, modality, status, valid_from, valid_to, recorded_at
                       ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'current', ?, NULL, ?)""",
                    (new_memory_id, user_id, cur_mem["logical_id"], next_version,
                     cur_mem["topic_id"], draft["after"]["subject_id"], cur_mem["event_id"],
                     draft["after"]["relation"], draft["after"]["value"],
                     draft["after"]["modality"], draft["after"]["valid_from"], now_str),
                )
                if simulate_failure_step == "after_memory_insert":
                    raise RuntimeError("SIMULATED_FAILURE: 記憶寫入後模擬中斷，測試交易回滾")
                conn.execute(
                    """INSERT INTO memory_search (
                       user_id, memory_id, search_text, text_hash, tokens_json, vector_json,
                       embedding_model, dimension, prep_version
                       ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'jieba-v1')""",
                    (user_id, new_memory_id, search_data["search_text"],
                     search_data["text_hash"], search_data["tokens_json"],
                     search_data["vector_json"],
                     search_data.get("embedding_model", "mock-8d"), search_data["dimension"]),
                )
                conn.execute(
                    "INSERT INTO memory_sources (user_id, memory_id, message_id) VALUES (?, ?, ?)",
                    (user_id, new_memory_id, correction_message_id),
                )

            if simulate_failure_step == "before_claims_update":
                raise RuntimeError("SIMULATED_FAILURE: 搜尋列寫入後、筆記更新前模擬例外")
            updated_count = 0
            for claim in draft["claims"]:
                if claim["decision"] != "rewrite":
                    continue
                conn.execute(
                    """UPDATE note_claims SET sentence = ?, version = version + 1
                       WHERE claim_id = ? AND version = ? AND user_id = ?""",
                    (claim["after_sentence"], claim["claim_id"],
                     claim["expected_version"], user_id),
                )
                updated_count += 1
                if new_memory_id != cur_mem["id"]:
                    conn.execute(
                        """UPDATE claim_sources SET memory_id = ?
                           WHERE claim_id = ? AND memory_id = ? AND user_id = ?""",
                        (new_memory_id, claim["claim_id"], cur_mem["id"], user_id),
                    )

            conn.execute(
                """INSERT INTO revisions
                   (user_id, request_id, before_json, after_json, reason, recorded_at)
                   VALUES (?, ?, ?, ?, ?, ?)""",
                (user_id, request_id, json.dumps(draft["before"], ensure_ascii=False),
                 json.dumps({**draft["after"], "new_memory_id": new_memory_id,
                             "method": draft["method"]}, ensure_ascii=False),
                 draft["reason"], now_str),
            )
            conn.commit()
            return {
                "status": "committed",
                "request_id": request_id,
                "new_memory_id": new_memory_id,
                "updated_claims_count": updated_count,
            }
        except Exception:
            conn.rollback()
            raise


def db_user_exists(db_path: str | None, user_id: str) -> bool:
    with get_connection(db_path) as conn:
        return conn.execute(
            "SELECT 1 FROM users WHERE id = ?", (user_id,)
        ).fetchone() is not None


def db_eval_memory(db_path: str | None, user_id: str, logical_id: str,
                  status: str | None = None, version: int | None = None):
    sql = """SELECT m.* FROM memories AS m
             INNER JOIN users AS u ON u.id = m.user_id
             WHERE m.user_id = ? AND m.logical_id = ? AND u.is_active = 1"""
    params: list[Any] = [user_id, logical_id]
    if status is not None:
        sql += " AND m.status = ?"
        params.append(status)
    if version is not None:
        sql += " AND m.version = ?"
        params.append(version)
    with get_connection(db_path) as conn:
        row = conn.execute(sql, params).fetchone()
        return dict(row) if row else None


def db_eval_claim(db_path: str | None, user_id: str, claim_id: str):
    with get_connection(db_path) as conn:
        row = conn.execute(
            """SELECT nc.* FROM note_claims AS nc
               INNER JOIN users AS u ON u.id = nc.user_id
               WHERE nc.user_id = ? AND nc.claim_id = ? AND u.is_active = 1""",
            (user_id, claim_id),
        ).fetchone()
        return dict(row) if row else None


# ---------------------------------------------------------------------
# 批次擷取：待處理訊息、處理狀態、待確認清單、記憶版本更新
# ---------------------------------------------------------------------

def db_pending_user_messages(db_path: str | None, user_id: str, limit: int = 200):
    """尚未擷取的使用者訊息（依時間排序）。"""
    with get_connection(db_path) as conn:
        rows = conn.execute(
            """SELECT m.id, m.session_id, m.text, m.sent_at
               FROM messages AS m
               INNER JOIN users AS u ON u.id = m.user_id
               WHERE m.user_id = ? AND m.role = 'user' AND u.is_active = 1
                 AND NOT EXISTS (
                   SELECT 1 FROM extraction_state AS e
                   WHERE e.user_id = m.user_id AND e.message_id = m.id)
               ORDER BY m.sent_at, m.id LIMIT ?""",
            (user_id, limit),
        ).fetchall()
        return [dict(r) for r in rows]


def db_users_with_pending_messages(db_path: str | None):
    """每位有待擷取訊息的使用者：未處理則數與最後一則的時間。"""
    with get_connection(db_path) as conn:
        rows = conn.execute(
            """SELECT m.user_id AS user_id, COUNT(*) AS pending, MAX(m.sent_at) AS last_sent_at
               FROM messages AS m
               INNER JOIN users AS u ON u.id = m.user_id AND u.is_active = 1
               WHERE m.role = 'user' AND NOT EXISTS (
                   SELECT 1 FROM extraction_state AS e
                   WHERE e.user_id = m.user_id AND e.message_id = m.id)
               GROUP BY m.user_id""",
        ).fetchall()
        return [dict(r) for r in rows]


def db_mark_messages_extracted(db_path: str | None, user_id: str,
                               rows: list[tuple[str, str, int]], processed_at: str) -> None:
    """rows: (message_id, 'done' | 'skipped', 擷取到的資訊筆數)。"""
    with get_connection(db_path) as conn:
        conn.executemany(
            """INSERT OR REPLACE INTO extraction_state
               (user_id, message_id, status, facts_found, processed_at)
               VALUES (?, ?, ?, ?, ?)""",
            [(user_id, mid, status, found, processed_at) for mid, status, found in rows],
        )


def db_find_current_memories(db_path: str | None, user_id: str, subject_id: str,
                             event_id: str, relation: str):
    with get_connection(db_path) as conn:
        rows = conn.execute(
            """SELECT m.* FROM memories AS m
               INNER JOIN users AS u ON u.id = m.user_id
               WHERE m.user_id = ? AND u.is_active = 1 AND m.status = 'current'
                 AND m.subject_id = ? AND m.event_id = ? AND m.relation = ?
               ORDER BY m.recorded_at""",
            (user_id, subject_id, event_id, relation),
        ).fetchall()
        return [dict(r) for r in rows]


def db_get_memory(db_path: str | None, user_id: str, memory_id: str):
    with get_connection(db_path) as conn:
        row = conn.execute(
            "SELECT * FROM memories WHERE user_id = ? AND id = ?", (user_id, memory_id)
        ).fetchone()
        return dict(row) if row else None


def db_list_memories(db_path: str | None, user_id: str) -> list[dict]:
    """列出指定使用者的所有記憶版本，並附上各筆記憶的聊天來源。"""
    with get_connection(db_path) as conn:
        rows = conn.execute(
            """SELECT m.*
               FROM memories AS m
               INNER JOIN users AS u ON u.id = m.user_id
               WHERE m.user_id = ? AND u.is_active = 1
               ORDER BY m.recorded_at DESC, m.logical_id, m.version DESC""",
            (user_id,),
        ).fetchall()
        memories = [dict(row) for row in rows]
        if not memories:
            return []
        sources = conn.execute(
            """SELECT ms.memory_id, ms.message_id, ms.quote,
                      msg.role, msg.text AS message_text, msg.sent_at
               FROM memory_sources AS ms
               INNER JOIN messages AS msg
                 ON msg.id = ms.message_id AND msg.user_id = ms.user_id
               WHERE ms.user_id = ?
               ORDER BY msg.sent_at, ms.message_id""",
            (user_id,),
        ).fetchall()
        by_memory: dict[str, list[dict]] = {}
        for source in sources:
            item = dict(source)
            memory_id = item.pop("memory_id")
            by_memory.setdefault(memory_id, []).append(item)
        for memory in memories:
            memory["sources"] = by_memory.get(memory["id"], [])
        return memories


def db_add_memory_source(db_path: str | None, user_id: str, memory_id: str,
                         message_id: str, quote: str | None = None) -> None:
    with get_connection(db_path) as conn:
        conn.execute(
            "INSERT OR IGNORE INTO memory_sources (user_id, memory_id, message_id, quote) "
            "VALUES (?, ?, ?, ?)",
            (user_id, memory_id, message_id, quote),
        )


def db_insert_review(db_path: str | None, user_id: str, review: dict) -> None:
    with get_connection(db_path) as conn:
        conn.execute(
            """INSERT INTO memory_reviews
               (id, user_id, kind, status, question, candidate_json,
                existing_memory_id, source_message_id, quote, created_at)
               VALUES (?, ?, ?, 'open', ?, ?, ?, ?, ?, ?)""",
            (review["id"], user_id, review["kind"], review["question"],
             review["candidate_json"], review.get("existing_memory_id"),
             review.get("source_message_id"), review.get("quote"), review["created_at"]),
        )


def db_list_reviews(db_path: str | None, user_id: str, status: str | None = "open"):
    with get_connection(db_path) as conn:
        sql = """SELECT r.* FROM memory_reviews AS r
                 INNER JOIN users AS u ON u.id = r.user_id
                 WHERE r.user_id = ? AND u.is_active = 1"""
        params: list = [user_id]
        if status:
            sql += " AND r.status = ?"
            params.append(status)
        sql += " ORDER BY r.created_at, r.id"
        return [dict(r) for r in conn.execute(sql, params).fetchall()]


def db_get_review(db_path: str | None, user_id: str, review_id: str):
    with get_connection(db_path) as conn:
        row = conn.execute(
            "SELECT * FROM memory_reviews WHERE user_id = ? AND id = ?", (user_id, review_id)
        ).fetchone()
        return dict(row) if row else None


def db_resolve_review(db_path: str | None, user_id: str, review_id: str,
                      status: str, resolved_at: str) -> bool:
    """只會把 open 的項目改成已處理；回傳是否真的更新（避免重複處理）。"""
    with get_connection(db_path) as conn:
        cur = conn.execute(
            """UPDATE memory_reviews SET status = ?, resolved_at = ?
               WHERE user_id = ? AND id = ? AND status = 'open'""",
            (status, resolved_at, user_id, review_id),
        )
        return cur.rowcount == 1


def db_replace_memory_version(db_path: str | None, user_id: str, old_memory_id: str,
                              new_memory: dict, search_record: dict,
                              sources: list[dict] | None = None, mode: str = "successor") -> dict:
    """單一交易：新增同 logical_id 的下一個版本。

    mode="successor"（狀態改變）：舊版改為 historical 並設 valid_to，新版從 new_memory["valid_from"] 起生效。
    mode="correct"（理解錯誤）：舊版標為 corrected（檢索排除），新版沿用舊版的 valid_from，
        因為更正的是「當時就理解錯了」，不是之後才改變。
    """
    if mode not in ("successor", "correct"):
        raise ValueError("不支援的更新類型。")
    init_db(db_path)
    with get_connection(db_path) as conn:
        try:
            conn.execute("BEGIN IMMEDIATE")
            old = conn.execute(
                """SELECT m.* FROM memories AS m
                   INNER JOIN users AS u ON u.id = m.user_id
                   WHERE m.user_id = ? AND m.id = ? AND m.status = 'current' AND u.is_active = 1""",
                (user_id, old_memory_id),
            ).fetchone()
            if not old:
                raise ValueError("找不到可更新的目前有效記憶。")
            version = old["version"] + 1
            if mode == "correct":
                new_memory = {**new_memory, "valid_from": old["valid_from"] or new_memory["valid_from"]}
                conn.execute(
                    "UPDATE memories SET status = 'corrected' WHERE user_id = ? AND id = ?",
                    (user_id, old_memory_id),
                )
            else:
                conn.execute(
                    "UPDATE memories SET status = 'historical', valid_to = ? WHERE user_id = ? AND id = ?",
                    (new_memory["valid_from"], user_id, old_memory_id),
                )
            conn.execute(
                """INSERT INTO memories (
                   id, user_id, logical_id, version, topic_id, subject_id,
                   event_id, relation, value, modality, status, valid_from,
                   valid_to, recorded_at, temporal_scope
                   ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'current', ?, NULL, ?, ?)""",
                (new_memory["id"], user_id, old["logical_id"], version, new_memory["topic_id"],
                 new_memory["subject_id"], new_memory["event_id"], new_memory["relation"],
                 new_memory["value"], new_memory["modality"], new_memory["valid_from"],
                 new_memory["recorded_at"], new_memory.get("temporal_scope", "未知")),
            )
            conn.execute(
                """INSERT INTO memory_search (
                   user_id, memory_id, search_text, text_hash, tokens_json,
                   vector_json, embedding_model, dimension, prep_version
                   ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (user_id, new_memory["id"], search_record["search_text"],
                 search_record["text_hash"], search_record["tokens_json"],
                 search_record["vector_json"], search_record["embedding_model"],
                 search_record["dimension"], search_record["prep_version"]),
            )
            for src in sources or []:
                conn.execute(
                    "INSERT OR IGNORE INTO memory_sources (user_id, memory_id, message_id, quote) "
                    "VALUES (?, ?, ?, ?)",
                    (user_id, new_memory["id"], src["message_id"], src.get("quote")),
                )
            conn.commit()
            return {**new_memory, "user_id": user_id, "logical_id": old["logical_id"],
                    "version": version, "status": "current", "valid_to": None}
        except Exception:
            conn.rollback()
            raise


def db_memories_needing_embedding(db_path: str | None, user_id: str | None, model_name: str):
    """embedding_model 與目前設定不同（或補算失敗標為 none）的記憶，供重新建立向量。"""
    with get_connection(db_path) as conn:
        sql = """SELECT ms.user_id, ms.memory_id, ms.search_text
                 FROM memory_search AS ms WHERE ms.embedding_model != ?"""
        params: list = [model_name]
        if user_id:
            sql += " AND ms.user_id = ?"
            params.append(user_id)
        return [dict(r) for r in conn.execute(sql, params).fetchall()]


def db_update_memory_embedding(db_path: str | None, user_id: str, memory_id: str,
                               vector_json: str, embedding_model: str, dimension: int) -> None:
    with get_connection(db_path) as conn:
        conn.execute(
            """UPDATE memory_search SET vector_json = ?, embedding_model = ?, dimension = ?
               WHERE user_id = ? AND memory_id = ?""",
            (vector_json, embedding_model, dimension, user_id, memory_id),
        )


# ---------------------------------------------------------------------
# 日記：沿用 notes / note_claims，所有來源統一存於 claim_sources
# ---------------------------------------------------------------------

def db_day_memories(db_path: str | None, user_id: str, day: str):
    """valid_from 落在該日（沒有 valid_from 則用 recorded_at 日期）且未被『理解錯誤』更正的記憶。"""
    with get_connection(db_path) as conn:
        rows = conn.execute(
            """SELECT m.* FROM memories AS m
               INNER JOIN users AS u ON u.id = m.user_id
               WHERE m.user_id = ? AND u.is_active = 1 AND m.status != 'corrected'
                 AND substr(COALESCE(m.valid_from, m.recorded_at), 1, 10) = ?
               ORDER BY m.recorded_at, m.id""",
            (user_id, day),
        ).fetchall()
        return [dict(r) for r in rows]


def db_user_messages_by_date_prefix(db_path: str | None, user_id: str, prefixes: list[str]):
    """sent_at 前 10 碼落在 prefixes 的使用者訊息（呼叫端再依時區精確篩選）。"""
    marks = ",".join("?" for _ in prefixes)
    with get_connection(db_path) as conn:
        rows = conn.execute(
            f"""SELECT m.id, m.text, m.sent_at FROM messages AS m
                INNER JOIN users AS u ON u.id = m.user_id
                WHERE m.user_id = ? AND m.role = 'user' AND u.is_active = 1
                  AND substr(m.sent_at, 1, 10) IN ({marks})
                ORDER BY m.sent_at, m.id""",
            (user_id, *prefixes),
        ).fetchall()
        return [dict(r) for r in rows]


def db_user_message_times(db_path: str | None, user_id: str):
    with get_connection(db_path) as conn:
        rows = conn.execute(
            """SELECT m.sent_at FROM messages AS m
               INNER JOIN users AS u ON u.id = m.user_id
               WHERE m.user_id = ? AND m.role = 'user' AND u.is_active = 1""",
            (user_id,),
        ).fetchall()
        return [r["sent_at"] for r in rows]


def db_get_memories_by_ids(db_path: str | None, user_id: str, ids: list[str]):
    if not ids:
        return []
    marks = ",".join("?" for _ in ids)
    with get_connection(db_path) as conn:
        rows = conn.execute(
            f"SELECT * FROM memories WHERE user_id = ? AND id IN ({marks})", (user_id, *ids)
        ).fetchall()
        return [dict(r) for r in rows]


def db_get_messages_by_ids(db_path: str | None, user_id: str, ids: list[str]):
    if not ids:
        return []
    marks = ",".join("?" for _ in ids)
    with get_connection(db_path) as conn:
        rows = conn.execute(
            f"SELECT id, role, text, sent_at FROM messages WHERE user_id = ? AND id IN ({marks})",
            (user_id, *ids),
        ).fetchall()
        return [dict(r) for r in rows]


def db_get_diary(db_path: str | None, user_id: str, entry_date: str):
    """日記即 topic_id=DIARY 的 note；句子來源統一由 claim_sources 表示。"""
    note_id = f"DIARY_{entry_date}"
    with get_connection(db_path) as conn:
        note = conn.execute(
            """SELECT n.* FROM notes AS n INNER JOIN users AS u ON u.id=n.user_id
               WHERE n.user_id=? AND n.note_id=? AND u.is_active=1""",
            (user_id, note_id),
        ).fetchone()
        if not note:
            return None
        claims = [dict(r) for r in conn.execute(
            "SELECT * FROM note_claims WHERE user_id=? AND note_id=? ORDER BY paragraph_no, sentence_no",
            (user_id, note_id),
        ).fetchall()]
        for claim in claims:
            sources = conn.execute(
                "SELECT memory_id, message_id FROM claim_sources WHERE user_id=? AND claim_id=?",
                (user_id, claim["claim_id"]),
            ).fetchall()
            claim["memory_ids"] = sorted(r["memory_id"] for r in sources if r["memory_id"])
            claim["message_ids"] = sorted(r["message_id"] for r in sources if r["message_id"])
        entry = {
            "user_id": user_id, "entry_date": entry_date, "note_id": note_id,
            **{k: note[k] for k in ("source_hash", "memory_count", "message_count", "revision", "generator", "dropped_sentences", "generated_at", "user_edited_at")}
        }
        return {"entry": entry, "note": dict(note), "claims": claims}


def db_list_diary_entries(db_path: str | None, user_id: str):
    with get_connection(db_path) as conn:
        rows = conn.execute(
            """SELECT event_date AS entry_date, generated_at, revision FROM notes
               WHERE user_id=? AND topic_id='DIARY' AND generated_at IS NOT NULL
               ORDER BY event_date DESC""", (user_id,),
        ).fetchall()
        return [dict(r) for r in rows]


def db_save_diary(db_path: str | None, user_id: str, entry_date: str, title: str,
                  paragraphs: list[list[dict]], meta: dict) -> dict:
    """日記使用共用 notes/note_claims/claim_sources schema；單一交易整篇取代。"""
    for para in paragraphs:
        for sentence in para:
            if not sentence["text"].strip() or not (sentence.get("memory_ids") or sentence.get("message_ids")):
                raise ValueError("日記的每一句都必須關聯至少一則記憶或聊天。")
    note_id = f"DIARY_{entry_date}"
    with get_connection(db_path) as conn:
        try:
            conn.execute("BEGIN IMMEDIATE")
            prev = conn.execute("SELECT revision FROM notes WHERE user_id=? AND note_id=?", (user_id, note_id)).fetchone()
            revision = (prev["revision"] + 1) if prev else 1
            conn.execute("DELETE FROM notes WHERE user_id=? AND note_id=?", (user_id, note_id))
            conn.execute(
                """INSERT INTO notes
                   (note_id,user_id,topic_id,title,event_date,source_hash,memory_count,message_count,revision,generator,dropped_sentences,generated_at)
                   VALUES (?,?,'DIARY',?,?,?,?,?,?,?,?,?)""",
                (note_id,user_id,title,entry_date,meta["source_hash"],meta["memory_count"],meta["message_count"],revision,meta["generator"],meta["dropped_sentences"],meta["generated_at"]),
            )
            for p_no, para in enumerate(paragraphs, 1):
                for s_no, sentence in enumerate(para, 1):
                    claim_id = f"DC_{entry_date}_{p_no}_{s_no}"
                    conn.execute(
                        """INSERT INTO note_claims (claim_id,user_id,note_id,paragraph_no,sentence_no,sentence,version)
                           VALUES (?,?,?,?,?,?,?)""",
                        (claim_id,user_id,note_id,p_no,s_no,sentence["text"],revision),
                    )
                    for memory_id in sentence.get("memory_ids", []):
                        conn.execute("INSERT OR IGNORE INTO claim_sources (user_id,claim_id,memory_id) VALUES (?,?,?)", (user_id,claim_id,memory_id))
                    for message_id in sentence.get("message_ids", []):
                        conn.execute("INSERT OR IGNORE INTO claim_sources (user_id,claim_id,message_id) VALUES (?,?,?)", (user_id,claim_id,message_id))
            conn.commit()
            return {"note_id": note_id, "revision": revision}
        except Exception:
            conn.rollback()
            raise


# ---------------------------------------------------------------------
# 使用者手動修改日記段落：同一個交易內同步記憶、改寫句子、保存歷史版本
# ---------------------------------------------------------------------

class DiaryConflict(Exception):
    """日記或記憶在規劃修改之後被其他操作更動；呼叫端應請使用者重新載入。"""


def db_claims_citing_memories(db_path: str | None, user_id: str, note_id: str,
                              memory_ids: list[str]) -> list[dict]:
    """某篇筆記中，引用了指定記憶的句子（用來標記『記憶更正後需要檢查的句子』）。"""
    if not memory_ids:
        return []
    marks = ",".join("?" for _ in memory_ids)
    with get_connection(db_path) as conn:
        rows = conn.execute(
            f"""SELECT nc.claim_id, nc.paragraph_no, nc.sentence_no, nc.sentence, cs.memory_id
                FROM claim_sources AS cs
                INNER JOIN note_claims AS nc ON nc.claim_id = cs.claim_id AND nc.user_id = cs.user_id
                WHERE cs.user_id = ? AND nc.note_id = ? AND cs.memory_id IN ({marks})
                ORDER BY nc.paragraph_no, nc.sentence_no""",
            (user_id, note_id, *memory_ids),
        ).fetchall()
        return [dict(r) for r in rows]


def _insert_memory_rows(conn: sqlite3.Connection, user_id: str, memory: dict,
                        search_record: dict, source: dict | None) -> None:
    conn.execute(
        """INSERT INTO memories (
           id, user_id, logical_id, version, topic_id, subject_id,
           event_id, relation, value, modality, status, valid_from,
           valid_to, recorded_at, temporal_scope
           ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'current', ?, NULL, ?, ?)""",
        (memory["id"], user_id, memory["logical_id"], memory.get("version", 1), memory["topic_id"],
         memory["subject_id"], memory["event_id"], memory["relation"], memory["value"],
         memory["modality"], memory["valid_from"], memory["recorded_at"],
         memory.get("temporal_scope", "未知")),
    )
    conn.execute(
        """INSERT INTO memory_search (
           user_id, memory_id, search_text, text_hash, tokens_json,
           vector_json, embedding_model, dimension, prep_version
           ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (user_id, memory["id"], search_record["search_text"], search_record["text_hash"],
         search_record["tokens_json"], search_record["vector_json"],
         search_record["embedding_model"], search_record["dimension"], search_record["prep_version"]),
    )
    if source:
        conn.execute(
            "INSERT OR IGNORE INTO memory_sources (user_id, memory_id, message_id, quote) VALUES (?, ?, ?, ?)",
            (user_id, memory["id"], source["message_id"], source.get("quote")),
        )


def db_apply_diary_edit(db_path: str | None, user_id: str, plan: dict) -> dict:
    """單一交易套用一次日記段落修改；任何一步失敗都完整回復（日記、記憶、歷史都不變）。

    plan 由 diary_edit 規劃：
      note_id, entry_date, paragraph_no, base_revision, old_texts（規劃時看到的原句，用來偵測衝突）,
      sentences[{text, memory_ids, message_ids}]（修改後該段落的所有句子，每句至少一個來源）,
      message（系統訊息，供新記憶當來源；可為 None）, corrections[{old_id, memory, search_record, quote}],
      additions[{memory, search_record, quote}], duplicates[{memory_id, quote}], reviews[...],
      source_hash, memory_count, history{before, after}, edited_at
    """
    for s in plan["sentences"]:
        if not s["text"].strip() or not (s.get("memory_ids") or s.get("message_ids")):
            raise ValueError("日記的每一句都必須關聯至少一則記憶或聊天。")
    note_id, p_no, date = plan["note_id"], plan["paragraph_no"], plan["entry_date"]
    msg = plan.get("message")
    with get_connection(db_path) as conn:
        try:
            conn.execute("BEGIN IMMEDIATE")
            note = conn.execute(
                "SELECT revision FROM notes WHERE user_id = ? AND note_id = ? AND topic_id = 'DIARY'",
                (user_id, note_id)).fetchone()
            if not note:
                raise DiaryConflict("找不到這天的日記。")
            if plan.get("base_revision") is not None and plan["base_revision"] != note["revision"]:
                raise DiaryConflict("日記已被更新，請重新載入後再修改。")
            current = [r["sentence"] for r in conn.execute(
                "SELECT sentence FROM note_claims WHERE user_id = ? AND note_id = ? AND paragraph_no = ? "
                "ORDER BY sentence_no", (user_id, note_id, p_no)).fetchall()]
            if current != plan["old_texts"]:
                raise DiaryConflict("這個段落已被更新，請重新載入後再修改。")

            if msg:
                conn.execute("INSERT OR IGNORE INTO conversations (id, user_id, started_at) VALUES (?, ?, ?)",
                             (msg["session_id"], user_id, msg["sent_at"]))
                conn.execute("INSERT INTO messages (id, user_id, session_id, role, text, sent_at) "
                             "VALUES (?, ?, ?, 'user', ?, ?)",
                             (msg["id"], user_id, msg["session_id"], msg["text"], msg["sent_at"]))
                conn.execute("INSERT INTO extraction_state (user_id, message_id, status, facts_found, processed_at) "
                             "VALUES (?, ?, 'skipped', 0, ?)", (user_id, msg["id"], plan["edited_at"]))
            source = lambda q: {"message_id": msg["id"], "quote": q} if msg else None  # noqa: E731

            for c in plan["corrections"]:  # 理解錯誤：舊版作廢，新版沿用原本的 valid_from
                old = conn.execute("SELECT version, logical_id FROM memories WHERE user_id = ? AND id = ? "
                                   "AND status = 'current'", (user_id, c["old_id"])).fetchone()
                if not old:
                    raise DiaryConflict("要更正的記憶已被其他操作更動，請重新載入後再修改。")
                conn.execute("UPDATE memories SET status = 'corrected' WHERE user_id = ? AND id = ?",
                             (user_id, c["old_id"]))
                _insert_memory_rows(conn, user_id, {**c["memory"], "logical_id": old["logical_id"],
                                                    "version": old["version"] + 1},
                                    c["search_record"], source(c["quote"]))
            for a in plan["additions"]:
                _insert_memory_rows(conn, user_id, a["memory"], a["search_record"], source(a["quote"]))
            for d in plan["duplicates"]:
                conn.execute("INSERT OR IGNORE INTO memory_sources (user_id, memory_id, message_id, quote) "
                             "VALUES (?, ?, ?, ?)", (user_id, d["memory_id"], msg["id"], d["quote"]))
            for r in plan["reviews"]:
                conn.execute(
                    """INSERT INTO memory_reviews (id, user_id, kind, status, question, candidate_json,
                       existing_memory_id, source_message_id, quote, created_at)
                       VALUES (?, ?, ?, 'open', ?, ?, ?, ?, ?, ?)""",
                    (r["id"], user_id, r["kind"], r["question"], r["candidate_json"],
                     r.get("existing_memory_id"), r.get("source_message_id"), r.get("quote"), r["created_at"]))

            conn.execute("DELETE FROM note_claims WHERE user_id = ? AND note_id = ? AND paragraph_no = ?",
                         (user_id, note_id, p_no))
            revision = note["revision"] + 1
            for s_no, s in enumerate(plan["sentences"], 1):
                claim_id = f"DC_{date}_{p_no}_{s_no}"
                conn.execute(
                    """INSERT INTO note_claims (claim_id, user_id, note_id, paragraph_no, sentence_no, sentence, version)
                       VALUES (?, ?, ?, ?, ?, ?, ?)""", (claim_id, user_id, note_id, p_no, s_no, s["text"], revision))
                for mid in dict.fromkeys(s.get("memory_ids", [])):
                    conn.execute("INSERT OR IGNORE INTO claim_sources (user_id, claim_id, memory_id) VALUES (?, ?, ?)",
                                 (user_id, claim_id, mid))
                for mid in dict.fromkeys(s.get("message_ids", [])):
                    conn.execute("INSERT OR IGNORE INTO claim_sources (user_id, claim_id, message_id) VALUES (?, ?, ?)",
                                 (user_id, claim_id, mid))
            conn.execute(
                """UPDATE notes SET revision = ?, source_hash = ?, memory_count = ?, user_edited_at = ?
                   WHERE user_id = ? AND note_id = ?""",
                (revision, plan["source_hash"], plan["memory_count"], plan["edited_at"], user_id, note_id))
            conn.execute(
                "INSERT INTO revisions (user_id, request_id, before_json, after_json, reason, recorded_at) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (user_id, plan["history_id"], json.dumps(plan["history"]["before"], ensure_ascii=False),
                 json.dumps(plan["history"]["after"], ensure_ascii=False),
                 f"diary_edit:{date}:p{p_no}", plan["edited_at"]))
            conn.commit()
            return {"revision": revision, "message_id": msg["id"] if msg else None}
        except Exception:
            conn.rollback()
            raise
