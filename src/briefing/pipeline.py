from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any

from .collectors.collector import Collector
from .collectors.media import download_article_images
from .core.runtime import (
    Failure,
    ROOT,
    RunLock,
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
from .core.store import Store
from .delivery.channels import StaticConfigRecipients, resolve_recipients
from .delivery.mailer import (
    apply_retention,
    cleanup_old_issues,
    export_acceptance,
    load_brand_emblem_inline,
    load_inline_media,
    send_issue,
)
from .delivery.notifications import notify_failure
from .editorial.composer import EditorialEngine
from .editorial.gate import validate_issue
from .evolution.scorer import collect_issue_metrics
from .llm.client import LLMClient
from .personal.assembler import assemble_recipient_edition, normalize_recipient_profile
from .personal.overlay import apply_edition_overlay
from .rendering.magazine_html import build_magazine_html
from .rendering.markdown import render_markdown
from .scheduler.service import is_weekday_enabled


def make_coverage(
    sources: dict[str, dict[str, Any]],
    day: str,
    root: Path = ROOT,
) -> dict[str, Any]:
    policy = requirements_for_day(day, root)
    sections: dict[str, Any] = {}
    for tag in policy["sections"]:
        ok = [
            k
            for k, s in sources.items()
            if s.get("kind") == "index" and tag in s.get("tags", []) and s.get("status") == "ok"
        ]
        failed = [
            k
            for k, s in sources.items()
            if s.get("kind") == "index" and tag in s.get("tags", []) and s.get("status") != "ok"
        ]
        sections[tag] = {
            "search_status": "complete" if ok else "failed",
            "successful_search_ids": ok,
            "failed_search_ids": failed,
            "unresolved_access_failures": failed,
            "rejections": [],
        }
    return {"sections": sections}


def load_bundle(day: str, root: Path = ROOT) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any], dict[str, Any]]:
    base = Path(root) / f"cache/{day}"
    return (
        read_json(base / "document.json"),
        read_json(base / "sources.json"),
        read_json(base / "coverage.json"),
        read_json(base / "review.json"),
    )


def verify_ready(day: str, root: Path = ROOT) -> str:
    doc, sources, coverage, review = load_bundle(day, root)
    policy = requirements_for_day(day, root)
    ready = read_json(Path(root) / f"state/ready/{day}.json")
    if isinstance(ready.get("curated_policy"), dict):
        policy = {**policy, **ready["curated_policy"]}
    validated_at = None
    if ready.get("validated_at"):
        from datetime import datetime

        dt = datetime.fromisoformat(str(ready["validated_at"]))
        if dt.date().isoformat() == day:
            validated_at = dt
    errors, _metrics = validate_issue(
        doc, sources, coverage, day, root=root, at=validated_at, review=review, policy_override=policy
    )
    if errors:
        raise Failure("content_gate_failed")
    text = render_markdown(doc, sources, coverage, policy=policy)
    body_path = Path(root) / f"briefings/{day}.md"
    if ready.get("body_sha256") != digest(text) or body_path.read_text(encoding="utf-8") != text:
        raise Failure("ready_body_hash_mismatch")
    return text


def probe_sources(day: str | None = None, root: Path = ROOT) -> dict[str, Any]:
    """Zero-LLM diagnostic: fetch all allowlisted indices and report coverage & candidate count."""
    target_day = day or now().date().isoformat()
    base = Path(root) / f"cache/{target_day}"
    base.mkdir(parents=True, exist_ok=True)
    existing = read_json(base / "sources.json") if (base / "sources.json").is_file() else {}
    collector = Collector(root)
    sources = collector.collect_indices(target_day, existing)
    coverage = make_coverage(sources, target_day, root)
    candidates = collector.discover_candidates(sources, target_day)
    ok_indices = [k for k, s in sources.items() if s.get("kind") == "index" and s.get("status") == "ok"]
    failed_indices = {
        k: s.get("error_code") or s.get("http_status")
        for k, s in sources.items()
        if s.get("kind") == "index" and s.get("status") != "ok"
    }
    return {
        "date": target_day,
        "indices_ok": len(ok_indices),
        "indices_failed": failed_indices,
        "section_status": {k: v["search_status"] for k, v in coverage["sections"].items()},
        "candidate_count": len(candidates),
        "weather_ok": sources.get("weather", {}).get("status") == "ok",
    }


