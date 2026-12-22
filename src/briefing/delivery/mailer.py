from __future__ import annotations

import email
import email.policy
import re
import shutil
import smtplib
from datetime import date, datetime, timedelta
from email.message import EmailMessage
from email.utils import formataddr, formatdate, getaddresses
from pathlib import Path
from typing import Any, Callable

from ..core.runtime import (
    Failure,
    ROOT,
    atomic,
    check_date,
    digest,
    load_delivery_config,
    load_edition_config,
    now,
    read_json,
    requirements_for_day,
    write_json,
)
from ..core.store import Store
from ..rendering.email_html import build_html, markdown_to_plain
from ..rendering.magazine_html import build_magazine_html
from .channels import (
    DeliveryChannel,
    QQSMTPChannel,
    StaticConfigRecipients,
    load_qq_smtp_code,
    qq_credential_path,
)


def make_email_message(
    *,
    markdown_text: str,
    day: str,
    address: str,
    message_id: str,
    delivery_cfg: dict[str, Any],
    edition_cfg: dict[str, Any],
    acceptance: bool = False,
    notice: bool = False,
    html_override: str | None = None,
    inline_images: list[dict[str, Any]] | None = None,
) -> EmailMessage:
    pub_name = str(edition_cfg.get("publication_name", "今日邸报"))
    d_cfg = delivery_cfg.get("delivery") or {}
    smtp_cfg = delivery_cfg.get("smtp") or {}
    sender = str(smtp_cfg["sender_email"])
    from_name = str(smtp_cfg.get("from_name", pub_name))

    if notice:
        tmpl = str(d_cfg.get("notice_subject_template", f"{pub_name}运行异常｜{{date}}"))
    elif acceptance:
        tmpl = str(d_cfg.get("acceptance_subject_template", f"{pub_name}实机验收｜{{date}}"))
    else:
        tmpl = str(d_cfg.get("subject_template", f"{pub_name}｜{{date}}"))

    footer_note = ""
    comm_cfg = edition_cfg.get("commercial_overlay") or {}
    if comm_cfg.get("enabled"):
        footer_note = str(comm_cfg.get("footer_note", ""))

    msg = EmailMessage()
    msg["Subject"] = tmpl.format(date=day)
    msg["From"] = formataddr((from_name, sender))
    msg["To"] = address
    msg["Date"] = formatdate(localtime=True)
    msg["Message-ID"] = message_id
    msg["X-Mailer"] = "DailyBriefing v2"
    msg.set_content(markdown_to_plain(markdown_text), subtype="plain", charset="utf-8", cte="base64")
    html_body = (
        html_override
        if html_override is not None
        else build_html(markdown_text, pub_name, day, footer_note=footer_note)
    )
    msg.add_alternative(html_body, subtype="html", charset="utf-8", cte="base64")

    if inline_images:
        html_part = msg.get_body(preferencelist=("html",))
        if html_part is not None:
            for img in inline_images:
                img_bytes = img.get("bytes")
                mime = str(img.get("mime") or "image/jpeg")
                cid = str(img.get("cid") or "")
                if not img_bytes or not cid or "/" not in mime:
                    continue
                maintype, subtype = mime.split("/", 1)
                html_part.add_related(
                    img_bytes,
                    maintype=maintype,
                    subtype=subtype,
                    cid=f"<{cid}>",
                    filename=str(img.get("filename") or f"image.{subtype}"),
                )
    return msg


def load_inline_media(
    day: str,
    root: Path,
) -> tuple[dict[str, dict[str, Any]], list[dict[str, Any]]]:
    base = Path(root) / f"cache/{day}"
    media_path = base / "media.json"
    if not media_path.is_file():
        return {}, []
    try:
        media_map = read_json(media_path)
    except Exception:
        return {}, []
    valid_media: dict[str, dict[str, Any]] = {}
    inline_images: list[dict[str, Any]] = []
    for sid, info in media_map.items():
        cache_path = Path(root) / str(info.get("cache_path") or "")
        if not cache_path.is_file():
            continue
        raw = cache_path.read_bytes()
        if not raw:
            continue
        valid_media[sid] = info
        inline_images.append(
            {
                "cid": info["cid"],
                "mime": info.get("mime", "image/jpeg"),
                "bytes": raw,
                "filename": cache_path.name,
            }
        )
    return valid_media, inline_images


