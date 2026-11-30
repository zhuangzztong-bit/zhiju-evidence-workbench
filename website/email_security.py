"""Single-use email verification and password recovery for local accounts.

Returned delivery objects contain a secret code and are SERVER-ONLY: HTTP
adapters must return only challenge_id and expiry, never code or recipient for
an unknown account. No mail is sent here. Call mark_delivery after sending.
"""

from __future__ import annotations

import hashlib
import hmac
import os
import re
import secrets
import time
import unicodedata
from pathlib import Path

from website.accounts import Accounts, _password_hash, _public, _valid_password, _verify


_LOCAL = re.compile(r"[A-Za-z0-9!#$%&'*+/=?^_`{|}~.-]+\Z", re.ASCII)
_LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\Z", re.ASCII)
_CHALLENGE = re.compile(r"[A-Za-z0-9_-]{43}\Z", re.ASCII)
_INVALID = "验证码无效、已过期或已使用，请重新获取。"


class RateLimitError(ValueError):
    def __init__(self, message: str, retry_after: int = 60):
        super().__init__(message)
        self.retry_after = retry_after


def normalize_email(value: object) -> str:
    """Accept common mailbox syntax and IDNA domains without provider lists."""
    if not isinstance(value, str) or not value or len(value) > 254:
        raise ValueError("请输入有效邮箱地址。")
    if any(unicodedata.category(ch).startswith("C") or ch.isspace() for ch in value):
        raise ValueError("邮箱地址不能含空格或控制字符。")
    if value.count("@") != 1:
        raise ValueError("请输入有效邮箱地址。")
    local, domain = value.rsplit("@", 1)
    if not _LOCAL.fullmatch(local) or len(local) > 64 or local.startswith(".") or local.endswith(".") or ".." in local:
        raise ValueError("请输入有效邮箱地址。")
    try:
        domain = domain.encode("idna").decode("ascii").lower()
    except UnicodeError as error:
        raise ValueError("请输入有效邮箱域名。") from error
    labels = domain.split(".")
    if len(labels) < 2 or len(domain) > 253 or any(not _LABEL.fullmatch(label) for label in labels):
        raise ValueError("请输入有效邮箱域名。")
    result = local.lower() + "@" + domain
    if len(result) > 254:
        raise ValueError("邮箱地址过长。")
    return result


def _load_key(path: Path) -> bytes:
    """Keep the HMAC key out of SQLite, so a DB leak cannot brute-force codes."""
    try:
        descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        # Another worker may have just created the file and not written it yet.
        for _ in range(50):
            key = path.read_bytes()
            if len(key) == 32:
                return key
            time.sleep(0.02)
        raise RuntimeError("邮箱验证密钥文件损坏，请恢复备份后重试。")
    else:
        key = secrets.token_bytes(32)
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(key)
            stream.flush()
            os.fsync(stream.fileno())
        return key