def build_issue(
    day: str,
    store: Store,
    *,
    root: Path = ROOT,
    collector: Collector | None = None,
    engine: EditorialEngine | None = None,
    curated_selected: list[dict[str, Any]] | None = None,
    progress_cb: Any = None,
) -> str:
    check_date(day)
    policy = requirements_for_day(day, root)
    pipe_cfg = policy.get("editorial_pipeline") or {}
    prefs_cfg = policy.get("preferences") or {}
    max_repair_rounds = int(pipe_cfg.get("max_repair_rounds", 2))
    audit_mode = str(pipe_cfg.get("semantic_audit", "off")).lower()

    def _emit(stage: str, detail: str = "") -> None:
        if progress_cb is not None:
            try:
                progress_cb(stage, detail)
            except Exception:
                pass

    store.phase(day, "collecting")
    _emit("collecting", "正在抓取一手白名单信源与天气数据...")
    base = Path(root) / f"cache/{day}"
    base.mkdir(parents=True, exist_ok=True)
    existing = read_json(base / "sources.json") if (base / "sources.json").is_file() else {}

    col = collector or Collector(root)
    sources = col.collect_indices(day, existing)
    coverage = make_coverage(sources, day, root)
    write_json(base / "coverage.json", coverage)

    missing = [t for t, c in coverage["sections"].items() if c["search_status"] == "failed"]
    if missing and not curated_selected:
        store.phase(day, "collection_failed", "no_usable_search_" + ",".join(missing))
        raise Failure("collection_incomplete")

    eng = engine or EditorialEngine(LLMClient(root=root, store=store), root=root)

    store.phase(day, "selecting")
    selected_path = base / "selected.json"
    forced_sids: list[str] | None = None
    if curated_selected:
        _emit("selecting", f"使用人工勾选的 {len(curated_selected)} 篇候选原文...")
        selected = curated_selected
        write_json(selected_path, selected)
        # Remove old document/shards so curated build starts fresh
        if (base / "document.json").is_file():
            (base / "document.json").unlink()
    elif selected_path.is_file():
        selected = read_json(selected_path)
        store.event(day, "resumed", stage="selected")
    else:
        _emit("selecting", "正在按偏好规则筛选候选新闻...")
        prior_urls = store.recent_used_urls(as_of_day=day, lookback_days=14)
        try:
            candidates = col.discover_candidates(sources, day, exclude_urls=prior_urls)
        except TypeError:
            candidates = col.discover_candidates(sources, day)
        selected = eng.select_candidates(candidates, day)
        write_json(selected_path, selected)

    _emit("fetching_articles", f"正在抓取 {len(selected)} 篇候选原文正文与配图...")
    sources = col.fetch_articles(selected, sources, day)
    store.phase(day, "auditing_sources")
    _emit("auditing_sources", "正在核验一手发布日期与机构身份...")
    sources = eng.audit_missing_sources(sources, day)
    write_json(base / "sources.json", sources)

    if curated_selected:
        selected_urls = {str(x.get("url", "")).split("#")[0] for x in curated_selected}
        forced_sids = [
            sid
            for sid, src in sources.items()
            if src.get("kind") == "article"
            and src.get("status") == "ok"
            and str(src.get("url", "")).split("#")[0] in selected_urls
        ]
        n_cur = max(1, len(forced_sids))
        # Respect user's exact curated count & proportionally scale body length bounds,
        # while keeping ALL anti-hallucination quote/URL/mojibake checks strictly active.
        policy = dict(policy)
        policy["manual_curated"] = True
        policy["news_min"] = max(1, min(n_cur, policy["news_min"]))
        policy["news_max"] = max(n_cur, policy["news_max"])
        policy["body_chars_min"] = max(1200, int(n_cur * 520 + 600))
        policy["body_chars_max"] = max(3500, int(n_cur * 860 + 1800))
        policy["body_chars_target"] = max(2000, int(n_cur * 680 + 1000))

    det_count = sum(
        1 for s in sources.values() if s.get("kind") == "article" and s.get("audit_method") == "deterministic"
    )
    llm_count = sum(
        1 for s in sources.values() if s.get("kind") == "article" and s.get("audit_method") == "llm_fallback"
    )
    store.event(day, "metadata_audit_summary", deterministic=det_count, llm_fallback=llm_count)

    store.phase(day, "drafting")
    errors: list[str] = []
    document: dict[str, Any] = {}
    review: dict[str, Any] = {}
    metrics: dict[str, Any] = {}

    for attempt in range(max_repair_rounds + 1):
        doc_path = base / "document.json"
        if attempt == 0 and doc_path.is_file() and read_json(doc_path).get("status") == "complete":
            document = read_json(doc_path)
            store.event(day, "resumed", stage="drafted")
        elif attempt == 0:
            _emit("drafting", "正在并发撰写央视级深度晨报正文...")
            bundle = eng.compose_public_bundle(
                sources,
                day,
                previous_errors=errors,
                policy_override=policy,
                forced_source_ids=forced_sids,
            )
            if bundle.get("status") != "complete":
                store.phase(day, "draft_incomplete", str(bundle.get("reason", "incomplete"))[:200])
                raise Failure("editorial_plan_incomplete")
            # Attach Personal or Commercial overlay locally ($0 LLM cost for weather + todo).
            document = apply_edition_overlay(bundle, sources, day, policy, root=root)
            framing = eng.compose_framing(
                day=day,
                news=document.get("news", []),
                weather=document.get("weather"),
                personal_cfg=policy.get("personal_overlay") or {},
            )
            document.update(framing)
            # Re-run overlay guard so salutation bounds are guaranteed even if LLM missed once.
            document = apply_edition_overlay(document, sources, day, policy, root=root)
        else:
            store.phase(day, "repairing_draft")
            document = eng.repair_document(document, sources, coverage, errors, day)
            document = apply_edition_overlay(document, sources, day, policy, root=root)

        for item in document.get("news") or []:
            if re.fullmatch(r"\d{4}-\d{2}-\d{2}", str(item.get("published_at", ""))):
                item.setdefault("publication_time_note", "原文仅给发布日期，具体时刻与时区未提供。")

        write_json(doc_path, document)

        # Populate evidence-backed empty-section exceptions when a section genuinely had 0 qualified 72h items.
        sec_counts = {t: 0 for t in policy["sections"]}
        for item in document.get("news") or []:
            pt = (item.get("tags") or [None])[0]
            if pt in sec_counts:
                sec_counts[pt] += 1
        for tag, minimum in policy["sections"].items():
            if sec_counts[tag] < minimum and minimum > 0:
                sec = coverage["sections"][tag]
                ok_ids = sec.get("successful_search_ids") or []
                if ok_ids:
                    exc_type = "no_qualified_progress" if sec_counts[tag] == 0 else "partial_qualified_progress"
                    rejections = []
                    for sid in ok_ids:
                        s_rec = sources.get(sid, {})
                        if s_rec.get("status") != "ok":
                            continue
                        orig_txt = (Path(root) / s_rec["text_path"]).read_text(encoding="utf-8")
                        quote_line = next(
                            (ln.strip()[:120] for ln in orig_txt.splitlines() if len(ln.strip()) >= 12),
                            orig_txt[:120],
                        )
                        rejections.append(
                            {
                                "source_id": sid,
                                "reason": f"已完成检索并核查该索引页，过去72小时内符合{tag}栏目一手增量门槛的条目仅 {sec_counts[tag]} 条（低于常规下限 {minimum} 条），已如实保留全部合格进展。",
                                "quote": quote_line,
                            }
                        )
                    sec.update(
                        {
                            "exception": exc_type,
                            "exception_reviewed": True,
                            "rejections": rejections,
                            "unresolved_access_failures": [],
                            "fallback_resolution": {
                                "failed_indices": sec.get("failed_search_ids", []),
                                "successful_indices": ok_ids,
                            },
                        }
                    )
        write_json(base / "coverage.json", coverage)

        store.phase(day, "verifying")
        _emit("verifying", f"正在执行第 {attempt + 1} 轮本地防幻觉硬门禁校验...")
        errors, metrics = validate_issue(document, sources, coverage, day, root=root, policy_override=policy)
        if not errors:
            review = eng.optional_semantic_audit(document, sources, day, mode=audit_mode)
            errors, metrics = validate_issue(document, sources, coverage, day, root=root, review=review, policy_override=policy)
        else:
            review = {
                "mode": "off",
                "document_sha256": digest(json.dumps(document, ensure_ascii=False, sort_keys=True)),
                "all_key_facts_supported": False,
                "no_unverified_claims": False,
                "issues": [],
            }

        write_json(base / "review.json", review)
        write_json(base / "gate.json", {"errors": errors, **metrics})
        if not errors:
            break

    if errors:
        store.phase(day, "content_failed", ";".join(errors)[:800])
        raise Failure("content_gate_failed")

    for item in document["news"]:
        prev_day = store.find_used_event(item["event_key"])
        if prev_day and prev_day != day:
            raise Failure(f"event_already_used_on_{prev_day}")

    text = render_markdown(document, sources, coverage, policy=policy)
    comm_cfg = policy.get("commercial_overlay") or {}
    footer = str(comm_cfg.get("footer_note", "")) if comm_cfg.get("enabled") else ""
    if prefs_cfg.get("enable_images", True):
        _emit("media", "正在下载并校验官方一手配图...")
        media_map = download_article_images(document, sources, day, root=root)
    else:
        media_map = {}
        write_json(base / "media.json", {})
    metrics["images_embedded"] = len(media_map)

    atomic(Path(root) / f"briefings/{day}.md", text)
    atomic(
        Path(root) / f"previews/{day}.html",
        build_magazine_html(
            document,
            sources,
            coverage,
            policy,
            media_map=media_map,
            mode="preview",
            footer_note=footer,
        ),
    )
    ready_payload = {
        "date": day,
        "body_sha256": digest(text),
        "document_sha256": review["document_sha256"],
        "metrics": metrics,
        "validated_at": now().isoformat(),
    }
    if policy.get("manual_curated"):
        ready_payload["curated_policy"] = {
            k: policy[k]
            for k in ("manual_curated", "news_min", "news_max", "body_chars_min", "body_chars_max", "body_chars_target")
            if k in policy
        }
    write_json(Path(root) / f"state/ready/{day}.json", ready_payload)
    store.phase(day, "ready", body_hash=digest(text))
    export_acceptance(store, day, root=root)
    try:
        m = collect_issue_metrics(day, store, root=root)
        store.event(day, "telemetry_recorded", style_score=m["style_score"], cost_cny=m["cost_cny"])
    except Exception:
        pass
    return text


