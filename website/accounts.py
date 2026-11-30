"""Local account and session storage for the website.

Only password verifiers and hashes of session cookies are persisted.  Each
operation uses its own SQLite connection, so callers may use this store from
different request threads.  HTTP cookies, CSRF checks and rate limits belong to
the web adapter rather than this module.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import re
import secrets
import sqlite3
import time
import uuid
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator


_USERNAME = re.compile(r"[A-Za-z0-9_-]{3,40}\Z", re.ASCII)
_TOKEN = re.compile(r"[A-Za-z0-9_-]{43}\Z", re.ASCII)
_USER_ID = re.compile(r"[a-f0-9]{32}\Z", re.ASCII)
_SCRYPT_N = 32768
_SCRYPT_R = 8
_SCRYPT_P = 1
_SCRYPT_BYTES = 64
_SCRYPT_MAXMEM = 64 * 1024 * 1024
_DUMMY_SALT = b"website-account-dummy-verifier-v1"


def _derive(password: str, salt: bytes) -> bytes:
    return hashlib.scrypt(
        password.encode("utf-8"), salt=salt, n=_SCRYPT_N, r=_SCRYPT_R,
        p=_SCRYPT_P, dklen=_SCRYPT_BYTES, maxmem=_SCRYPT_MAXMEM,
    )


def _password_hash(password: str) -> str:
    salt = secrets.token_bytes(32)
    digest = _derive(password, salt)
    return "scrypt-v1$" + base64.b64encode(salt).decode("ascii") + "$" + base64.b64encode(digest).decode("ascii")


def _verify(password: str, encoded: str | None) -> bool:
    # A valid, unknown username still pays the same password-hashing cost.
    if encoded is None:
        candidate = _derive(password, _DUMMY_SALT)
        hmac.compare_digest(candidate, bytes(_SCRYPT_BYTES))
        return False
    try:
        version, salt_text, digest_text = encoded.split("$")
        if version != "scrypt-v1":
            return False
        salt = base64.b64decode(salt_text, validate=True)
        expected = base64.b64decode(digest_text, validate=True)
        if len(salt) != 32 or len(expected) != _SCRYPT_BYTES:
            return False
        return hmac.compare_digest(_derive(password, salt), expected)
    except (ValueError, TypeError, UnicodeError):
        return False


def _public(row: sqlite3.Row) -> dict:
    result = {key: row[key] for key in ("id", "username", "display_name", "role", "email")}
    result["email_verified"] = bool(row["email"])
    return result


def _valid_password(password: object) -> bool:
    return isinstance(password, str) and 10 <= len(password) <= 128 and not any(0xD800 <= ord(ch) <= 0xDFFF for ch in password)


def _username(username: object) -> str | None:
    if not isinstance(username, str) or _USERNAME.fullmatch(username) is None:
        return None
    return username.lower()


def _token_hash(token: object) -> str | None:
    if not isinstance(token, str) or _TOKEN.fullmatch(token) is None:
        return None
    return hashlib.sha256(token.encode("ascii")).hexdigest()


class Accounts:
    """Persistent users and revocable, expiring browser sessions."""

    def __init__(self, db_path: Path, session_seconds: int = 604800):
        if isinstance(session_seconds, bool) or not isinstance(session_seconds, int) or session_seconds <= 0:
            raise ValueError("登录有效期必须是正整数秒。")
        self.db_path = Path(db_path)
        self.session_seconds = session_seconds
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as connection:
            connection.execute("PRAGMA journal_mode=WAL")
            connection.executescript("""
                CREATE TABLE IF NOT EXISTS users (
                    id TEXT PRIMARY KEY,
                    username TEXT NOT NULL UNIQUE COLLATE NOCASE,
                    display_name TEXT NOT NULL,
                    password_hash TEXT NOT NULL,
                    created_at REAL NOT NULL,
                    role TEXT NOT NULL DEFAULT 'customer' CHECK (role IN ('customer', 'operator'))
                );
                CREATE TABLE IF NOT EXISTS sessions (
                    token_hash TEXT PRIMARY KEY,
                    user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                    csrf_token TEXT NOT NULL,
                    created_at REAL NOT NULL,
                    expires_at REAL NOT NULL
                );
                CREATE INDEX IF NOT EXISTS sessions_expiry ON sessions(expires_at);
                CREATE INDEX IF NOT EXISTS sessions_user ON sessions(user_id);
            """)
            # Existing private-site accounts stay customers after this migration.
            # No public registration or HTTP request may select an elevated role.
            # Serialize schema inspection and ALTER together across startup workers.
            connection.execute("BEGIN IMMEDIATE")
            columns = {row["name"] for row in connection.execute("PRAGMA table_info(users)")}
            if "role" not in columns:
                connection.execute("ALTER TABLE users ADD COLUMN role TEXT NOT NULL DEFAULT 'customer' CHECK (role IN ('customer', 'operator'))")
            if "email" not in columns:
                connection.execute("ALTER TABLE users ADD COLUMN email TEXT")
            if "credential_version" not in columns:
                connection.execute("ALTER TABLE users ADD COLUMN credential_version INTEGER NOT NULL DEFAULT 0")
            connection.execute("CREATE UNIQUE INDEX IF NOT EXISTS users_verified_email ON users(email COLLATE NOCASE) WHERE email IS NOT NULL")

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        connection = sqlite3.connect(self.db_path, timeout=10)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys=ON")
        try:
            with connection:
                yield connection
        finally:
            connection.close()

    def register(self, username: str, password: str, display_name: str = "") -> dict:
        normalized = _username(username)
        if normalized is None:
            raise ValueError("用户名须为 3–40 位英文字母、数字、下划线或连字符。")
        if not _valid_password(password):
            raise ValueError("密码须为 10–128 个字符。")
        if not isinstance(display_name, str) or len(display_name) > 60 or any(ord(ch) < 32 or ord(ch) == 127 or 0xD800 <= ord(ch) <= 0xDFFF for ch in display_name):
            raise ValueError("显示名称最多 60 个字符，不能包含控制字符。")
        display_name = display_name.strip() or normalized
        user_id = uuid.uuid4().hex
        verifier = _password_hash(password)
        try:
            with self._connect() as connection:
                connection.execute(
                    "INSERT INTO users (id, username, display_name, password_hash, created_at) VALUES (?, ?, ?, ?, ?)",
                    (user_id, normalized, display_name, verifier, time.time()),
                )
        except sqlite3.IntegrityError as error:
            raise ValueError("这个用户名已被使用，请换一个。") from error
        return {"id": user_id, "username": normalized, "display_name": display_name, "role": "customer", "email": None, "email_verified": False}

    def get_user(self, user_id: str) -> dict | None:
        if not isinstance(user_id, str) or not _USER_ID.fullmatch(user_id):
            return None
        with self._connect() as connection:
            row = connection.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
        return _public(row) if row else None

    def list_users(self) -> list[dict]:
        """Local administration view; contains no password or session material."""
        with self._connect() as connection:
            rows = connection.execute("SELECT * FROM users ORDER BY created_at, username").fetchall()
        return [_public(row) for row in rows]

    def set_role(self, username: str, role: str) -> dict:
        """Explicit local administration operation, never exposed by the API."""
        normalized = _username(username)
        if normalized is None or role not in ("customer", "operator"):
            raise ValueError("用户名或角色无效。")
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute("SELECT * FROM users WHERE username = ?", (normalized,)).fetchone()
            if row is None:
                raise KeyError("账户不存在。")
            if row["role"] != role:
                connection.execute("UPDATE users SET role = ? WHERE id = ?", (role, row["id"]))
                connection.execute("DELETE FROM sessions WHERE user_id = ?", (row["id"],))
            updated = connection.execute("SELECT * FROM users WHERE id = ?", (row["id"],)).fetchone()
        return _public(updated)

    def authenticate(self, username: str, password: str) -> dict | None:
        normalized = _username(username)
        if normalized is None or not _valid_password(password):
            return None
        with self._connect() as connection:
            row = connection.execute("SELECT * FROM users WHERE username = ?", (normalized,)).fetchone()
        if not _verify(password, row["password_hash"] if row else None):
            return None
        return _public(row)

    def new_session(self, user_id: str) -> dict:
        if not isinstance(user_id, str) or not _USER_ID.fullmatch(user_id):
            raise ValueError("账户不存在，请重新登录。")
        token = secrets.token_urlsafe(32)
        csrf_token = secrets.token_urlsafe(32)
        timestamp = time.time()
        with self._connect() as connection:
            row = connection.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
            if row is None:
                raise ValueError("账户不存在，请重新登录。")
            connection.execute("DELETE FROM sessions WHERE expires_at <= ?", (timestamp,))
            connection.execute(
                "INSERT INTO sessions (token_hash, user_id, csrf_token, created_at, expires_at) VALUES (?, ?, ?, ?, ?)",
                (_token_hash(token), user_id, csrf_token, timestamp, timestamp + self.session_seconds),
            )
        return {"token": token, "csrf_token": csrf_token, "user": _public(row)}

    def authenticate_session(self, username: str, password: str) -> dict | None:
        """Authenticate and issue the cookie under the same write lock as a reset.

        HTTP login must use this operation, not authenticate() followed by
        new_session(), which could otherwise reintroduce a session after reset.
        """
        normalized = _username(username)
        if normalized is None or not _valid_password(password):
            return None
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute("SELECT * FROM users WHERE username = ?", (normalized,)).fetchone()
            if not _verify(password, row["password_hash"] if row else None):
                return None
            timestamp = time.time()
            token = secrets.token_urlsafe(32)
            csrf_token = secrets.token_urlsafe(32)
            connection.execute("DELETE FROM sessions WHERE expires_at <= ?", (timestamp,))
            connection.execute(
                "INSERT INTO sessions (token_hash, user_id, csrf_token, created_at, expires_at) VALUES (?, ?, ?, ?, ?)",
                (_token_hash(token), row["id"], csrf_token, timestamp, timestamp + self.session_seconds),
            )
            return {"token": token, "csrf_token": csrf_token, "user": _public(row)}

    def get_session(self, token: str) -> dict | None:
        digest = _token_hash(token)
        if digest is None:
            return None
        timestamp = time.time()
        with self._connect() as connection:
            row = connection.execute(
                "SELECT u.id, u.username, u.display_name, u.role, u.email, s.csrf_token, s.expires_at "
                "FROM sessions s JOIN users u ON u.id = s.user_id WHERE s.token_hash = ?",
                (digest,),
            ).fetchone()
            if row is None:
                return None
            if row["expires_at"] <= timestamp:
                connection.execute("DELETE FROM sessions WHERE token_hash = ?", (digest,))
                return None
        return {"token": token, "csrf_token": row["csrf_token"], "user": _public(row)}

    def revoke_session(self, token: str) -> None:
        digest = _token_hash(token)
        if digest is None:
            return
        with self._connect() as connection:
            connection.execute("DELETE FROM sessions WHERE token_hash = ?", (digest,))
