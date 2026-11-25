"""SQLite-based account registration, login, and server-side sessions."""
from __future__ import annotations

import hashlib
import hmac
import os
import re
import secrets
import sqlite3
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

AUTH_DB_PATH = os.environ.get(
    "MORI_AUTH_DB", str(Path(__file__).resolve().parent.parent / "data" / "auth.db")
)
SESSION_DAYS = 14
_EMAIL_RE = re.compile(r"^[^\s@]+@[^\s@]+\.[^\s@]+$")


def _connect():
    Path(AUTH_DB_PATH).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(AUTH_DB_PATH, timeout=10)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def init_auth_db():
    with _connect() as conn:
        conn.executescript("""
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
        """)


def _now():
    return datetime.now(timezone.utc)


def _hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    digest = hashlib.scrypt(password.encode("utf-8"), salt=salt, n=2**14, r=8, p=1)
    return "scrypt${}${}".format(salt.hex(), digest.hex())


def _verify_password(password: str, encoded: str) -> bool:
    if not isinstance(password, str):
        return False
    try:
        algorithm, salt_hex, digest_hex = encoded.split("$", 2)
        if algorithm != "scrypt":
            return False
        salt = bytes.fromhex(salt_hex)
        expected = bytes.fromhex(digest_hex)
        actual = hashlib.scrypt(password.encode("utf-8"), salt=salt, n=2**14, r=8, p=1)
        return hmac.compare_digest(actual, expected)
    except (ValueError, TypeError):
        return False


def register_user(email: str, display_name: str, password: str) -> dict:
    email = email.strip().lower() if isinstance(email, str) else ""
    display_name = display_name.strip() if isinstance(display_name, str) else ""
    if not _EMAIL_RE.fullmatch(email) or len(email) > 254:
        raise ValueError("請輸入有效的電子郵件地址。")
    if not display_name or len(display_name) > 60:
        raise ValueError("顯示名稱需為 1 至 60 個字元。")
    if not isinstance(password, str) or len(password) < 10 or len(password) > 256:
        raise ValueError("密碼長度需為 10 至 256 個字元。")

    user = {
        "id": str(uuid.uuid4()),
        "email": email,
        "display_name": display_name,
        "created_at": _now().isoformat(),
    }
    password_hash = _hash_password(password)
    try:
        with _connect() as conn:
            conn.execute(
                "INSERT INTO users (id, email, display_name, password_hash, created_at) VALUES (?, ?, ?, ?, ?)",
                (user["id"], email, display_name, password_hash, user["created_at"]),
            )
    except sqlite3.IntegrityError:
        raise ValueError("這個電子郵件已經註冊。") from None
    return user


def create_session(email: str, password: str) -> tuple[dict, str, str]:
    email = email.strip().lower() if isinstance(email, str) else ""
    with _connect() as conn:
        row = conn.execute(
            "SELECT id, email, display_name, password_hash, is_active FROM users WHERE email = ? COLLATE NOCASE",
            (email,),
        ).fetchone()
        if not row or not row["is_active"] or not _verify_password(password or "", row["password_hash"]):
            raise ValueError("電子郵件或密碼不正確。")
        token = secrets.token_urlsafe(32)
        now = _now()
        expires = now + timedelta(days=SESSION_DAYS)
        conn.execute(
            "INSERT INTO sessions (id, user_id, token_hash, created_at, expires_at) VALUES (?, ?, ?, ?, ?)",
            (str(uuid.uuid4()), row["id"], hashlib.sha256(token.encode()).hexdigest(), now.isoformat(), expires.isoformat()),
        )
        user = {"id": row["id"], "email": row["email"], "display_name": row["display_name"]}
    return user, token, expires.isoformat()


def get_user_for_token(token: str | None) -> dict | None:
    if not token:
        return None
    token_hash = hashlib.sha256(token.encode()).hexdigest()
    now = _now().isoformat()
    with _connect() as conn:
        conn.execute("DELETE FROM sessions WHERE expires_at <= ?", (now,))
        row = conn.execute(
            """SELECT u.id, u.email, u.display_name
               FROM sessions s JOIN users u ON u.id = s.user_id
               WHERE s.token_hash = ? AND s.expires_at > ? AND u.is_active = 1""",
            (token_hash, now),
        ).fetchone()
        return dict(row) if row else None


def delete_session(token: str | None):
    if not token:
        return
    token_hash = hashlib.sha256(token.encode()).hexdigest()
    with _connect() as conn:
        conn.execute("DELETE FROM sessions WHERE token_hash = ?", (token_hash,))


def user_database_paths(root: Path, user_id: str) -> tuple[str, str]:
    """Give each account separate SQLite files so existing tables stay isolated."""
    # user_id is generated by this server as a UUID; resolve under data/users only.
    safe_id = str(uuid.UUID(user_id))
    user_dir = root / "data" / "users" / safe_id
    user_dir.mkdir(parents=True, exist_ok=True)
    return str(user_dir / "mori.db"), str(user_dir / "chat.db")