class EmailSecurity:
    expires_in = 600
    cooldown_seconds = 60
    max_attempts = 5
    email_hourly_limit = 5
    user_hourly_limit = 10

    def __init__(self, accounts: Accounts):
        self.accounts = accounts
        self.key_path = accounts.db_path.with_name(accounts.db_path.name + ".email-key")
        self._key = _load_key(self.key_path)
        with accounts._connect() as connection:
            connection.executescript("""
                CREATE TABLE IF NOT EXISTS email_challenges (
                    id TEXT PRIMARY KEY,
                    user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                    email TEXT NOT NULL,
                    purpose TEXT NOT NULL CHECK (purpose IN ('bind', 'change', 'reset')),
                    code_digest TEXT NOT NULL,
                    credential_version INTEGER NOT NULL,
                    created_at REAL NOT NULL,
                    expires_at REAL NOT NULL,
                    attempts INTEGER NOT NULL DEFAULT 0,
                    state TEXT NOT NULL CHECK (state IN ('pending', 'sent', 'invalid', 'used'))
                );
                CREATE INDEX IF NOT EXISTS email_challenges_recipient ON email_challenges(email, created_at);
                CREATE INDEX IF NOT EXISTS email_challenges_user ON email_challenges(user_id, created_at);
            """)

    def _digest(self, identifier: str, user_id: str, email: str, purpose: str, code: str) -> str:
        content = "\0".join((identifier, user_id, email, purpose, code)).encode("utf-8")
        return hmac.new(self._key, content, hashlib.sha256).hexdigest()

    @staticmethod
    def _authenticated(connection, user_id: str, password: str):
        row = connection.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
        if not _valid_password(password) or not _verify(password, row["password_hash"] if row else None):
            raise ValueError("当前密码不正确，请重试。")
        return row

    def _issue(self, connection, row, email: str, purpose: str) -> dict:
        now = time.time()
        recent = connection.execute(
            "SELECT MAX(created_at) FROM email_challenges WHERE email = ? OR user_id = ?",
            (email, row["id"]),
        ).fetchone()[0]
        if recent is not None and recent + self.cooldown_seconds > now:
            raise RateLimitError("验证码发送过于频繁，请稍后再试。", max(1, int(recent + self.cooldown_seconds - now + 0.999)))
        email_count = connection.execute("SELECT COUNT(*) FROM email_challenges WHERE email = ? AND created_at > ?", (email, now - 3600)).fetchone()[0]
        user_count = connection.execute("SELECT COUNT(*) FROM email_challenges WHERE user_id = ? AND created_at > ?", (row["id"], now - 3600)).fetchone()[0]
        if email_count >= self.email_hourly_limit or user_count >= self.user_hourly_limit:
            raise RateLimitError("验证码发送次数已达上限，请一小时后再试。", 3600)
        identifier = secrets.token_urlsafe(32)
        code = f"{secrets.randbelow(1000000):06d}"
        connection.execute(
            "UPDATE email_challenges SET state = 'invalid' WHERE user_id = ? AND purpose = ? AND state IN ('pending', 'sent')",
            (row["id"], purpose),
        )
        connection.execute(
            "INSERT INTO email_challenges (id, user_id, email, purpose, code_digest, credential_version, created_at, expires_at, state) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'pending')",
            (identifier, row["id"], email, purpose, self._digest(identifier, row["id"], email, purpose, code), row["credential_version"], now, now + self.expires_in),
        )
        return {"challenge_id": identifier, "recipient": email, "code": code, "expires_in": self.expires_in}

    def request_email_binding(self, user_id: str, current_password: str, email: str) -> dict:
        email = normalize_email(email)
        with self.accounts._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = self._authenticated(connection, user_id, current_password)
            if row["email"]:
                raise ValueError("此账户已绑定邮箱，当前版本不支持换绑。")
            # Do not disclose whether this address belongs to another account.
            # Ownership and uniqueness are checked together only on redemption.
            return self._issue(connection, row, email, "bind")

    def request_password_change(self, user_id: str, current_password: str) -> dict:
        with self.accounts._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = self._authenticated(connection, user_id, current_password)
            if not row["email"]:
                raise ValueError("请先绑定并验证邮箱。")
            return self._issue(connection, row, row["email"], "change")

    def request_password_reset(self, email: str) -> dict | None:
        email = normalize_email(email)
        with self.accounts._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute("SELECT * FROM users WHERE email = ? COLLATE NOCASE", (email,)).fetchone()
            if row is None:
                return None
            return self._issue(connection, row, email, "reset")

    def mark_delivery(self, challenge_id: str, success: bool) -> bool:
        """Only pending, unexpired requests can be activated after SMTP accepts."""
        with self.accounts._connect() as connection:
            cursor = connection.execute(
                "UPDATE email_challenges SET state = ? WHERE id = ? AND state = 'pending' AND expires_at > ?",
                ("sent" if success else "invalid", challenge_id, time.time()),
            )
            return cursor.rowcount == 1

    def _check(self, connection, row, email: str, purpose: str, identifier: str, code: str) -> bool:
        if not isinstance(identifier, str) or not _CHALLENGE.fullmatch(identifier):
            return False
        challenge = connection.execute("SELECT * FROM email_challenges WHERE id = ?", (identifier,)).fetchone()
        if (challenge is None or challenge["state"] != "sent" or
                challenge["user_id"] != row["id"] or challenge["email"] != email or
                challenge["purpose"] != purpose or challenge["credential_version"] != row["credential_version"]):
            return False
        if challenge["expires_at"] <= time.time() or challenge["attempts"] >= self.max_attempts:
            connection.execute("UPDATE email_challenges SET state = 'invalid' WHERE id = ?", (identifier,))
            return False
        matches = isinstance(code, str) and bool(re.fullmatch(r"[0-9]{6}", code)) and hmac.compare_digest(
            challenge["code_digest"], self._digest(identifier, row["id"], email, purpose, code),
        )
        if not matches:
            connection.execute(
                "UPDATE email_challenges SET attempts = attempts + 1, state = CASE WHEN attempts + 1 >= ? THEN 'invalid' ELSE state END WHERE id = ?",
                (self.max_attempts, identifier),
            )
            return False
        return True

    def confirm_email_binding(self, user_id: str, current_password: str, email: str, challenge_id: str, code: str) -> dict:
        email = normalize_email(email)
        result = None
        with self.accounts._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = self._authenticated(connection, user_id, current_password)
            if row["email"]:
                raise ValueError("此账户已绑定邮箱，当前版本不支持换绑。")
            if self._check(connection, row, email, "bind", challenge_id, code):
                if connection.execute("SELECT 1 FROM users WHERE email = ? COLLATE NOCASE", (email,)).fetchone():
                    connection.execute("UPDATE email_challenges SET state = 'invalid' WHERE id = ?", (challenge_id,))
                else:
                    connection.execute("UPDATE users SET email = ? WHERE id = ?", (email, user_id))
                    connection.execute("UPDATE email_challenges SET state = 'used' WHERE id = ?", (challenge_id,))
                    result = _public(connection.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone())
        # A failed comparison must commit its attempt counter before raising.
        if result is None:
            raise ValueError(_INVALID)
        return result

    def _set_password(self, connection, user_id: str, verifier: str) -> dict:
        connection.execute("UPDATE users SET password_hash = ?, credential_version = credential_version + 1 WHERE id = ?", (verifier, user_id))
        connection.execute("DELETE FROM sessions WHERE user_id = ?", (user_id,))
        connection.execute("UPDATE email_challenges SET state = 'invalid' WHERE user_id = ? AND state IN ('pending', 'sent')", (user_id,))
        return _public(connection.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone())

    def confirm_password_change(self, user_id: str, current_password: str, challenge_id: str, code: str, new_password: str) -> dict:
        if not _valid_password(new_password):
            raise ValueError("密码须为 10–128 个字符。")
        verifier = _password_hash(new_password)
        result = None
        with self.accounts._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = self._authenticated(connection, user_id, current_password)
            if row["email"] and self._check(connection, row, row["email"], "change", challenge_id, code):
                connection.execute("UPDATE email_challenges SET state = 'used' WHERE id = ?", (challenge_id,))
                result = self._set_password(connection, user_id, verifier)
        if result is None:
            raise ValueError(_INVALID)
        return result

    def reset_password(self, email: str, challenge_id: str, code: str, new_password: str) -> dict:
        email = normalize_email(email)
        if not _valid_password(new_password):
            raise ValueError("密码须为 10–128 个字符。")
        verifier = _password_hash(new_password)
        result = None
        with self.accounts._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute("SELECT * FROM users WHERE email = ? COLLATE NOCASE", (email,)).fetchone()
            if row and self._check(connection, row, email, "reset", challenge_id, code):
                connection.execute("UPDATE email_challenges SET state = 'used' WHERE id = ?", (challenge_id,))
                result = self._set_password(connection, row["id"], verifier)
        if result is None:
            raise ValueError(_INVALID)
        return result
