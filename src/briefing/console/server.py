from __future__ import annotations

import json
import mimetypes
import re
import threading
import time
import urllib.parse
import webbrowser
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from ..collectors.collector import Collector
from ..core.runtime import (
    Failure,
    ROOT,
    RunLock,
    atomic,
    digest,
    load_delivery_config,
    load_edition_config,
    load_llm_config,
    load_sources_config,
    now,
    read_json,
    requirements_for_day,
    safe_error,
    write_json,
)
from ..core.store import Store
from ..delivery.channels import (
    load_qq_smtp_code,
    mask_secret,
    resolve_recipients,
    save_smtp_code_dpapi,
    send_smtp_probe,
)
from ..delivery.mailer import apply_retention, cleanup_old_issues, send_issue
from ..evolution.reviewer import build_review_report, offline_replay_eval, render_review_markdown
from ..i18n.locales import DEFAULT_DOMAINS, SUPPORTED_LANGUAGES, localized_domain_name
from ..llm.client import LLMClient, load_llm_api_key, save_llm_api_key_dpapi
from ..personal.assembler import assemble_recipient_edition, normalize_recipient_profile
from ..personal.todo import (
    parse_todo_items_for_day,
    save_todo_items_for_day,
    todo_file_for_recipient,
)
from ..personal.weather import build_open_meteo_url
from ..pipeline import build_issue, build_recipient_renderer, load_bundle, probe_sources, verify_ready
from ..scheduler.service import (
    ConsoleHeartbeatScheduler,
    compute_next_run,
    normalize_schedule,
    sync_windows_scheduled_task,
)

_UI_HTML_PATH = Path(__file__).resolve().with_name("ui.html")
_STATIC_DIR = Path(__file__).resolve().with_name("static")
_STATIC_MIME_TYPES = {
    ".css": "text/css; charset=utf-8",
    ".js": "application/javascript; charset=utf-8",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".svg": "image/svg+xml",
    ".webp": "image/webp",
    ".ico": "image/x-icon",
}

CITY_PRESETS = [
    {"city_name": "北京", "label": "北京市区", "city": "北京市", "latitude": 39.9042, "longitude": 116.4074},
    {"city_name": "上海", "label": "上海市区", "city": "上海市", "latitude": 31.2304, "longitude": 121.4737},
    {"city_name": "深圳", "label": "深圳市区", "city": "广东省深圳市", "latitude": 22.5431, "longitude": 114.0579},
    {"city_name": "杭州", "label": "杭州市区", "city": "浙江省杭州市", "latitude": 30.2741, "longitude": 120.1551},
    {"city_name": "武汉", "label": "武汉市区", "city": "湖北省武汉市", "latitude": 30.5928, "longitude": 114.3055},
    {"city_name": "成都", "label": "成都市区", "city": "四川省成都市", "latitude": 30.5728, "longitude": 104.0668},
    {"city_name": "广州", "label": "广州市区", "city": "广东省广州市", "latitude": 23.1291, "longitude": 113.2644},
    {"city_name": "南京", "label": "南京市区", "city": "江苏省南京市", "latitude": 32.0603, "longitude": 118.7969},
]

SMTP_PRESETS = {
    "qq": {"provider": "QQ邮箱", "host": "smtp.qq.com", "port": 465, "security": "ssl"},
    "163": {"provider": "网易163邮箱", "host": "smtp.163.com", "port": 465, "security": "ssl"},
    "aliyun": {"provider": "阿里企业邮", "host": "smtp.qiye.aliyun.com", "port": 465, "security": "ssl"},
    "exmail": {"provider": "腾讯企业邮", "host": "smtp.exmail.qq.com", "port": 465, "security": "ssl"},
    "gmail": {"provider": "Gmail", "host": "smtp.gmail.com", "port": 587, "security": "starttls"},
}