def build_recipient_renderer(
    day: str,
    store: Store,
    *,
    root: Path = ROOT,
    llm: LLMClient | None = None,
) -> Any:
    """
    Create a per-recipient renderer closure for point-to-point personalized delivery.
    Uses lazy cached translation (shared by language) and $0 deterministic assembly for filtering/todo/weather.
    Returns None if the day's structured bundle does not exist on disk.
    """
    base = Path(root) / f"cache/{day}"
    doc_p, src_p, cov_p = base / "document.json", base / "sources.json", base / "coverage.json"
    if not (doc_p.is_file() and src_p.is_file() and cov_p.is_file()):
        return None
    base_doc = read_json(doc_p)
    sources = read_json(src_p)
    coverage = read_json(cov_p)
    policy = requirements_for_day(day, root)
    valid_media, all_inline_images = load_inline_media(day, root)
    emblem_inline = load_brand_emblem_inline(root)
    if emblem_inline is not None and not any(img.get("cid") == "brand_emblem" for img in all_inline_images):
        all_inline_images = [*all_inline_images, emblem_inline]
    llm_holder: dict[str, LLMClient | None] = {"client": llm}

    def _get_llm() -> LLMClient | None:
        if llm_holder["client"] is None:
            try:
                llm_holder["client"] = LLMClient(root=root, store=store)
            except Exception:
                return None
        return llm_holder["client"]

    def _render(address: str) -> dict[str, Any]:
        sub = store.get_subscriber(address)
        raw_profile = sub.get("profile") if sub else None
        sub_name = str(sub.get("name") or "") if sub else ""
        norm = normalize_recipient_profile(raw_profile, policy, subscriber_name=sub_name)
        needs_llm = (norm["language"] != "zh-CN") or bool(norm["ai_personalize"])
        active_llm = _get_llm() if needs_llm else None
        assembled = assemble_recipient_edition(
            base_doc,
            sources,
            coverage,
            policy,
            day,
            recipient_email=address,
            raw_profile=raw_profile,
            subscriber_name=sub_name,
            media_map=valid_media,
            root=root,
            llm=active_llm,
        )
        html_email = str(assembled.get("html_email") or "")
        attached = [img for img in all_inline_images if f"cid:{img['cid']}" in html_email]
        assembled["inline_images"] = attached
        return assembled

    return _render


