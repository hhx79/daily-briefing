from __future__ import annotations

import json
import sqlite3
import threading
from pathlib import Path
from typing import Any, Iterable

from .runtime import Failure, ROOT, atomic, digest, stamp


class Store:
    """Durable SQLite ledger for phases, idempotent receipts, dedupe, and LLM cost."""

    def __init__(self, root: Path = ROOT) -> None:
        self.root = Path(root)
        self._lock = threading.RLock()
        (self.root / "state").mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(
            self.root / "state" / "pipeline.sqlite",
            timeout=10,
            check_same_thread=False,
        )
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA synchronous=FULL")
        self.db.executescript(
            """
            CREATE TABLE IF NOT EXISTS issues (
                day TEXT PRIMARY KEY,
                stage TEXT NOT NULL,
                body_hash TEXT,
                error TEXT,
                updated TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS receipts (
                day TEXT NOT NULL,
                address TEXT NOT NULL,
                status TEXT NOT NULL,
                message_id TEXT NOT NULL,
                body_hash TEXT NOT NULL,
                attempts INTEGER DEFAULT 0,
                code INTEGER,
                updated TEXT NOT NULL,
                PRIMARY KEY (day, address)
            );
            CREATE TABLE IF NOT EXISTS events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                day TEXT NOT NULL,
                kind TEXT NOT NULL,
                details TEXT NOT NULL,
                at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS used_events (
                event_key TEXT PRIMARY KEY,
                day TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS used_urls (
                url TEXT PRIMARY KEY,
                day TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS inbox_checks (
                day TEXT NOT NULL,
                address TEXT NOT NULL,
                result TEXT NOT NULL,
                evidence_path TEXT NOT NULL,
                at TEXT NOT NULL,
                PRIMARY KEY (day, address)
            );
            CREATE TABLE IF NOT EXISTS llm_usage (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                day TEXT NOT NULL,
                stage TEXT NOT NULL,
                role TEXT NOT NULL,
                model TEXT NOT NULL,
                prompt_tokens INTEGER NOT NULL,
                cached_tokens INTEGER NOT NULL,
                completion_tokens INTEGER NOT NULL,
                reasoning_tokens INTEGER NOT NULL,
                cost_usd REAL NOT NULL,
                latency_ms INTEGER NOT NULL,
                at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS subscribers (
                email TEXT PRIMARY KEY,
                name TEXT DEFAULT '',
                tier TEXT DEFAULT 'free',
                status TEXT DEFAULT 'active',
                edition TEXT DEFAULT 'commercial',
                preferences_json TEXT DEFAULT '{}',
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS issue_metrics (
                day TEXT PRIMARY KEY,
                news_count INTEGER NOT NULL,
                body_chars INTEGER NOT NULL,
                empty_sections_json TEXT NOT NULL,
                section_counts_json TEXT NOT NULL,
                indices_ok INTEGER NOT NULL,
                indices_failed INTEGER NOT NULL,
                failed_indices_json TEXT NOT NULL,
                deterministic_audit_count INTEGER NOT NULL,
                llm_audit_count INTEGER NOT NULL,
                repair_calls INTEGER NOT NULL,
                total_calls INTEGER NOT NULL,
                cost_usd REAL NOT NULL,
                cost_cny REAL NOT NULL,
                style_score REAL NOT NULL,
                style_report_json TEXT NOT NULL,
                created_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS source_health (
                day TEXT NOT NULL,
                index_id TEXT NOT NULL,
                status TEXT NOT NULL,
                candidate_count INTEGER NOT NULL,
                selected_count INTEGER NOT NULL,
                published_count INTEGER NOT NULL,
                error_code TEXT DEFAULT '',
                updated_at TEXT NOT NULL,
                PRIMARY KEY (day, index_id)
            );
            CREATE TABLE IF NOT EXISTS iteration_proposals (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                created_at TEXT NOT NULL,
                window_days INTEGER NOT NULL,
                target_area TEXT NOT NULL,
                summary TEXT NOT NULL,
                eval_report_json TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'proposed'
            );
            """
        )
        self.db.commit()

    def close(self) -> None:
        self.db.close()

    def __enter__(self) -> "Store":
        return self

    def __exit__(self, *args: Any) -> None:
        self.close()

    def event(self, day: str, kind: str, **details: Any) -> None:
        with self.db:
            self.db.execute(
                "INSERT INTO events(day, kind, details, at) VALUES (?, ?, ?, ?)",
                (day, kind, json.dumps(details, ensure_ascii=False), stamp()),
            )

    def phase(
        self,
        day: str,
        stage: str,
        error: str | None = None,
        body_hash: str | None = None,
    ) -> None:
        with self.db:
            self.db.execute(
                """
                INSERT INTO issues(day, stage, body_hash, error, updated)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(day) DO UPDATE SET
                    stage = excluded.stage,
                    error = excluded.error,
                    body_hash = COALESCE(excluded.body_hash, issues.body_hash),
                    updated = excluded.updated
                """,
                (day, stage, body_hash, error, stamp()),
            )
        self.event(day, "stage", stage=stage, error=error)

    def issue(self, day: str) -> dict[str, Any] | None:
        row = self.db.execute("SELECT * FROM issues WHERE day = ?", (day,)).fetchone()
        return dict(row) if row else None

    def receipts(self, day: str) -> dict[str, dict[str, Any]]:
        rows = self.db.execute("SELECT * FROM receipts WHERE day = ?", (day,)).fetchall()
        return {row["address"]: dict(row) for row in rows}

    def prepare(
        self,
        day: str,
        body_hash: str,
        recipients: Iterable[str],
        domain: str = "qq.com",
    ) -> None:
        target_list = list(recipients)
        old = self.receipts(day)
        if any(r["body_hash"] != body_hash for r in old.values()):
            raise Failure("body_changed_after_delivery_prepared")
        with self._lock, self.db:
            for address in target_list:
                mid = (
                    f"<dailybriefing.{day.replace(':', '.')}"
                    f".{digest(address)[:12]}.{body_hash[:16]}@{domain}>"
                )
                self.db.execute(
                    """
                    INSERT OR IGNORE INTO receipts
                    (day, address, status, message_id, body_hash, updated)
                    VALUES (?, ?, 'pending', ?, ?, ?)
                    """,
                    (day, address, mid, body_hash, stamp()),
                )

    def prepare_recipient(
        self,
        day: str,
        address: str,
        body_hash: str,
        domain: str = "qq.com",
    ) -> None:
        """Per-recipient idempotent prepare allowing point-to-point personalized bodies per address."""
        old = self.receipts(day).get(address)
        if old is not None and old["body_hash"] != body_hash:
            raise Failure("body_changed_after_delivery_prepared")
        mid = (
            f"<dailybriefing.{day.replace(':', '.')}"
            f".{digest(address)[:12]}.{body_hash[:16]}@{domain}>"
        )
        with self._lock, self.db:
            self.db.execute(
                """
                INSERT OR IGNORE INTO receipts
                (day, address, status, message_id, body_hash, updated)
                VALUES (?, ?, 'pending', ?, ?, ?)
                """,
                (day, address, mid, body_hash, stamp()),
            )

    def receipt(
        self,
        day: str,
        address: str,
        status: str,
        code: int | None = None,
    ) -> None:
        existing = self.receipts(day)
        if address not in existing:
            raise Failure("unprepared_recipient")
        with self.db:
            self.db.execute(
                """
                UPDATE receipts
                SET status = ?, code = ?, updated = ?, attempts = attempts + ?
                WHERE day = ? AND address = ?
                """,
                (status, code, stamp(), int(status == "in_flight"), day, address),
            )
        self.event(
            day,
            "recipient",
            recipient_hash=digest(address)[:12],
            status=status,
            code=code,
        )

    def recover(self, day: str) -> None:
        for address, row in self.receipts(day).items():
            if row["status"] == "in_flight":
                self.receipt(day, address, "uncertain")

    def all_accepted(self, day: str, recipients: Iterable[str]) -> bool:
        expected = set(recipients)
        if not expected:
            return False
        current = self.receipts(day)
        return expected <= set(current) and all(
            current[addr]["status"] == "accepted" for addr in expected
        )

    def record_llm_usage(
        self,
        day: str,
        stage: str,
        role: str,
        model: str,
        prompt_tokens: int,
        cached_tokens: int,
        completion_tokens: int,
        reasoning_tokens: int,
        cost_usd: float,
        latency_ms: int,
    ) -> None:
        with self._lock, self.db:
            self.db.execute(
                """
                INSERT INTO llm_usage(
                    day, stage, role, model, prompt_tokens, cached_tokens,
                    completion_tokens, reasoning_tokens, cost_usd, latency_ms, at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    day,
                    stage,
                    role,
                    model,
                    prompt_tokens,
                    cached_tokens,
                    completion_tokens,
                    reasoning_tokens,
                    cost_usd,
                    latency_ms,
                    stamp(),
                ),
            )

    def usage_summary(self, day: str | None = None) -> dict[str, Any]:
        if day:
            rows = self.db.execute(
                "SELECT * FROM llm_usage WHERE day = ? ORDER BY id ASC", (day,)
            ).fetchall()
        else:
            rows = self.db.execute("SELECT * FROM llm_usage ORDER BY id ASC").fetchall()
        by_stage: dict[str, dict[str, Any]] = {}
        total_in = total_cached = total_out = total_reasoning = total_latency = 0
        total_cost = 0.0
        for r in rows:
            total_in += r["prompt_tokens"]
            total_cached += r["cached_tokens"]
            total_out += r["completion_tokens"]
            total_reasoning += r["reasoning_tokens"]
            total_latency += r["latency_ms"]
            total_cost += r["cost_usd"]
            bucket = by_stage.setdefault(
                r["stage"],
                {
                    "calls": 0,
                    "prompt_tokens": 0,
                    "cached_tokens": 0,
                    "completion_tokens": 0,
                    "reasoning_tokens": 0,
                    "cost_usd": 0.0,
                },
            )
            bucket["calls"] += 1
            bucket["prompt_tokens"] += r["prompt_tokens"]
            bucket["cached_tokens"] += r["cached_tokens"]
            bucket["completion_tokens"] += r["completion_tokens"]
            bucket["reasoning_tokens"] += r["reasoning_tokens"]
            bucket["cost_usd"] = round(bucket["cost_usd"] + r["cost_usd"], 6)
        return {
            "scope": day or "all",
            "calls": len(rows),
            "prompt_tokens": total_in,
            "cached_tokens": total_cached,
            "completion_tokens": total_out,
            "reasoning_tokens": total_reasoning,
            "cost_usd": round(total_cost, 6),
            "total_latency_ms": total_latency,
            "by_stage": by_stage,
        }

    def mark_events_used(self, day: str, event_keys: Iterable[str]) -> None:
        with self._lock, self.db:
            for key in event_keys:
                self.db.execute(
                    "INSERT OR IGNORE INTO used_events(event_key, day) VALUES (?, ?)",
                    (key, day),
                )

    def mark_urls_used(self, day: str, urls: Iterable[str]) -> None:
        with self._lock, self.db:
            for url in urls:
                cleaned = str(url or "").strip().split("#")[0]
                if cleaned:
                    self.db.execute(
                        "INSERT OR IGNORE INTO used_urls(url, day) VALUES (?, ?)",
                        (cleaned, day),
                    )

    def recent_used_urls(self, as_of_day: str, lookback_days: int = 14) -> set[str]:
        from datetime import date, timedelta

        cutoff = (date.fromisoformat(as_of_day) - timedelta(days=lookback_days)).isoformat()
        rows = self.db.execute(
            "SELECT url FROM used_urls WHERE day >= ? AND day < ?",
            (cutoff, as_of_day),
        ).fetchall()
        return {str(r["url"]) for r in rows}

    def find_used_event(self, event_key: str) -> str | None:
        row = self.db.execute(
            "SELECT day FROM used_events WHERE event_key = ?", (event_key,)
        ).fetchone()
        return str(row["day"]) if row else None

    def cancel_power(self, day: str) -> None:
        p = self.root / "state" / "power" / f"{day}.cancelled"
        atomic(p, stamp())
        self.event(day, "power_cancelled")

    def save_issue_metrics(self, metrics: dict[str, Any]) -> None:
        with self._lock, self.db:
            self.db.execute(
                """
                INSERT INTO issue_metrics(
                    day, news_count, body_chars, empty_sections_json, section_counts_json,
                    indices_ok, indices_failed, failed_indices_json,
                    deterministic_audit_count, llm_audit_count, repair_calls, total_calls,
                    cost_usd, cost_cny, style_score, style_report_json, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(day) DO UPDATE SET
                    news_count = excluded.news_count,
                    body_chars = excluded.body_chars,
                    empty_sections_json = excluded.empty_sections_json,
                    section_counts_json = excluded.section_counts_json,
                    indices_ok = excluded.indices_ok,
                    indices_failed = excluded.indices_failed,
                    failed_indices_json = excluded.failed_indices_json,
                    deterministic_audit_count = excluded.deterministic_audit_count,
                    llm_audit_count = excluded.llm_audit_count,
                    repair_calls = excluded.repair_calls,
                    total_calls = excluded.total_calls,
                    cost_usd = excluded.cost_usd,
                    cost_cny = excluded.cost_cny,
                    style_score = excluded.style_score,
                    style_report_json = excluded.style_report_json,
                    created_at = excluded.created_at
                """,
                (
                    metrics["day"],
                    int(metrics["news_count"]),
                    int(metrics["body_chars"]),
                    json.dumps(metrics["empty_sections"], ensure_ascii=False),
                    json.dumps(metrics["section_counts"], ensure_ascii=False),
                    int(metrics["indices_ok"]),
                    int(metrics["indices_failed"]),
                    json.dumps(metrics["failed_indices"], ensure_ascii=False),
                    int(metrics["deterministic_audit_count"]),
                    int(metrics["llm_audit_count"]),
                    int(metrics["repair_calls"]),
                    int(metrics["total_calls"]),
                    float(metrics["cost_usd"]),
                    float(metrics["cost_cny"]),
                    float(metrics["style_score"]),
                    json.dumps(metrics["style_report"], ensure_ascii=False),
                    stamp(),
                ),
            )

    def save_source_health_rows(self, day: str, rows: list[dict[str, Any]]) -> None:
        ts = stamp()
        with self._lock, self.db:
            for r in rows:
                self.db.execute(
                    """
                    INSERT INTO source_health(
                        day, index_id, status, candidate_count, selected_count,
                        published_count, error_code, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(day, index_id) DO UPDATE SET
                        status = excluded.status,
                        candidate_count = excluded.candidate_count,
                        selected_count = excluded.selected_count,
                        published_count = excluded.published_count,
                        error_code = excluded.error_code,
                        updated_at = excluded.updated_at
                    """,
                    (
                        day,
                        r["index_id"],
                        r["status"],
                        int(r["candidate_count"]),
                        int(r["selected_count"]),
                        int(r["published_count"]),
                        str(r.get("error_code") or ""),
                        ts,
                    ),
                )

    def recent_issue_metrics(self, limit: int = 7) -> list[dict[str, Any]]:
        rows = self.db.execute(
            "SELECT * FROM issue_metrics ORDER BY day DESC LIMIT ?", (int(limit),)
        ).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            for k in (
                "empty_sections_json",
                "section_counts_json",
                "failed_indices_json",
                "style_report_json",
            ):
                d[k[:-5]] = json.loads(d.pop(k))
            out.append(d)
        return out

    def recent_source_health(self, days: list[str]) -> list[dict[str, Any]]:
        if not days:
            return []
        placeholders = ",".join("?" for _ in days)
        rows = self.db.execute(
            f"SELECT * FROM source_health WHERE day IN ({placeholders}) ORDER BY day DESC, index_id ASC",
            tuple(days),
        ).fetchall()
        return [dict(r) for r in rows]

    def record_proposal(
        self,
        window_days: int,
        target_area: str,
        summary: str,
        eval_report: dict[str, Any],
        status: str = "proposed",
    ) -> int:
        with self._lock, self.db:
            cur = self.db.execute(
                """
                INSERT INTO iteration_proposals(created_at, window_days, target_area, summary, eval_report_json, status)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    stamp(),
                    int(window_days),
                    target_area,
                    summary,
                    json.dumps(eval_report, ensure_ascii=False),
                    status,
                ),
            )
            return int(cur.lastrowid or 0)

    # --- Subscriber management (for Console & Commercial distribution) ---

    @staticmethod
    def _decode_subscriber(row: sqlite3.Row | dict[str, Any]) -> dict[str, Any]:
        d = dict(row)
        raw_pref = d.get("preferences_json") or "{}"
        try:
            prof = json.loads(raw_pref) if isinstance(raw_pref, str) else dict(raw_pref)
            if not isinstance(prof, dict):
                prof = {}
        except ValueError:
            prof = {}
        d["profile"] = prof
        return d

    def list_subscribers(self, edition: str | None = None) -> list[dict[str, Any]]:
        if edition:
            rows = self.db.execute(
                "SELECT * FROM subscribers WHERE edition = ? ORDER BY created_at DESC, email ASC",
                (edition,),
            ).fetchall()
        else:
            rows = self.db.execute(
                "SELECT * FROM subscribers ORDER BY created_at DESC, email ASC"
            ).fetchall()
        return [self._decode_subscriber(r) for r in rows]

    def get_subscriber(self, email: str) -> dict[str, Any] | None:
        addr = str(email or "").strip().lower()
        if not addr:
            return None
        row = self.db.execute("SELECT * FROM subscribers WHERE email = ?", (addr,)).fetchone()
        return self._decode_subscriber(row) if row else None

    def update_subscriber_profile(
        self,
        email: str,
        profile: dict[str, Any],
        *,
        name: str | None = None,
        tier: str | None = None,
        status: str | None = None,
        edition: str | None = None,
    ) -> dict[str, Any]:
        addr = str(email or "").strip().lower()
        if not addr or "@" not in addr or "." not in addr.split("@", 1)[-1]:
            raise Failure("invalid_subscriber_email")
        existing = self.get_subscriber(addr)
        if not existing:
            self.upsert_subscriber(
                addr,
                name=(name or "").strip(),
                tier=(tier or "free").strip() or "free",
                status=status or "active",
                edition=edition or "personal",
            )
            existing = self.get_subscriber(addr) or {"email": addr, "name": "", "tier": "free", "status": "active", "edition": "personal"}
        merged_name = existing["name"] if name is None else name.strip()
        merged_tier = existing["tier"] if tier is None else (tier.strip() or "free")
        merged_status = existing["status"] if status is None else (status if status in ("active", "paused", "unsubscribed") else existing["status"])
        merged_edition = existing["edition"] if edition is None else (edition if edition in ("personal", "commercial") else existing["edition"])
        pref_str = json.dumps(profile if isinstance(profile, dict) else {}, ensure_ascii=False)
        with self._lock, self.db:
            self.db.execute(
                """
                UPDATE subscribers
                SET name = ?, tier = ?, status = ?, edition = ?, preferences_json = ?, updated_at = ?
                WHERE email = ?
                """,
                (merged_name, merged_tier, merged_status, merged_edition, pref_str, stamp(), addr),
            )
        updated = self.get_subscriber(addr)
        return updated or {"email": addr, "profile": profile}

    def upsert_subscriber(
        self,
        email: str,
        *,
        name: str = "",
        tier: str = "free",
        status: str = "active",
        edition: str = "commercial",
    ) -> dict[str, Any]:
        addr = str(email or "").strip().lower()
        if not addr or "@" not in addr or "." not in addr.split("@", 1)[-1]:
            raise Failure("invalid_subscriber_email")
        if status not in ("active", "paused", "unsubscribed"):
            status = "active"
        if edition not in ("personal", "commercial"):
            edition = "commercial"
        ts = stamp()
        with self._lock, self.db:
            self.db.execute(
                """
                INSERT INTO subscribers(email, name, tier, status, edition, preferences_json, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, '{}', ?, ?)
                ON CONFLICT(email) DO UPDATE SET
                    name = excluded.name,
                    tier = excluded.tier,
                    status = excluded.status,
                    edition = excluded.edition,
                    updated_at = excluded.updated_at
                """,
                (addr, name.strip(), tier.strip() or "free", status, edition, ts, ts),
            )
        row = self.db.execute("SELECT * FROM subscribers WHERE email = ?", (addr,)).fetchone()
        return dict(row) if row else {"email": addr}

    def delete_subscriber(self, email: str) -> bool:
        addr = str(email or "").strip().lower()
        with self._lock, self.db:
            cur = self.db.execute("DELETE FROM subscribers WHERE email = ?", (addr,))
            return cur.rowcount > 0

    def import_subscribers_csv(self, csv_text: str, default_edition: str = "commercial") -> dict[str, int]:
        import csv
        import io

        reader = csv.DictReader(io.StringIO(csv_text.strip()))
        added = 0
        skipped = 0
        if reader.fieldnames and any(f.strip().lower() == "email" for f in reader.fieldnames):
            for row in reader:
                norm = {str(k).strip().lower(): str(v or "").strip() for k, v in row.items() if k}
                em = norm.get("email", "")
                if not em or "@" not in em:
                    skipped += 1
                    continue
                self.upsert_subscriber(
                    em,
                    name=norm.get("name", ""),
                    tier=norm.get("tier", "free") or "free",
                    status=norm.get("status", "active") or "active",
                    edition=norm.get("edition", default_edition) or default_edition,
                )
                added += 1
        else:
            # Plain one-email-per-line or comma-separated fallback
            for token in csv_text.replace(",", "\n").splitlines():
                em = token.strip()
                if not em or em.lower() == "email" or "@" not in em:
                    if em and em.lower() != "email":
                        skipped += 1
                    continue
                self.upsert_subscriber(em, edition=default_edition)
                added += 1
        return {"imported": added, "skipped": skipped}

    def export_subscribers_csv(self) -> str:
        import csv
        import io

        buf = io.StringIO()
        writer = csv.DictWriter(
            buf, fieldnames=["email", "name", "tier", "status", "edition", "created_at", "updated_at"]
        )
        writer.writeheader()
        for row in self.list_subscribers():
            writer.writerow({k: row.get(k, "") for k in writer.fieldnames})
        return buf.getvalue()