class JobManager:
    """Single-flight background job runner with live stage/progress updates."""

    def __init__(self, root: Path) -> None:
        self.root = Path(root)
        self._lock = threading.Lock()
        self._state: dict[str, Any] = {
            "running": False,
            "job_id": None,
            "kind": None,
            "stage": "idle",
            "detail": "",
            "started_at": None,
            "finished_at": None,
            "elapsed_sec": 0.0,
            "ok": None,
            "error": None,
            "result": None,
            "logs": [],
        }

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            snap = dict(self._state)
            if snap["running"] and snap.get("_t0"):
                snap["elapsed_sec"] = round(time.monotonic() - float(snap["_t0"]), 1)
            snap.pop("_t0", None)
            snap["logs"] = list(snap["logs"][-25:])
            return snap

    def _update(self, stage: str, detail: str = "") -> None:
        with self._lock:
            self._state["stage"] = stage
            self._state["detail"] = detail
            self._state["logs"].append(f"[{now().strftime('%H:%M:%S')}] {stage}: {detail}")

    def start(self, kind: str, payload: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            if self._state["running"]:
                raise Failure("another_job_is_running")
            jid = f"{kind}-{int(time.time())}"
            self._state = {
                "running": True,
                "job_id": jid,
                "kind": kind,
                "stage": "starting",
                "detail": f"启动任务 {kind}...",
                "started_at": now().isoformat(),
                "finished_at": None,
                "elapsed_sec": 0.0,
                "ok": None,
                "error": None,
                "result": None,
                "logs": [f"[{now().strftime('%H:%M:%S')}] 启动任务 {kind}"],
                "_t0": time.monotonic(),
            }

        t = threading.Thread(target=self._run_worker, args=(kind, payload), daemon=True)
        t.start()
        return self.snapshot()

    def _run_worker(self, kind: str, payload: dict[str, Any]) -> None:
        day = str(payload.get("date") or now().date().isoformat())
        try:
            res = self._execute(kind, day, payload)
            with self._lock:
                self._state["ok"] = True
                self._state["stage"] = "done"
                self._state["detail"] = "任务执行完成"
                self._state["result"] = res
                self._state["logs"].append(f"[{now().strftime('%H:%M:%S')}] 完成")
        except Exception as exc:
            err = safe_error(exc)
            with self._lock:
                self._state["ok"] = False
                self._state["stage"] = "failed"
                self._state["error"] = err
                self._state["detail"] = f"执行失败：{err}"
                self._state["logs"].append(f"[{now().strftime('%H:%M:%S')}] 失败: {err}")
        finally:
            with self._lock:
                t0 = float(self._state.get("_t0") or time.monotonic())
                self._state["elapsed_sec"] = round(time.monotonic() - t0, 1)
                self._state["finished_at"] = now().isoformat()
                self._state["running"] = False

    def _execute(self, kind: str, day: str, payload: dict[str, Any]) -> Any:
        if kind == "probe_sources":
            self._update("probing", "正在探测全部启用信源与天气接口...")
            return probe_sources(day, self.root)

        if kind == "fetch_candidates":
            self._update("collecting", "正在抓取最新信源并构建今日候选池...")
            base = self.root / f"cache/{day}"
            base.mkdir(parents=True, exist_ok=True)
            existing = read_json(base / "sources.json") if (base / "sources.json").is_file() else {}
            col = Collector(self.root)
            sources = col.collect_indices(day, existing)
            with Store(self.root) as store:
                prior = store.recent_used_urls(as_of_day=day, lookback_days=14)
            cands = col.discover_candidates(sources, day, exclude_urls=prior)
            write_json(base / "candidates.json", cands)
            return {"date": day, "candidate_count": len(cands)}

        if kind == "generate_acceptance":
            with RunLock(self.root), Store(self.root) as store:
                # Allow forcing regeneration from console if requested
                if payload.get("force"):
                    base = self.root / f"cache/{day}"
                    for f in ("selected.json", "document.json", "review.json", "gate.json"):
                        p = base / f
                        if p.is_file():
                            p.unlink()
                    rp = self.root / f"state/ready/{day}.json"
                    if rp.is_file():
                        rp.unlink()
                build_issue(day, store, root=self.root, progress_cb=self._update)
                ready = read_json(self.root / f"state/ready/{day}.json")
                return {"date": day, "metrics": ready.get("metrics", {})}

        if kind == "generate_curated":
            items = list(payload.get("selected") or [])
            if not items:
                raise Failure("no_candidates_selected")
            with RunLock(self.root), Store(self.root) as store:
                rp = self.root / f"state/ready/{day}.json"
                if rp.is_file():
                    rp.unlink()
                build_issue(
                    day,
                    store,
                    root=self.root,
                    curated_selected=items,
                    progress_cb=self._update,
                )
                ready = read_json(self.root / f"state/ready/{day}.json")
                return {"date": day, "metrics": ready.get("metrics", {}), "curated_count": len(items)}

        if kind == "send_acceptance":
            with RunLock(self.root), Store(self.root) as store:
                self._update("verifying", "正在校验当日就绪稿件...")
                text = verify_ready(day, root=self.root)
                if payload.get("reset_acceptance"):
                    with store.db:
                        store.db.execute("DELETE FROM receipts WHERE day = ?", (day + ":acceptance",))
                        store.db.execute("DELETE FROM issues WHERE day = ?", (day + ":acceptance",))
                self._update("delivering", "正在按收件人侧写与语种通过验收通道投递图文邮件...")
                renderer = build_recipient_renderer(day, store, root=self.root)
                res = send_issue(store, day, text, root=self.root, acceptance=True, recipient_renderer=renderer)
                return {"date": day, "result": res, "receipts": store.receipts(day + ":acceptance")}

        if kind == "send_production":
            delivery_cfg = load_delivery_config(self.root)
            if delivery_cfg.get("delivery", {}).get("test_mode", True):
                raise Failure("test_mode_blocks_production_send")
            edition_mode = str(load_edition_config(self.root).get("mode", "personal"))
            with RunLock(self.root), Store(self.root) as store:
                recipients = resolve_recipients(delivery_cfg, store=store, edition_mode=edition_mode)
                self._update("verifying", f"正在校验正式稿件，准备投递给 {len(recipients)} 位收件人...")
                text = verify_ready(day, root=self.root)
                self._update("delivering", f"正在向 {len(recipients)} 位收件人点对点投递个性化图文日报...")
                renderer = build_recipient_renderer(day, store, root=self.root)
                res = send_issue(store, day, text, root=self.root, recipients=recipients, recipient_renderer=renderer)
                if res == "accepted":
                    doc, src_bundle, *_ = load_bundle(day, self.root)
                    store.mark_events_used(day, [it["event_key"] for it in doc.get("news", [])])
                    pub_urls = [
                        src_bundle.get((it.get("time_evidence") or {}).get("source_id", ""), {}).get("url", "")
                        for it in doc.get("news", [])
                    ]
                    store.mark_urls_used(day, [u for u in pub_urls if u])
                    cleanup_old_issues(store, day, recipients, root=self.root)
                    apply_retention(store, day, recipients, root=self.root)
                    store.phase(day, "complete")
                return {"date": day, "result": res, "recipient_count": len(recipients)}

        if kind == "weekly_review":
            days = int(payload.get("days", 7))
            self._update("reviewing", f"正在汇总最近 {days} 天信源健康度、成本与央视文风得分...")
            with Store(self.root) as store:
                report = build_review_report(store, days=days, root=self.root)
            reports_dir = self.root / "reports"
            reports_dir.mkdir(parents=True, exist_ok=True)
            write_json(reports_dir / f"review-{day}.json", report)
            atomic(reports_dir / f"review-{day}.md", render_review_markdown(report))
            return report

        if kind == "replay_eval":
            target_day = str(payload.get("date") or day)
            self._update("replaying", f"正在沙盒中对 {target_day} 缓存原文执行 A/B 回放验证...")
            return offline_replay_eval(target_day, root=self.root)

        raise Failure(f"unknown_job_kind_{kind}")


def _build_console_state(root: Path, jobs: JobManager) -> dict[str, Any]:
    day = now().date().isoformat()
    edition = load_edition_config(root)
    llm_cfg = load_llm_config(root)
    delivery_cfg = load_delivery_config(root)
    sources_cfg = load_sources_config(root)
    smtp_cfg = delivery_cfg.get("smtp") or {}

    # Secret status (NEVER return plaintext!)
    llm_configured = False
    llm_masked = ""
    try:
        k = load_llm_api_key(llm_cfg, root)
        llm_configured = bool(k)
        llm_masked = mask_secret(k)
    except Exception:
        pass

    smtp_configured = False
    smtp_masked = ""
    try:
        c = load_qq_smtp_code(smtp_cfg)
        smtp_configured = bool(c)
        smtp_masked = mask_secret(c)
    except Exception:
        pass

    with Store(root) as store:
        issue = store.issue(day)
        acc_issue = store.issue(day + ":acceptance")
        receipts = store.receipts(day)
        acc_receipts = store.receipts(day + ":acceptance")
        usage = store.usage_summary(day)
        recent_metrics = store.recent_issue_metrics(limit=7)
        health_rows = store.recent_source_health([m["day"] for m in recent_metrics])
        subscribers = store.list_subscribers()
        active_recipients = resolve_recipients(delivery_cfg, store=store, edition_mode=str(edition.get("mode", "personal")))

    rate = float(llm_cfg.get("usd_to_cny", 7.25))
    usage["cost_cny"] = round(float(usage["cost_usd"]) * rate, 4)

    # Aggregate 7d source health for the Sources tab
    src_stats: dict[str, dict[str, Any]] = {}
    for row in health_rows:
        idx = row["index_id"]
        st = src_stats.setdefault(idx, {"days_ok": 0, "days_failed": 0, "published": 0, "candidates": 0})
        if row["status"] == "ok":
            st["days_ok"] += 1
        else:
            st["days_failed"] += 1
        st["published"] += int(row["published_count"])
        st["candidates"] += int(row["candidate_count"])

    ready_path = root / f"state/ready/{day}.json"
    ready_metrics = read_json(ready_path).get("metrics", {}) if ready_path.is_file() else {}
    today_telemetry = recent_metrics[0] if (recent_metrics and recent_metrics[0]["day"] == day) else None

    # Find latest preview day available
    preview_days = sorted(
        [p.stem for p in (root / "previews").glob("*.html") if re.fullmatch(r"\d{4}-\d{2}-\d{2}", p.stem)],
        reverse=True,
    ) if (root / "previews").is_dir() else []

    # Build unified recipient list (default + static QQ emails + SQLite subscribers) for preview & todo switchers
    sub_by_email = {str(s["email"]).lower(): s for s in subscribers}
    seen_emails: set[str] = set()
    preview_recipients: list[dict[str, Any]] = [
        {"email": "", "label": "默认视角（全局基础版）", "name": "", "source": "default", "profile": {}}
    ]
    for raw_em in (smtp_cfg.get("recipient_emails") or []):
        em = str(raw_em or "").strip().lower()
        if not em or em in seen_emails:
            continue
        seen_emails.add(em)
        sub = sub_by_email.get(em)
        nm = (sub.get("name") if sub else "") or ""
        preview_recipients.append(
            {
                "email": em,
                "label": f"{em}" + (f" ({nm})" if nm else " [固定收件人]"),
                "name": nm,
                "source": "static",
                "profile": (sub.get("profile") if sub else {}) or {},
            }
        )
    for sub in subscribers:
        em = str(sub["email"]).strip().lower()
        if not em or em in seen_emails:
            continue
        seen_emails.add(em)
        nm = str(sub.get("name") or "")
        preview_recipients.append(
            {
                "email": em,
                "label": f"{em}" + (f" ({nm})" if nm else ""),
                "name": nm,
                "source": "subscriber",
                "profile": sub.get("profile") or {},
            }
        )

    domains = edition.get("domains") or DEFAULT_DOMAINS
    schedule_status = compute_next_run(delivery_cfg.get("schedule"))

    return {
        "date": day,
        "now": now().isoformat(),
        "preview_days": preview_days[:10],
        "has_today_preview": (root / f"previews/{day}.html").is_file(),
        "issue": issue,
        "acceptance_issue": acc_issue,
        "receipts": receipts,
        "acceptance_receipts": acc_receipts,
        "ready_metrics": ready_metrics,
        "today_style_score": today_telemetry.get("style_score") if today_telemetry else None,
        "today_usage": usage,
        "active_recipients": active_recipients,
        "preview_recipients": preview_recipients,
        "domains": domains,
        "languages": SUPPORTED_LANGUAGES,
        "schedule_status": schedule_status,
        "subscriber_counts": {
            "total": len(subscribers),
            "active": sum(1 for s in subscribers if s["status"] == "active"),
        },
        "secrets": {
            "llm_configured": llm_configured,
            "llm_masked": llm_masked,
            "smtp_configured": smtp_configured,
            "smtp_masked": smtp_masked,
        },
        "configs": {
            "edition": edition,
            "llm": llm_cfg,
            "delivery": delivery_cfg,
            "sources": sources_cfg,
        },
        "source_health_7d": src_stats,
        "presets": {
            "cities": CITY_PRESETS,
            "smtp": SMTP_PRESETS,
        },
        "job": jobs.snapshot(),
    }


def _make_handler(root: Path, jobs: JobManager) -> type[BaseHTTPRequestHandler]:
    class ConsoleHandler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:  # noqa: A003
            return  # Keep terminal clean

        def _send_json(self, data: Any, status: int = 200) -> None:
            raw = json.dumps(data, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(raw)

        def _send_bytes(self, data: bytes, content_type: str, status: int = 200, extra_headers: dict[str, str] | None = None) -> None:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(data)))
            headers_map = extra_headers or {}
            if not any(k.lower() == "cache-control" for k in headers_map):
                self.send_header("Cache-Control", "no-store")
            for k, v in headers_map.items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(data)

        def _check_local_origin(self) -> bool:
            origin = self.headers.get("Origin")
            if not origin:
                return True
            parsed = urllib.parse.urlsplit(origin)
            return parsed.hostname in ("127.0.0.1", "localhost")

        def _read_json_body(self) -> dict[str, Any]:
            length = int(self.headers.get("Content-Length") or "0")
            if length > 2_000_000:
                raise Failure("request_body_too_large")
            raw = self.rfile.read(length) if length > 0 else b"{}"
            try:
                obj = json.loads(raw.decode("utf-8"))
            except ValueError:
                raise Failure("invalid_json_body") from None
            if not isinstance(obj, dict):
                raise Failure("json_object_required")
            return obj

        def do_GET(self) -> None:  # noqa: N802
            parsed = urllib.parse.urlsplit(self.path)
            path = parsed.path
            query = urllib.parse.parse_qs(parsed.query)
            try:
                if path in ("/", "/index.html"):
                    html_bytes = _UI_HTML_PATH.read_bytes()
                    self._send_bytes(html_bytes, "text/html; charset=utf-8")
                    return

                if path.startswith("/static/"):
                    raw_sub = path[len("/static/"):]
                    rel_sub = urllib.parse.unquote(raw_sub)
                    if (
                        not rel_sub
                        or "\x00" in rel_sub
                        or "\\" in raw_sub
                        or "\\" in rel_sub
                        or ":" in rel_sub
                        or rel_sub.startswith("/")
                        or ".." in raw_sub.split("/")
                        or ".." in rel_sub.split("/")
                    ):
                        self.send_error(HTTPStatus.NOT_FOUND)
                        return
                    static_root = _STATIC_DIR.resolve()
                    try:
                        target = (static_root / rel_sub).resolve()
                        target.relative_to(static_root)
                    except (ValueError, OSError):
                        self.send_error(HTTPStatus.NOT_FOUND)
                        return
                    if not target.is_file() or target.is_dir():
                        self.send_error(HTTPStatus.NOT_FOUND)
                        return
                    ctype = (
                        _STATIC_MIME_TYPES.get(target.suffix.lower())
                        or mimetypes.guess_type(str(target))[0]
                        or "application/octet-stream"
                    )
                    self._send_bytes(
                        target.read_bytes(),
                        ctype,
                        extra_headers={
                            "Cache-Control": "public, max-age=300",
                            "X-Content-Type-Options": "nosniff",
                        },
                    )
                    return

                if path == "/api/state":
                    self._send_json(_build_console_state(root, jobs))
                    return

                if path == "/api/jobs/current":
                    self._send_json(jobs.snapshot())
                    return

                if path == "/api/prompt":
                    p = root / "prompts/cctv_editorial_prompt.md"
                    txt = p.read_text(encoding="utf-8-sig") if p.is_file() else ""
                    self._send_json({"path": str(p), "content": txt})
                    return

                if path == "/api/todo":
                    em = (query.get("email") or [""])[0].strip() or None
                    p = todo_file_for_recipient(em, root=root)
                    txt = p.read_text(encoding="utf-8-sig") if p.is_file() else ""
                    self._send_json({"email": em or "", "path": str(p), "content": txt})
                    return

                if path == "/api/todo/items":
                    day = (query.get("date") or [now().date().isoformat()])[0]
                    em = (query.get("email") or [""])[0].strip() or None
                    p = todo_file_for_recipient(em, root=root)
                    txt = p.read_text(encoding="utf-8-sig") if p.is_file() else ""
                    items = parse_todo_items_for_day(txt, day)
                    self._send_json({"date": day, "email": em or "", "path": str(p), "items": items, "raw": txt})
                    return

                if path == "/api/candidates":
                    day = (query.get("date") or [now().date().isoformat()])[0]
                    base = root / f"cache/{day}"
                    cands: list[dict[str, Any]] = []
                    if (base / "candidates.json").is_file():
                        cands = read_json(base / "candidates.json")
                    elif (base / "sources.json").is_file():
                        src = read_json(base / "sources.json")
                        with Store(root) as store:
                            prior = store.recent_used_urls(as_of_day=day, lookback_days=14)
                        cands = Collector(root).discover_candidates(src, day, exclude_urls=prior)
                    self._send_json({"date": day, "candidates": cands})
                    return

                if path == "/api/subscribers":
                    with Store(root) as store:
                        rows = store.list_subscribers()
                    self._send_json({"subscribers": rows})
                    return

                if path == "/api/subscribers/export":
                    with Store(root) as store:
                        csv_data = store.export_subscribers_csv()
                    self._send_bytes(
                        csv_data.encode("utf-8-sig"),
                        "text/csv; charset=utf-8",
                        extra_headers={"Content-Disposition": 'attachment; filename="subscribers.csv"'},
                    )
                    return

                if path == "/api/evolution/review":
                    days = int((query.get("days") or ["7"])[0])
                    with Store(root) as store:
                        rep = build_review_report(store, days=days, root=root)
                    self._send_json(rep)
                    return

                if path == "/api/preview/recipient":
                    day = (query.get("date") or [now().date().isoformat()])[0]
                    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", day):
                        raise Failure("invalid_preview_date")
                    em = (query.get("email") or [""])[0].strip().lower() or None
                    lang_override = (query.get("lang") or [""])[0].strip()
                    allow_translate = (query.get("translate") or ["0"])[0] in ("1", "true", "yes")
                    base = root / f"cache/{day}"
                    doc_p, src_p, cov_p = base / "document.json", base / "sources.json", base / "coverage.json"
                    if not (doc_p.is_file() and src_p.is_file() and cov_p.is_file()):
                        self._send_bytes(
                            "<p style='font-family:sans-serif;padding:24px;'>当日尚未生成结构化底稿，请先点击「生成今日图文日报」。</p>".encode("utf-8"),
                            "text/html; charset=utf-8",
                            404,
                        )
                        return
                    doc = read_json(doc_p)
                    sources = read_json(src_p)
                    coverage = read_json(cov_p)
                    media_map = read_json(base / "media.json") if (base / "media.json").is_file() else {}
                    policy = requirements_for_day(day, root)
                    raw_profile: dict[str, Any] = {}
                    sub_name = ""
                    if em:
                        with Store(root) as store:
                            sub = store.get_subscriber(em)
                        if sub:
                            raw_profile = dict(sub.get("profile") or {})
                            sub_name = str(sub.get("name") or "")
                    if lang_override:
                        raw_profile["language"] = lang_override
                    llm_client = None
                    if allow_translate:
                        with Store(root) as store:
                            llm_client = LLMClient(root=root, store=store)
                            assembled = assemble_recipient_edition(
                                doc,
                                sources,
                                coverage,
                                policy,
                                day,
                                recipient_email=em,
                                raw_profile=raw_profile,
                                subscriber_name=sub_name,
                                media_map=media_map,
                                root=root,
                                llm=llm_client,
                                allow_live_weather_fetch=False,
                            )
                    else:
                        assembled = assemble_recipient_edition(
                            doc,
                            sources,
                            coverage,
                            policy,
                            day,
                            recipient_email=em,
                            raw_profile=raw_profile,
                            subscriber_name=sub_name,
                            media_map=media_map,
                            root=root,
                            llm=None,
                            allow_live_weather_fetch=False,
                        )
                    html_txt = str(assembled["html_preview"]).replace(
                        f'src="assets/{day}/', f'src="/api/preview-assets/{day}/'
                    )
                    self._send_bytes(html_txt.encode("utf-8"), "text/html; charset=utf-8")
                    return

                m_prev = re.fullmatch(r"/api/preview/(\d{4}-\d{2}-\d{2})", path)
                if m_prev:
                    day = m_prev.group(1)
                    p = (root / f"previews/{day}.html").resolve()
                    p.relative_to((root / "previews").resolve())
                    if not p.is_file():
                        self._send_bytes(b"<p style='font-family:sans-serif;padding:24px;'>\xe5\xbd\x93\xe6\x97\xa5\xe5\xb0\x9a\xe6\x9c\xaa\xe7\x94\x9f\xe6\x88\x90\xe9\xa2\x84\xe8\xa7\x88</p>", "text/html; charset=utf-8", 404)
                        return
                    html_txt = p.read_text(encoding="utf-8")
                    # Rewrite relative preview asset paths so iframe loads local images cleanly!
                    html_txt = html_txt.replace(f'src="assets/{day}/', f'src="/api/preview-assets/{day}/')
                    self._send_bytes(html_txt.encode("utf-8"), "text/html; charset=utf-8")
                    return

                m_asset = re.fullmatch(r"/api/preview-assets/(\d{4}-\d{2}-\d{2})/([A-Za-z0-9._-]+)", path)
                if m_asset:
                    day, fname = m_asset.group(1), m_asset.group(2)
                    p = (root / f"previews/assets/{day}/{fname}").resolve()
                    p.relative_to((root / "previews/assets").resolve())
                    if not p.is_file():
                        self.send_error(HTTPStatus.NOT_FOUND)
                        return
                    ctype = mimetypes.guess_type(str(p))[0] or "application/octet-stream"
                    self._send_bytes(p.read_bytes(), ctype)
                    return

                self.send_error(HTTPStatus.NOT_FOUND)
            except Exception as exc:
                self._send_json({"error": safe_error(exc)}, status=400)

        def do_POST(self) -> None:  # noqa: N802
            if not self._check_local_origin():
                self._send_json({"error": "forbidden_cross_origin"}, status=403)
                return
            path = urllib.parse.urlsplit(self.path).path
            try:
                body = self._read_json_body()

                if path == "/api/config/edition":
                    cur = load_edition_config(root)
                    for k in ("publication_name", "mode", "default_language", "reading_minutes", "news_min", "news_max", "body_chars_min", "body_chars_max", "body_chars_target"):
                        if k in body:
                            cur[k] = body[k]
                    if isinstance(body.get("sections"), dict):
                        cur["sections"] = {k: max(0, int(v)) for k, v in body["sections"].items()}
                        if isinstance(cur.get("domains"), list):
                            for d in cur["domains"]:
                                if d.get("id") in cur["sections"]:
                                    d["min_items"] = cur["sections"][d["id"]]
                    if isinstance(body.get("preferences"), dict):
                        cur["preferences"] = {**(cur.get("preferences") or {}), **body["preferences"]}
                    if isinstance(body.get("agent_profile"), dict):
                        cur["agent_profile"] = {**(cur.get("agent_profile") or {}), **body["agent_profile"]}
                    if isinstance(body.get("personal_overlay"), dict):
                        po = dict(cur.get("personal_overlay") or {})
                        for pk, pv in body["personal_overlay"].items():
                            if pk == "location" and isinstance(pv, dict):
                                po["location"] = {**(po.get("location") or {}), **pv}
                            else:
                                po[pk] = pv
                        cur["personal_overlay"] = po
                    if isinstance(body.get("commercial_overlay"), dict):
                        cur["commercial_overlay"] = {**(cur.get("commercial_overlay") or {}), **body["commercial_overlay"]}
                    if isinstance(body.get("editorial_pipeline"), dict):
                        cur["editorial_pipeline"] = {**(cur.get("editorial_pipeline") or {}), **body["editorial_pipeline"]}
                    write_json(root / "config/edition.json", cur)

                    # Sync weather Open-Meteo URL in config/sources.json when lat/lon updated
                    loc = (cur.get("personal_overlay") or {}).get("location") or {}
                    if loc.get("latitude") is not None and loc.get("longitude") is not None:
                        scfg = load_sources_config(root)
                        new_url = build_open_meteo_url(
                            float(loc["latitude"]), float(loc["longitude"]), str(cur.get("timezone", "Asia/Shanghai"))
                        )
                        for idx in scfg.get("indices", []):
                            if idx.get("id") == "weather":
                                idx["url"] = new_url
                        write_json(root / "config/sources.json", scfg)
                    self._send_json({"ok": True, "edition": cur})
                    return

                if path == "/api/config/llm":
                    cur = load_llm_config(root)
                    if body.get("base_url"):
                        cur["base_url"] = str(body["base_url"]).strip().rstrip("/")
                    if body.get("usd_to_cny") is not None:
                        cur["usd_to_cny"] = float(body["usd_to_cny"])
                    if isinstance(body.get("models"), dict):
                        models = dict(cur.get("models") or {})
                        for role, rcfg in body["models"].items():
                            if isinstance(rcfg, dict):
                                models[role] = {**(models.get(role) or {}), **rcfg}
                        cur["models"] = models
                    write_json(root / "config/llm.json", cur)
                    if body.get("api_key"):
                        save_llm_api_key_dpapi(str(body["api_key"]), str(cur.get("api_key_dpapi_file", "llm_api_key.dpapi")))
                    self._send_json({"ok": True})
                    return

                if path == "/api/test/llm":
                    client = LLMClient(root=root)
                    resp = client.ask_json(
                        day=now().date().isoformat(),
                        stage="console_ping",
                        role="fast",
                        system_prompt="你是连通性测试助手，只输出合法JSON。",
                        user_instructions='请返回 {"ok":true,"echo":"connected"}',
                        data={"ping": True},
                        max_tokens=64,
                    )
                    self._send_json(
                        {
                            "ok": True,
                            "model": resp.model,
                            "latency_ms": resp.latency_ms,
                            "tokens": resp.prompt_tokens + resp.completion_tokens,
                            "cost_usd": resp.cost_usd,
                        }
                    )
                    return

                if path == "/api/config/smtp":
                    cur = load_delivery_config(root)
                    smtp = dict(cur.get("smtp") or {})
                    delivery = dict(cur.get("delivery") or {})
                    alerts = dict(cur.get("alerts") or {})
                    for k in ("provider", "host", "port", "security", "sender_email", "username", "from_name", "recipient_emails"):
                        if k in body:
                            smtp[k] = int(body[k]) if k == "port" else body[k]
                    for k in ("test_mode", "recipient_mode", "subject_template"):
                        if k in body:
                            delivery[k] = body[k]
                    if "webhook_url" in body:
                        alerts["webhook_url"] = str(body["webhook_url"]).strip()
                    cur["smtp"] = smtp
                    cur["delivery"] = delivery
                    cur["alerts"] = alerts
                    write_json(root / "config/delivery.json", cur)
                    if body.get("auth_code"):
                        save_smtp_code_dpapi(smtp, str(body["auth_code"]), root=root)
                    self._send_json({"ok": True})
                    return

                if path == "/api/test/smtp":
                    dcfg = load_delivery_config(root)
                    smtp = dcfg.get("smtp") or {}
                    code = str(body.get("auth_code") or "").strip() or load_qq_smtp_code(smtp)
                    target = str(body.get("target_email") or smtp.get("sender_email") or "").strip()
                    res = send_smtp_probe(smtp, code, target)
                    self._send_json({"ok": res["status"] == "accepted", **res})
                    return

                if path == "/api/config/sources":
                    scfg = load_sources_config(root)
                    action = str(body.get("action") or "save")
                    indices = list(scfg.get("indices") or [])
                    allowed = set(scfg.get("allowed_hosts") or [])

                    if action == "add":
                        url = str(body.get("url") or "").strip()
                        parsed = urllib.parse.urlsplit(url)
                        if parsed.scheme != "https" or not parsed.hostname or (parsed.port and parsed.port != 443):
                            raise Failure("source_must_be_https_443")
                        sid = re.sub(r"[^a-z0-9_-]", "", str(body.get("id") or "").lower())
                        if not sid:
                            sid = "src_" + digest(url)[:8]
                        if any(x["id"] == sid for x in indices):
                            raise Failure("duplicate_source_id")
                        tags = [str(t).strip() for t in (body.get("tags") or []) if str(t).strip()]
                        if not tags:
                            raise Failure("source_tags_required")
                        indices.append(
                            {
                                "id": sid,
                                "tags": tags,
                                "primary_identity": str(body.get("primary_identity") or parsed.hostname).strip(),
                                "publisher_timezone": str(body.get("publisher_timezone") or "+08:00").strip(),
                                "url": url,
                                "enabled": True,
                            }
                        )
                        allowed.add(parsed.hostname)
                    elif action == "toggle":
                        sid = str(body.get("id") or "")
                        enabled = bool(body.get("enabled", True))
                        for x in indices:
                            if x["id"] == sid:
                                x["enabled"] = enabled
                    elif action == "update":
                        sid = str(body.get("id") or "")
                        for x in indices:
                            if x["id"] == sid:
                                if "tags" in body and isinstance(body["tags"], list):
                                    x["tags"] = body["tags"]
                                if "primary_identity" in body:
                                    x["primary_identity"] = str(body["primary_identity"]).strip()
                                if "enabled" in body:
                                    x["enabled"] = bool(body["enabled"])
                    elif action == "delete":
                        sid = str(body.get("id") or "")
                        if sid == "weather":
                            raise Failure("cannot_delete_weather_source")
                        indices = [x for x in indices if x["id"] != sid]

                    scfg["indices"] = indices
                    scfg["allowed_hosts"] = sorted(allowed)
                    write_json(root / "config/sources.json", scfg)
                    self._send_json({"ok": True, "count": len(indices)})
                    return

                if path == "/api/sources/probe-one":
                    sid = str(body.get("id") or "")
                    scfg = load_sources_config(root)
                    entry = next((x for x in scfg.get("indices", []) if x["id"] == sid), None)
                    if not entry:
                        raise Failure("source_not_found")
                    day = now().date().isoformat()
                    col = Collector(root)
                    from ..collectors.fetch import fetch_jobs

                    job = {**entry, "kind": "index"}
                    rec = col._enrich_records(fetch_jobs([job], day, scfg, root), [job], day)[0]
                    cands = col.discover_candidates({sid: rec}, day) if rec.get("status") == "ok" else []
                    self._send_json(
                        {
                            "ok": rec.get("status") == "ok",
                            "status": rec.get("status"),
                            "http_status": rec.get("http_status"),
                            "error_code": rec.get("error_code"),
                            "elapsed_seconds": rec.get("elapsed_seconds"),
                            "candidate_count": len(cands),
                            "sample_titles": [c["title"] for c in cands[:4]],
                        }
                    )
                    return

                if path == "/api/prompt":
                    content = str(body.get("content") or "")
                    if len(content.strip()) < 30:
                        raise Failure("prompt_too_short")
                    atomic(root / "prompts/cctv_editorial_prompt.md", content.rstrip() + "\n")
                    self._send_json({"ok": True})
                    return

                if path == "/api/config/schedule":
                    cur = load_delivery_config(root)
                    sched = normalize_schedule({**(cur.get("schedule") or {}), **body})
                    cur["schedule"] = sched
                    write_json(root / "config/delivery.json", cur)
                    win_sync = None
                    if body.get("sync_windows"):
                        win_sync = sync_windows_scheduled_task(root, sched)
                    self._send_json(
                        {
                            "ok": True,
                            "schedule": compute_next_run(sched),
                            "windows_sync": win_sync,
                        }
                    )
                    return

                if path == "/api/config/domains":
                    cur = load_edition_config(root)
                    domains = [dict(d) for d in (cur.get("domains") or DEFAULT_DOMAINS)]
                    action = str(body.get("action") or "update")
                    if action == "add":
                        did = re.sub(r"[^a-z0-9_-]", "", str(body.get("id") or "").strip().lower())
                        if len(did) < 2 or len(did) > 24:
                            raise Failure("invalid_domain_id")
                        if any(str(d.get("id")) == did for d in domains):
                            raise Failure("duplicate_domain_id")
                        name_zh = str(body.get("name_zh") or did).strip()
                        name_en = str(body.get("name_en") or name_zh).strip()
                        tier = str(body.get("tier") or "supplement").strip().lower()
                        if tier not in ("core", "supplement"):
                            tier = "supplement"
                        accent = str(body.get("accent") or "#1d6664").strip()
                        if not re.fullmatch(r"#[0-9a-fA-F]{6}", accent):
                            accent = "#1d6664"
                        min_items = max(0, min(10, int(body.get("min_items", 1))))
                        domains.append(
                            {
                                "id": did,
                                "enabled": True,
                                "tier": tier,
                                "min_items": min_items,
                                "accent": accent,
                                "tint": str(body.get("tint") or "#edf4f4"),
                                "names": {
                                    "zh-CN": name_zh,
                                    "zh-TW": name_zh,
                                    "en": name_en,
                                    "zh-en": f"{name_zh} / {name_en}" if name_en != name_zh else name_zh,
                                },
                            }
                        )
                    elif action == "toggle":
                        did = str(body.get("id") or "").strip().lower()
                        enabled = bool(body.get("enabled", True))
                        for d in domains:
                            if str(d.get("id")) == did:
                                d["enabled"] = enabled
                        if body.get("sync_sources", True):
                            scfg = load_sources_config(root)
                            changed_src = False
                            for s in scfg.get("indices") or []:
                                s_tags = [str(t) for t in (s.get("tags") or [])]
                                if s_tags == [did]:
                                    s["enabled"] = enabled
                                    changed_src = True
                            if changed_src:
                                write_json(root / "config/sources.json", scfg)
                    elif action == "update":
                        did = str(body.get("id") or "").strip().lower()
                        for d in domains:
                            if str(d.get("id")) == did:
                                if "enabled" in body:
                                    d["enabled"] = bool(body["enabled"])
                                if body.get("tier") in ("core", "supplement"):
                                    d["tier"] = body["tier"]
                                if "min_items" in body:
                                    d["min_items"] = max(0, min(10, int(body["min_items"])))
                                if isinstance(body.get("accent"), str) and re.fullmatch(r"#[0-9a-fA-F]{6}", body["accent"].strip()):
                                    d["accent"] = body["accent"].strip()
                                names = dict(d.get("names") or {})
                                if body.get("name_zh"):
                                    names["zh-CN"] = str(body["name_zh"]).strip()
                                if body.get("name_en"):
                                    names["en"] = str(body["name_en"]).strip()
                                d["names"] = names
                    elif action == "delete":
                        did = str(body.get("id") or "").strip().lower()
                        if len(domains) <= 1:
                            raise Failure("cannot_delete_last_domain")
                        domains = [d for d in domains if str(d.get("id")) != did]

                    cur["domains"] = domains
                    cur["sections"] = {
                        str(d["id"]): max(0, int(d.get("min_items", 1)))
                        for d in domains
                        if d.get("enabled", True)
                    }
                    cur["section_headings"] = {
                        str(d["id"]): localized_domain_name(d, "zh-CN")
                        for d in domains
                    }
                    write_json(root / "config/edition.json", cur)
                    self._send_json({"ok": True, "domains": domains})
                    return

                if path == "/api/todo":
                    em = str(body.get("email") or "").strip() or None
                    content = str(body.get("content") or "")
                    p = todo_file_for_recipient(em, root=root)
                    atomic(p, content.rstrip() + "\n")
                    self._send_json({"ok": True, "email": em or ""})
                    return

                if path == "/api/todo/items":
                    day = str(body.get("date") or now().date().isoformat())
                    em = str(body.get("email") or "").strip() or None
                    items = list(body.get("items") or [])
                    updated_md = save_todo_items_for_day(day, items, root=root, recipient_email=em)
                    self._send_json(
                        {
                            "ok": True,
                            "date": day,
                            "email": em or "",
                            "items": parse_todo_items_for_day(updated_md, day),
                            "raw": updated_md,
                        }
                    )
                    return

                if path == "/api/subscribers/profile":
                    em = str(body.get("email") or "").strip().lower()
                    raw_prof = body.get("profile") if isinstance(body.get("profile"), dict) else {}
                    policy = requirements_for_day(now().date().isoformat(), root)
                    norm_prof = normalize_recipient_profile(raw_prof, policy, subscriber_name=str(body.get("name") or ""))
                    with Store(root) as store:
                        row = store.update_subscriber_profile(
                            em,
                            norm_prof,
                            name=body.get("name") if "name" in body else None,
                            tier=body.get("tier") if "tier" in body else None,
                            status=body.get("status") if "status" in body else None,
                            edition=body.get("edition") if "edition" in body else None,
                        )
                    self._send_json({"ok": True, "subscriber": row})
                    return

                if path == "/api/subscribers":
                    with Store(root) as store:
                        row = store.upsert_subscriber(
                            str(body.get("email") or ""),
                            name=str(body.get("name") or ""),
                            tier=str(body.get("tier") or "free"),
                            status=str(body.get("status") or "active"),
                            edition=str(body.get("edition") or "commercial"),
                        )
                    self._send_json({"ok": True, "subscriber": row})
                    return

                if path == "/api/subscribers/import":
                    with Store(root) as store:
                        stats = store.import_subscribers_csv(
                            str(body.get("csv") or ""),
                            default_edition=str(body.get("edition") or "commercial"),
                        )
                    self._send_json({"ok": True, **stats})
                    return

                if path == "/api/jobs/start":
                    kind = str(body.get("kind") or "")
                    snap = jobs.start(kind, body)
                    self._send_json(snap)
                    return

                self.send_error(HTTPStatus.NOT_FOUND)
            except Exception as exc:
                self._send_json({"error": safe_error(exc)}, status=400)

        def do_DELETE(self) -> None:  # noqa: N802
            if not self._check_local_origin():
                self._send_json({"error": "forbidden_cross_origin"}, status=403)
                return
            parsed = urllib.parse.urlsplit(self.path)
            query = urllib.parse.parse_qs(parsed.query)
            try:
                if parsed.path == "/api/subscribers":
                    em = (query.get("email") or [""])[0]
                    with Store(root) as store:
                        removed = store.delete_subscriber(em)
                    self._send_json({"ok": removed})
                    return
                self.send_error(HTTPStatus.NOT_FOUND)
            except Exception as exc:
                self._send_json({"error": safe_error(exc)}, status=400)

    return ConsoleHandler