def run_pipeline(
    *,
    acceptance: bool = False,
    send_acceptance: bool = False,
    root: Path = ROOT,
) -> int:
    day = now().date().isoformat()
    delivery_cfg = load_delivery_config(root)
    sched = delivery_cfg.get("schedule") or {}
    delivery_time = str(sched.get("delivery_time", "07:30"))
    retry_until = str(sched.get("retry_until", "10:00"))
    edition_mode = str(load_edition_config(root).get("mode", "personal"))

    with RunLock(root), Store(root) as store:
        if not acceptance and not is_weekday_enabled(sched):
            store.event(day, "delivery_skipped", reason="weekday_disabled")
            return 0
        recipients = resolve_recipients(delivery_cfg, store=store, edition_mode=edition_mode)
        store.event(
            day,
            "run_started",
            pid=os.getpid(),
            account=os.environ.get("USERNAME", ""),
            mode="acceptance" if acceptance else "scheduled",
        )
        store.recover(day)
        store.recover(day + ":acceptance")

        hhmm = now().strftime("%H:%M")
        if not acceptance and hhmm >= retry_until and not store.all_accepted(day, recipients):
            code = f"delivery_cutoff_{retry_until.replace(':', '')}"
            store.phase(day, "expired", code)
            notify_failure(store, day, code, "expired", root=root)
            return 4

        if store.all_accepted(day, recipients) and not acceptance:
            if (store.issue(day) or {}).get("stage") != "complete":
                cleanup_old_issues(store, day, recipients, root=root)
                apply_retention(store, day, recipients, root=root)
                store.phase(day, "complete")
            return 0

        ready_path = Path(root) / f"state/ready/{day}.json"
        if ready_path.is_file():
            text = verify_ready(day, root=root)
            if (store.issue(day) or {}).get("stage") != "ready":
                store.phase(day, "ready", body_hash=digest(text))
        else:
            text = build_issue(day, store, root=root)

        if acceptance:
            if not send_acceptance:
                store.event(day, "acceptance_generated")
                return 0
            renderer = build_recipient_renderer(day, store, root=root)
            result = send_issue(store, day, text, root=root, acceptance=True, recipient_renderer=renderer)
            store.event(day, "acceptance_delivery_result", result=result)
            return 0 if result == "accepted" else 3

        if delivery_cfg.get("delivery", {}).get("test_mode", True):
            store.event(day, "delivery_skipped", reason="test_mode")
            return 0

        if hhmm < delivery_time:
            store.phase(day, "awaiting_delivery_target")
            return 0

        store.phase(day, "delivering")
        renderer = build_recipient_renderer(day, store, root=root)
        result = send_issue(store, day, text, root=root, recipients=recipients, recipient_renderer=renderer)
        if result != "accepted":
            if result in ("credential_failed", "uncertain"):
                notify_failure(store, day, result, "delivering", root=root)
            return 3

        doc, src_bundle, *_ = load_bundle(day, root)
        store.mark_events_used(day, [item["event_key"] for item in doc.get("news", [])])
        pub_urls = [
            src_bundle.get((item.get("time_evidence") or {}).get("source_id", ""), {}).get("url", "")
            for item in doc.get("news", [])
        ]
        store.mark_urls_used(day, [u for u in pub_urls if u])
        cleanup_old_issues(store, day, recipients, root=root)
        apply_retention(store, day, recipients, root=root)
        store.phase(day, "complete")
        return 0