def load_brand_emblem_inline(root: Path = ROOT) -> dict[str, Any] | None:
    """
    Load the institutional brand emblem PNG as an inline CID image if present on disk.
    Checks `<root>/src/briefing/console/static/brand/emblem.png` first, then falls back
    to the package static directory. Gracefully returns None if absent.
    """
    candidates = (
        Path(root) / "src" / "briefing" / "console" / "static" / "brand" / "emblem.png",
        Path(__file__).resolve().parents[1] / "console" / "static" / "brand" / "emblem.png",
    )
    seen: set[Path] = set()
    for candidate in candidates:
        try:
            resolved = candidate.resolve()
        except OSError:
            continue
        if resolved in seen:
            continue
        seen.add(resolved)
        if resolved.is_file():
            try:
                raw = resolved.read_bytes()
            except OSError:
                continue
            if raw:
                return {
                    "cid": "brand_emblem",
                    "mime": "image/png",
                    "bytes": raw,
                    "filename": "emblem.png",
                }
    return None


def _build_illustrated_email_assets(
    day: str,
    root: Path,
    edition_cfg: dict[str, Any],
) -> tuple[str | None, list[dict[str, Any]]]:
    base = Path(root) / f"cache/{day}"
    doc_p, src_p, cov_p = base / "document.json", base / "sources.json", base / "coverage.json"
    if not (doc_p.is_file() and src_p.is_file() and cov_p.is_file()):
        return None, []
    try:
        doc = read_json(doc_p)
        sources = read_json(src_p)
        coverage = read_json(cov_p)
    except Exception:
        return None, []

    valid_media, inline_images = load_inline_media(day, root)
    emblem_inline = load_brand_emblem_inline(root)

    policy = requirements_for_day(day, root)
    comm_cfg = edition_cfg.get("commercial_overlay") or {}
    footer = str(comm_cfg.get("footer_note", "")) if comm_cfg.get("enabled") else ""
    html_body = build_magazine_html(
        doc,
        sources,
        coverage,
        policy,
        media_map=valid_media,
        mode="email",
        footer_note=footer,
        include_brand_emblem=emblem_inline is not None,
    )
    if emblem_inline is not None and "cid:brand_emblem" in html_body:
        inline_images.append(emblem_inline)
    return html_body, inline_images


