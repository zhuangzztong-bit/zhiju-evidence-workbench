"""Configured SMTP delivery only; never write verification codes to logs/files."""
from __future__ import annotations

from dataclasses import dataclass, field
from email.message import EmailMessage
import os
import re
import smtplib
import ssl

from .email_security import normalize_email


class MailDeliveryError(RuntimeError):
    pass


@dataclass(frozen=True)
class MailSettings:
    host: str
    port: int
    security: str
    username: str
    password: str = field(repr=False)
    sender: str = ""

    @classmethod
    def from_env(cls, env=None):
        env = os.environ if env is None else env
        host = env.get("SITE_SMTP_HOST", "").strip()
        # A blank host intentionally disables sending until a provider is set up.
        if not host:
            return None
        mode = env.get("SITE_SMTP_SECURITY", "ssl").strip().lower()
        if mode not in {"ssl", "starttls"}:
            raise ValueError("SITE_SMTP_SECURITY 必须为 ssl 或 starttls；不支持明文发信。")
        port = int(env.get("SITE_SMTP_PORT", "465" if mode == "ssl" else "587"))
        username = env.get("SITE_SMTP_USERNAME", "")
        password = env.get("SITE_SMTP_PASSWORD", "")
        if not username or not password or not 1 <= port <= 65535:
            raise ValueError("请补齐 SMTP 用户名、授权码和有效端口。")
        if any(ord(ch) < 33 or ord(ch) == 127 for ch in host):
            raise ValueError("SMTP 主机名无效。")
        sender = normalize_email(env.get("SITE_SMTP_FROM", "").strip())
        return cls(host, port, mode, username, password, sender)


class SMTPMailer:
    def __init__(self, settings: MailSettings | None):
        self.settings = settings

    @property
    def enabled(self):
        return self.settings is not None

    def send_code(self, recipient: str, code: str, purpose: str):
        if not self.enabled:
            raise MailDeliveryError("邮箱验证暂未开通，请稍后再试。")
        recipient = normalize_email(recipient)
        labels = {"bind": "绑定邮箱", "change": "修改密码", "reset": "找回密码"}
        if purpose not in labels or not isinstance(code, str) or not re.fullmatch(r"[0-9]{6}", code):
            raise ValueError("验证码邮件参数无效。")
        settings = self.settings
        message = EmailMessage()
        message["From"] = settings.sender
        message["To"] = recipient
        message["Subject"] = "知据 · " + labels[purpose] + "验证码"
        message.set_content(
            f"你正在知据网站{labels[purpose]}。\n\n验证码：{code}\n\n"
            "验证码在 10 分钟内有效，只能使用一次。请勿将验证码告诉其他人。\n"
            "如果不是你本人操作，请忽略这封邮件。\n"
        )
        context = ssl.create_default_context()
        try:
            if settings.security == "ssl":
                client = smtplib.SMTP_SSL(settings.host, settings.port, timeout=10, context=context)
            else:
                client = smtplib.SMTP(settings.host, settings.port, timeout=10)
            with client as smtp:
                if settings.security == "starttls":
                    smtp.ehlo()
                    smtp.starttls(context=context)
                    smtp.ehlo()
                smtp.login(settings.username, settings.password)
                refused = smtp.send_message(message, from_addr=settings.sender, to_addrs=[recipient])
                if refused:
                    raise MailDeliveryError("验证码暂时未能发送，请稍后重试。")
        except (OSError, smtplib.SMTPException):
            # Provider errors may contain recipients or credentials. Never relay them.
            raise MailDeliveryError("验证码暂时未能发送，请稍后重试。") from None

