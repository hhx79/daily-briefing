from __future__ import annotations

import base64
import email.policy
import os
import smtplib
import ssl
from abc import ABC, abstractmethod
from email.message import EmailMessage
from email.utils import formataddr, formatdate, make_msgid
from pathlib import Path
from typing import Any, Callable

from ..core.runtime import Failure, ROOT, dpapi_protect, dpapi_unprotect, now, write_json
from ..core.store import Store


def qq_credential_path(smtp_cfg: dict[str, Any]) -> Path:
    local_app_data = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
    dpapi_dir = str(smtp_cfg.get("dpapi_dir", "DailyBriefingData"))
    dpapi_file = str(smtp_cfg.get("dpapi_file", "smtp_auth_code.dpapi"))
    return Path(local_app_data) / dpapi_dir / dpapi_file


def save_smtp_code_dpapi(smtp_cfg: dict[str, Any], auth_code: str, root: Path = ROOT) -> Path:
    code = auth_code.strip()
    if not code:
        raise Failure("smtp_code_empty")
    path = qq_credential_path(smtp_cfg)
    path.parent.mkdir(parents=True, exist_ok=True)
    entropy = str(smtp_cfg.get("dpapi_entropy", "DailyBriefing.SMTP.v1")).encode("utf-8")
    blob = dpapi_protect(code.encode("utf-8"), entropy)
    path.write_text(base64.b64encode(blob).decode("ascii") + "\n", encoding="ascii")
    meta_path = path.with_name("credential-metadata.json")
    write_json(
        meta_path,
        {
            "updated_at": now().isoformat(),
            "provider": smtp_cfg.get("provider", "SMTP"),
            "host": smtp_cfg.get("host", ""),
            "sender_email": smtp_cfg.get("sender_email", ""),
            "format": "dpapi_current_user",
        },
    )
    # Clear previous auth failure block if present so new credential takes effect immediately.
    block_path = Path(root) / "state" / "credential-block.json"
    if block_path.is_file():
        block_path.unlink()
    return path


def load_qq_smtp_code(smtp_cfg: dict[str, Any]) -> str:
    env_code = os.environ.get("BRIEFING_SMTP_CODE", "").strip()
    if env_code:
        return env_code
    path = qq_credential_path(smtp_cfg)
    if smtp_cfg.get("require_rotation_metadata", True):
        meta = path.with_name("credential-metadata.json")
        if not meta.exists():
            raise Failure("credential_rotation_required_hidden_local_input")
    if not path.is_file():
        raise Failure("qq_smtp_credential_not_configured")
    try:
        encrypted = base64.b64decode(path.read_text(encoding="ascii").strip())
        entropy = str(smtp_cfg.get("dpapi_entropy", "DailyBriefing.SMTP.v1")).encode("utf-8")
        code = dpapi_unprotect(encrypted, entropy).decode("utf-8").strip()
    except Failure:
        raise
    except Exception as exc:
        raise Failure(f"qq_smtp_credential_unreadable_{type(exc).__name__}") from None
    if not code:
        raise Failure("qq_smtp_credential_empty")
    return code


def mask_secret(secret: str) -> str:
    s = secret.strip()
    if not s:
        return ""
    if len(s) <= 4:
        return "****"
    return "****" + s[-4:]


class DeliveryChannel(ABC):
    """Pluggable mail delivery backend (Universal SMTP now; Resend / Aliyun DirectMail later)."""

    @abstractmethod
    def send_message(
        self,
        address: str,
        message: EmailMessage,
        on_before_commit: Callable[[], None],
    ) -> tuple[str, int | None]:
        """Deliver one message to one address; call on_before_commit() before irreversible DATA."""


class SMTPChannel(DeliveryChannel):
    """Universal SMTP SSL (465) and STARTTLS (587) delivery channel."""

    def __init__(self, smtp_cfg: dict[str, Any], auth_code: str) -> None:
        self.host = str(smtp_cfg["host"])
        self.port = int(smtp_cfg["port"])
        self.security = str(smtp_cfg.get("security", "ssl")).lower()
        self.sender = str(smtp_cfg["sender_email"])
        self.username = str(smtp_cfg.get("username") or self.sender)
        self.auth_code = auth_code

    def _connect(self) -> smtplib.SMTP:
        ctx = ssl.create_default_context()
        if self.security == "starttls":
            client = smtplib.SMTP(self.host, self.port, timeout=30)
            client.ehlo()
            client.starttls(context=ctx)
            client.ehlo()
            return client
        client = smtplib.SMTP_SSL(self.host, self.port, context=ctx, timeout=30)
        client.ehlo()
        return client

    def send_message(
        self,
        address: str,
        message: EmailMessage,
        on_before_commit: Callable[[], None],
    ) -> tuple[str, int | None]:
        client = self._connect()
        try:
            client.login(self.username, self.auth_code)
            code, _ = client.mail(self.sender)
            if code != 250:
                return ("rejected_retry" if 400 <= code < 500 else "rejected_permanent"), code
            code, _ = client.rcpt(address)
            if code not in (250, 251):
                return ("rejected_retry" if 400 <= code < 500 else "rejected_permanent"), code
            on_before_commit()
            try:
                code, _ = client.data(message.as_bytes(policy=email.policy.SMTP))
            except smtplib.SMTPDataError as exc:
                code = int(exc.smtp_code)
            if code == 250:
                return "accepted", code
            return ("rejected_retry" if 400 <= code < 500 else "rejected_permanent"), code
        finally:
            try:
                client.quit()
            except Exception:
                try:
                    client.close()
                except Exception:
                    pass