def send_issue(
    store: Store,
    day: str,
    markdown_text: str,
    *,
    root: Path = ROOT,
    channel_factory: Callable[[], DeliveryChannel] | None = None,
    recipients: list[str] | None = None,
    at: datetime | None = None,
    acceptance: bool = False,
    notice_code: str | None = None,
    recipient_renderer: Callable[[str], dict[str, Any]] | None = None,
) -> str:
    delivery_cfg = load_delivery_config(root)
    edition_cfg = load_edition_config(root)
    sched = delivery_cfg.get("schedule") or {}
    check_date(
        day,
        at=at,
        delivery=not (acceptance or notice_code),
        delivery_time=str(sched.get("delivery_time", "07:30")),
        retry_until=str(sched.get("retry_until", "10:00")),
    )

    smtp_cfg = delivery_cfg.get("smtp") or {}
    target_recipients = recipients or StaticConfigRecipients(delivery_cfg).recipients_for_edition()
    if not target_recipients:
        raise Failure("no_recipients_configured")

    sender_domain = str(smtp_cfg.get("sender_email", "briefing@localhost")).rsplit("@", 1)[-1]
    key = day + (f":notice:{notice_code}" if notice_code else (":acceptance" if acceptance else ""))

    store.recover(key)
    per_recipient_payloads: dict[str, dict[str, Any]] = {}
    if recipient_renderer is not None and not notice_code:
        for address in target_recipients:
            rendered = recipient_renderer(address)
            per_recipient_payloads[address] = rendered
            r_hash = str(rendered.get("body_hash") or digest(str(rendered.get("markdown") or markdown_text)))
            store.prepare_recipient(key, address, r_hash, domain=sender_domain)
    else:
        store.prepare(key, digest(markdown_text), target_recipients, domain=sender_domain)

    receipts = store.receipts(key)
    if any(r["status"] == "uncertain" for r in receipts.values()):
        store.phase(key, "delivery_uncertain", "manual_reconciliation_required")
        return "uncertain"

    cred_fp: str | None = None
    if channel_factory is None:
        meta = qq_credential_path(smtp_cfg).with_name("credential-metadata.json")
        cred_fp = digest(meta.read_bytes()) if meta.is_file() else "missing"
        blocked = Path(root) / "state" / "credential-block.json"
        if blocked.is_file() and read_json(blocked).get("metadata_fingerprint") == cred_fp:
            store.phase(key, "credential_failed", "waiting_for_local_credential_rotation")
            return "credential_failed"
        try:
            auth_code = load_qq_smtp_code(smtp_cfg)
        except Failure as exc:
            store.phase(key, "credential_failed", str(exc))
            return "credential_failed"
        factory: Callable[[], DeliveryChannel] = lambda: QQSMTPChannel(smtp_cfg, auth_code)
    else:
        factory = channel_factory

    html_override: str | None = None
    inline_images: list[dict[str, Any]] = []
    if not notice_code and not per_recipient_payloads:
        html_override, inline_images = _build_illustrated_email_assets(day, Path(root), edition_cfg)

    for address in target_recipients:
        rec = store.receipts(key)[address]
        if rec["status"] in ("accepted", "rejected_permanent"):
            continue
        check_date(
            day,
            at=at,
            delivery=not (acceptance or notice_code),
            delivery_time=str(sched.get("delivery_time", "07:30")),
            retry_until=str(sched.get("retry_until", "10:00")),
        )
        p_data = per_recipient_payloads.get(address)
        addr_md = str(p_data["markdown"]) if p_data and p_data.get("markdown") else markdown_text
        addr_html = p_data.get("html_email") if p_data else html_override
        addr_imgs = p_data.get("inline_images") if p_data else inline_images
        msg = make_email_message(
            markdown_text=addr_md,
            day=day,
            address=address,
            message_id=rec["message_id"],
            delivery_cfg=delivery_cfg,
            edition_cfg=edition_cfg,
            acceptance=acceptance,
            notice=bool(notice_code),
            html_override=addr_html,
            inline_images=addr_imgs,
        )
        try:
            channel = factory()

            def _mark_in_flight(addr: str = address) -> None:
                store.receipt(key, addr, "in_flight")
                check_date(
                    day,
                    at=at,
                    delivery=not (acceptance or notice_code),
                    delivery_time=str(sched.get("delivery_time", "07:30")),
                    retry_until=str(sched.get("retry_until", "10:00")),
                )

            status, code = channel.send_message(address, msg, _mark_in_flight)
            store.receipt(key, address, status, code)
        except BaseException as exc:
            if store.receipts(key)[address]["status"] == "in_flight":
                store.receipt(key, address, "uncertain")
            else:
                if isinstance(exc, smtplib.SMTPAuthenticationError):
                    write_json(
                        Path(root) / "state" / "credential-block.json",
                        {
                            "metadata_fingerprint": cred_fp,
                            "reason": "smtp_authentication_rejected",
                        },
                    )
                    store.phase(key, "credential_failed", "smtp_authentication_rejected")
                    return "credential_failed"
                store.event(key, "delivery_error", error=type(exc).__name__)
            if not isinstance(exc, Exception):
                raise

    if store.all_accepted(key, target_recipients):
        store.phase(key, "smtp_accepted", body_hash=digest(markdown_text))
        return "accepted"
    if any(r["status"] == "uncertain" for r in store.receipts(key).values()):
        store.phase(key, "delivery_uncertain", "manual_reconciliation_required")
        return "uncertain"
    store.phase(key, "delivery_partial", "recipient_not_accepted")
    return "partial"