class _ConsoleHTTPServer(ThreadingHTTPServer):
    allow_reuse_address = True
    scheduler: ConsoleHeartbeatScheduler | None = None

    def server_close(self) -> None:
        if self.scheduler is not None:
            try:
                self.scheduler.stop()
            except Exception:
                pass
        super().server_close()


def create_console_server(
    *,
    host: str = "127.0.0.1",
    port: int = 8765,
    root: Path = ROOT,
    enable_scheduler: bool = True,
) -> tuple[ThreadingHTTPServer, JobManager]:
    if host not in ("127.0.0.1", "localhost"):
        raise Failure("console_loopback_only")
    jobs = JobManager(root)
    server = _ConsoleHTTPServer((host, port), _make_handler(Path(root), jobs))
    if enable_scheduler:
        sched = ConsoleHeartbeatScheduler(Path(root), jobs)
        server.scheduler = sched
        sched.start()
    return server, jobs


def run_console(
    *,
    port: int = 8765,
    open_browser: bool = True,
    root: Path = ROOT,
) -> int:
    server, _jobs = create_console_server(host="127.0.0.1", port=port, root=root)
    actual_port = server.server_address[1]
    url = f"http://127.0.0.1:{actual_port}"
    print(f"Daily Briefing Console running at {url} (loopback only, press Ctrl+C to stop)")
    if open_browser:
        threading.Timer(0.6, lambda: webbrowser.open(url)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nConsole stopped.")
    finally:
        server.server_close()
    return 0