# Backwards-compatible alias
QQSMTPChannel = SMTPChannel


def send_smtp_probe(
    smtp_cfg: dict[str, Any],
    auth_code: str,
    target_email: str,
    *,
    channel_factory: Callable[[], DeliveryChannel] | None = None,
) -> dict[str, Any]:
    """Send an isolated one-off probe email without touching production/acceptance ledgers."""
    target = target_email.strip()
    if not target or "@" not in target:
        raise Failure("invalid_probe_recipient")
    sender = str(smtp_cfg.get("sender_email") or "")
    from_name = str(smtp_cfg.get("from_name") or "今日邸报")
    domain = sender.rsplit("@", 1)[-1] if "@" in sender else "localhost"

    msg = EmailMessage()
    msg["Subject"] = f"{from_name} · SMTP 连通性探针测试"
    msg["From"] = formataddr((from_name, sender))
    msg["To"] = target
    msg["Date"] = formatdate(localtime=True)
    msg["Message-ID"] = make_msgid(domain=domain)
    msg.set_content(
        f"这是一封来自 Daily Briefing 控制台的发信连通性探针邮件。\n"
        f"发送服务器：{smtp_cfg.get('host')}:{smtp_cfg.get('port')} ({smtp_cfg.get('security', 'ssl')})\n"
        f"发件地址：{sender}\n"
        f"测试时间：{now().isoformat()}\n"
        "此测试不会影响任何正式或验收投递账本。\n",
        subtype="plain",
        charset="utf-8",
        cte="base64",
    )
    ch = channel_factory() if channel_factory else SMTPChannel(smtp_cfg, auth_code)
    status, code = ch.send_message(target, msg, lambda: None)
    return {"status": status, "smtp_code": code, "target": target, "at": now().isoformat()}


class RecipientProvider(ABC):
    """Pluggable recipient source (static config for personal; SQLite subscribers for commercial)."""

    @abstractmethod
    def recipients_for_edition(self, edition: str = "personal") -> list[str]:
        """Return deduplicated list of active recipient email addresses."""


class StaticConfigRecipients(RecipientProvider):
    def __init__(self, delivery_cfg: dict[str, Any]) -> None:
        self._emails = list(dict.fromkeys(delivery_cfg.get("smtp", {}).get("recipient_emails", [])))

    def recipients_for_edition(self, edition: str = "personal") -> list[str]:
        return list(self._emails)


class SQLiteSubscriberRecipients(RecipientProvider):
    """Commercial & mixed subscriber provider backed by Store.subscribers table."""

    def __init__(self, store: Store) -> None:
        self.store = store

    def recipients_for_edition(self, edition: str = "commercial") -> list[str]:
        if edition == "all":
            rows = self.store.db.execute(
                "SELECT email FROM subscribers WHERE status = 'active' ORDER BY created_at ASC"
            ).fetchall()
        else:
            rows = self.store.db.execute(
                "SELECT email FROM subscribers WHERE status = 'active' AND edition = ? ORDER BY created_at ASC",
                (edition,),
            ).fetchall()
        return [str(r["email"]) for r in rows]


def resolve_recipients(
    delivery_cfg: dict[str, Any],
    store: Store | None = None,
    edition_mode: str = "personal",
) -> list[str]:
    mode = str((delivery_cfg.get("delivery") or {}).get("recipient_mode", "static")).lower()
    static_list = StaticConfigRecipients(delivery_cfg).recipients_for_edition(edition_mode)
    if mode == "static" or store is None:
        return static_list
    sub_list = SQLiteSubscriberRecipients(store).recipients_for_edition(
        "all" if mode == "both" else edition_mode
    )
    if mode == "subscribers":
        return sub_list or static_list
    return list(dict.fromkeys(static_list + sub_list))