def reconcile_receipt(
    store: Store,
    key: str,
    address: str,
    result: str,
    evidence_path: str,
) -> None:
    if result not in ("accepted", "not_accepted"):
        raise Failure("invalid_reconciliation")
    p = Path(evidence_path).resolve()
    if not p.is_file() or p.stat().st_size == 0:
        raise Failure("reconciliation_evidence_required")
    rec = store.receipts(key).get(address)
    if not rec or rec["status"] != "uncertain":
        raise Failure("receipt_is_not_uncertain")
    store.event(
        key,
        "reconciliation",
        recipient_hash=digest(address)[:12],
        result=result,
        evidence_sha256=digest(p.read_bytes()),
    )
    store.receipt(key, address, "accepted" if result == "accepted" else "pending")


def confirm_inbox_eml(
    store: Store,
    key: str,
    address: str,
    evidence_path: str,
) -> None:
    p = Path(evidence_path).resolve()
    if not p.is_file() or p.suffix.lower() != ".eml":
        raise Failure("received_eml_required")
    row = store.receipts(key).get(address)
    if not row or row["status"] != "accepted":
        raise Failure("smtp_acceptance_required")
    raw = p.read_bytes()
    msg = email.message_from_bytes(raw, policy=email.policy.default)
    if str(msg.get("Message-ID", "")).strip() != row["message_id"]:
        raise Failure("inbox_message_id_mismatch")
    to_addrs = {a.lower() for _, a in getaddresses(msg.get_all("To", []))}
    if address.lower() not in to_addrs:
        raise Failure("inbox_recipient_mismatch")
    if not msg.get("Received"):
        raise Failure("received_transport_header_required")
    if (
        not msg.is_multipart()
        or not any(part.get_content_type() == "text/html" for part in msg.walk())
        or not any(part.get_content_type() == "text/plain" for part in msg.walk())
    ):
        raise Failure("inbox_multipart_alternatives_missing")
    with store.db:
        store.db.execute(
            "INSERT OR REPLACE INTO inbox_checks(day, address, result, evidence_path, at) VALUES (?, ?, ?, ?, ?)",
            (key, address, "received", str(p), now().isoformat()),
        )
    store.event(
        key,
        "inbox_verified",
        recipient_hash=digest(address)[:12],
        evidence_sha256=digest(raw),
        message_id=row["message_id"],
    )


def export_acceptance(store: Store, day: str, root: Path = ROOT) -> dict[str, Any]:
    delivery_cfg = load_delivery_config(root)
    recipients = StaticConfigRecipients(delivery_cfg).recipients_for_edition()
    ready = Path(root) / f"state/ready/{day}.json"
    full = False
    if ready.is_file():
        record = read_json(ready)
        body = Path(root) / f"briefings/{day}.md"
        full = bool(
            body.is_file()
            and record.get("date") == day
            and digest(body.read_bytes()) == record.get("body_sha256")
        )
    key = day + ":acceptance"
    rows = store.db.execute(
        "SELECT address, result FROM inbox_checks WHERE day = ?", (key,)
    ).fetchall()
    inboxes = {row["address"] for row in rows if row["result"] == "received"}
    proof = {
        "date": day,
        "full_issue_generated": full,
        "smtp_all_accepted": store.all_accepted(key, recipients),
        "all_inboxes_verified": store.all_accepted(key, recipients) and set(recipients) <= inboxes,
        "at": now().isoformat(),
    }
    write_json(Path(root) / "state" / "acceptance.json", proof)
    return proof


def cleanup_old_issues(
    store: Store,
    day: str,
    recipients: list[str],
    root: Path = ROOT,
) -> list[str]:
    check_date(day)
    if not store.all_accepted(day, recipients):
        raise Failure("cleanup_requires_all_accepted")
    removed: list[str] = []
    root_res = Path(root).resolve()
    for folder, suffix in (("briefings", ".md"), ("previews", ".html")):
        parent = (root_res / folder).resolve()
        if not parent.exists() or parent.parent != root_res:
            continue
        for p in parent.iterdir():
            if re.fullmatch(r"\d{4}-\d{2}-\d{2}" + re.escape(suffix), p.name) and p.stem < day:
                if not p.is_symlink() and p.resolve().parent == parent:
                    p.unlink()
                    removed.append(f"{folder}/{p.name}")
    assets_dir = root_res / "previews" / "assets"
    if assets_dir.exists() and not assets_dir.is_symlink() and assets_dir.resolve().parent == (root_res / "previews").resolve():
        for d in assets_dir.iterdir():
            if d.is_dir() and re.fullmatch(r"\d{4}-\d{2}-\d{2}", d.name) and d.name < day and not d.is_symlink():
                shutil.rmtree(d)
                removed.append(f"previews/assets/{d.name}")
    cache = root_res / "cache"
    if cache.exists() and not cache.is_symlink() and cache.resolve().parent == root_res:
        for issue_dir in cache.iterdir():
            if (
                not issue_dir.is_dir()
                or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", issue_dir.name)
                or issue_dir.name >= day
                or issue_dir.is_symlink()
            ):
                continue
            for name in ("document.json", "editor-shards"):
                target = issue_dir / name
                if target.exists() and not target.is_symlink():
                    if target.is_dir():
                        shutil.rmtree(target)
                    else:
                        target.unlink()
                    removed.append(f"cache/{issue_dir.name}/{name}")
    store.event(day, "cleanup", removed=removed)
    store.phase(day, "cleanup_complete")
    return removed


def apply_retention(
    store: Store,
    day: str,
    recipients: list[str],
    root: Path = ROOT,
) -> list[str]:
    check_date(day)
    if not store.all_accepted(day, recipients):
        raise Failure("retention_requires_all_accepted")
    policy = load_delivery_config(root).get("retention") or {}
    cache_days = int(policy.get("public_evidence_days", 7))
    log_days = int(policy.get("redacted_logs_days", 30))
    dedupe_days = int(policy.get("dedupe_days", 30))

    cache_cutoff = (date.fromisoformat(day) - timedelta(days=cache_days - 1)).isoformat()
    log_cutoff = (date.fromisoformat(day) - timedelta(days=log_days - 1)).isoformat()
    dedupe_cutoff = (date.fromisoformat(day) - timedelta(days=dedupe_days - 1)).isoformat()

    deleted: list[str] = []
    root_res = Path(root).resolve()
    cache = root_res / "cache"
    if cache.exists() and not cache.is_symlink() and cache.resolve().parent == root_res:
        for p in cache.iterdir():
            if p.is_dir() and re.fullmatch(r"\d{4}-\d{2}-\d{2}", p.name) and p.name < cache_cutoff:
                if not p.is_symlink():
                    shutil.rmtree(p)
                    deleted.append(f"cache/{p.name}")

    logs = root_res / "logs"
    ledger = logs / "usage-cost.jsonl"
    if ledger.is_file() and not ledger.is_symlink():
        kept = [
            line
            for line in ledger.read_text(encoding="utf-8").splitlines()
            if line.strip() and line.find(log_cutoff[:4]) != -1 and str(
                (lambda s: s)(line)
            )
        ]
        filtered: list[str] = []
        import json as _json

        for line in kept:
            try:
                entry = _json.loads(line)
            except ValueError:
                continue
            if str(entry.get("day") or entry.get("at", "")[:10]) >= log_cutoff:
                filtered.append(line)
        atomic(ledger, ("\n".join(filtered) + "\n") if filtered else "")

    with store.db:
        store.db.execute(
            """
            DELETE FROM receipts
            WHERE day < ? AND status = 'accepted'
              AND day NOT IN (SELECT day FROM receipts WHERE status != 'accepted')
            """,
            (dedupe_cutoff,),
        )
        store.db.execute("DELETE FROM used_events WHERE day < ?", (dedupe_cutoff,))
        store.db.execute("DELETE FROM used_urls WHERE day < ?", (dedupe_cutoff,))
        store.db.execute("DELETE FROM events WHERE substr(day, 1, 10) < ?", (log_cutoff,))
    store.event(day, "retention", deleted=deleted)
    return deleted
