from __future__ import annotations

import json
import re
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from ..core.runtime import Failure, ROOT, digest, now, requirements_for_day
from ..rendering.markdown import render_markdown


def _quote_in_text(quote: str, text: str) -> bool:
    q = quote.strip()
    if len(q) < 12:
        return False
    if q in text:
        return True
    norm_q = re.sub(r"\s+", " ", q)
    if len(norm_q) < 12:
        return False
    return norm_q in re.sub(r"\s+", " ", text)


def parse_time(value: str) -> datetime:
    dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if dt.tzinfo is None:
        raise Failure("timestamp_missing_timezone")
    return dt


def validate_issue(
    document: dict[str, Any],
    sources: dict[str, dict[str, Any]],
    coverage: dict[str, Any],
    day: str,
    root: Path = ROOT,
    at: datetime | None = None,
    review: dict[str, Any] | None = None,
    policy_override: dict[str, Any] | None = None,
) -> tuple[list[str], dict[str, Any]]:
    """
    Deterministic zero-LLM hard gate enforcing all evidence, freshness, quota,
    word-count, weather, URL allowlist, and anti-hallucination invariants.
    """
    current = at or now()
    errors: list[str] = []
    policy = policy_override or requirements_for_day(day, root)
    sections = policy["sections"]
    personal_cfg = policy.get("personal_overlay") or {}
    personal_enabled = bool(personal_cfg.get("enabled", True))

    def need(ok: bool, reason: str) -> None:
        if not ok:
            errors.append(reason)

    need(document.get("date") == day, "issue_date_mismatch")
    need(document.get("status") == "complete", "incomplete_editorial_status")

    items = document.get("news", [])
    need(
        policy["news_min"] <= len(items) <= policy["news_max"],
        f"news_count_{policy['news_min']}_to_{policy['news_max']}",
    )
    top_three = document.get("top_three", [])
    need_top = min(3, len(items)) if policy.get("manual_curated") else 3
    need(len(top_three) == need_top, "top_three_missing")
    need(
        all(isinstance(x, int) and 1 <= x <= len(items) for x in top_three),
        "invalid_top_three",
    )
    need(len(set(top_three)) == need_top, "duplicate_top_three")

    counts = {k: 0 for k in sections}
    seen_keys: set[str] = set()
    used_sids: set[str] = set()

    def check_evidence(ev: dict[str, Any], claim_id: str) -> tuple[dict[str, Any], str]:
        sid = ev.get("source_id")
        src = sources.get(sid, {})
        need(src.get("status") == "ok", f"{claim_id}_source_unavailable")
        need(src.get("kind") == "article", f"{claim_id}_needs_original_article")
        need(bool(src.get("primary_identity")), f"{claim_id}_primary_identity_missing")
        if src.get("kind") == "article":
            need(src.get("primary_verified") is True, f"{claim_id}_primary_identity_not_verified")
        text = ""
        try:
            p = (Path(root) / src["text_path"]).resolve()
            p.relative_to((Path(root) / "cache").resolve())
            text = p.read_text(encoding="utf-8")
            need(digest(text) == src["text_sha256"], f"{claim_id}_source_hash_changed")
            fetched = parse_time(src["fetched_at"])
            need(
                fetched.date().isoformat() == day and fetched <= current + timedelta(minutes=2),
                f"{claim_id}_source_not_fetched_today",
            )
        except (KeyError, OSError, ValueError, Failure):
            need(False, f"{claim_id}_source_cache_missing")

        quote = str(ev.get("quote", ""))
        need(_quote_in_text(quote, text), f"{claim_id}_quote_not_in_original")
        if sid:
            used_sids.add(str(sid))
        return src, text

    for idx, item in enumerate(items, 1):
        key = str(item.get("event_key", "")).strip()
        need(bool(key) and key not in seen_keys, f"n{idx}_duplicate_or_missing_event_key")
        if key:
            seen_keys.add(key)

        tags = item.get("tags") or []
        need(bool(tags) and set(tags) <= set(sections), f"n{idx}_invalid_news_tags")
        primary_tag = tags[0] if tags else None
        if primary_tag in counts:
            counts[primary_tag] += 1

        need(
            item.get("evidence_label") in ("已确认", "官方原文", "作者自述", "高赞观点"),
            f"n{idx}_unverified_news_label",
        )
        need(
            bool(item.get("headline")) and bool(item.get("importance")) and bool(item.get("watch")),
            f"n{idx}_missing_news_fields",
        )

        facts = item.get("facts") or []
        need(2 <= len(facts) <= 4, f"n{idx}_facts_count")
        for j, fact in enumerate(facts):
            need(bool(fact.get("text")) and bool(fact.get("evidence")), f"n{idx}f{j}_fact_without_evidence")
            for ev in fact.get("evidence") or []:
                check_evidence(ev, f"n{idx}f{j}")

        src, _text = check_evidence(item.get("time_evidence") or {}, f"n{idx}date")
        try:
            pub_text = str(item["published_at"])
            if re.fullmatch(r"\d{4}-\d{2}-\d{2}", pub_text):
                offset = src.get("publisher_timezone")
                if offset:
                    pub_start = parse_time(f"{pub_text}T00:00:00{offset}")
                    pub_end = pub_start + timedelta(days=1)
                else:
                    pub_start = parse_time(f"{pub_text}T00:00:00+14:00")
                    pub_end = parse_time(f"{pub_text}T00:00:00-12:00") + timedelta(days=1)
                youngest = max(0.0, (current - pub_end).total_seconds() / 3600.0)
                oldest = (current - pub_start).total_seconds() / 3600.0
                need(youngest <= 72.0 and oldest >= 0.0, f"n{idx}_publication_outside_72h")
                age_hours = youngest
                if oldest > 24.0 and youngest <= 24.0:
                    need(bool(item.get("publication_time_note")), f"n{idx}_date_precision_note_missing")
            else:
                published = parse_time(pub_text)
                age_hours = (current - published).total_seconds() / 3600.0
                need(0.0 <= age_hours <= 72.0, f"n{idx}_publication_outside_72h")
            need(
                age_hours <= 24.0 or (bool(item.get("ongoing_reason")) and item.get("ongoing") is True),
                f"n{idx}_older_news_needs_ongoing_label",
            )
            need(
                item.get("published_at") == src.get("published_at") and src.get("date_verified") is True,
                f"n{idx}_article_date_not_verified",
            )
        except (KeyError, ValueError, Failure):
            need(False, f"n{idx}_invalid_publication_time")

        if "sharing" in tags:
            need(bool(item.get("high_signal_reason")), f"n{idx}_sharing_signal_missing")

    # Section search coverage & evidence-backed empty-section exceptions.
    cov_sections = coverage.get("sections") or {}
    manual_curated = bool(policy.get("manual_curated", False))
    for tag, minimum in sections.items():
        sec = cov_sections.get(tag) or {}
        if manual_curated and counts[tag] == 0:
            continue
        need(sec.get("search_status") == "complete", f"search_incomplete_{tag}")
        checks = sec.get("successful_search_ids") or []
        need(
            len(checks) > 0
            and all(
                sources.get(s, {}).get("status") == "ok" and sources.get(s, {}).get("kind") == "index"
                for s in checks
            ),
            f"search_evidence_missing_{tag}",
        )
        for sid in checks:
            s = sources.get(sid, {})
            need(tag in s.get("tags", []), f"search_category_mismatch_{tag}")
            try:
                need(parse_time(s["fetched_at"]).date().isoformat() == day, f"search_not_today_{tag}")
            except (KeyError, ValueError, Failure):
                need(False, f"search_timestamp_missing_{tag}")

        if counts[tag] < minimum and not manual_curated:
            valid_exc = (
                (counts[tag] == 0 and sec.get("exception") == "no_qualified_progress")
                or (0 < counts[tag] < minimum and sec.get("exception") == "partial_qualified_progress")
            )
            need(
                valid_exc and bool(sec.get("rejections")),
                f"coverage_minimum_{tag}",
            )
            need(not sec.get("unresolved_access_failures"), f"access_failure_is_not_no_news_{tag}")
            need(sec.get("exception_reviewed") is True, f"empty_section_needs_review_{tag}")
            reviewed_ids: set[str] = set()
            for rej in sec.get("rejections") or []:
                sid = rej.get("source_id")
                src = sources.get(sid, {})
                need(src.get("status") == "ok" and bool(rej.get("reason")), f"empty_rejection_needs_original_{tag}")
                try:
                    original = (Path(root) / src["text_path"]).read_text(encoding="utf-8")
                    need(
                        _quote_in_text(str(rej.get("quote", "")), original),
                        f"empty_rejection_quote_{tag}",
                    )
                except (KeyError, OSError):
                    need(False, f"empty_rejection_cache_{tag}")
                if sid in checks:
                    reviewed_ids.add(str(sid))
            need(set(checks) <= reviewed_ids, f"empty_search_not_fully_reviewed_{tag}")

    # Weather gate (when personal overlay weather is active).
    if personal_enabled and personal_cfg.get("enable_weather", True):
        weather = document.get("weather") or {}
        loc_cfg = personal_cfg.get("location") or {}
        expected_label = loc_cfg.get("label", "北京市区")
        need(weather.get("location_label") == expected_label, "weather_location")
        need(
            weather.get("mode") in ("city_reference", "custom_location"),
            "weather_location_mode",
        )
        need(
            all(k in weather for k in ("morning", "evening", "summary", "queried_at", "valid_date", "source_ids")),
            "weather_incomplete",
        )
        need(weather.get("valid_date") == day, "stale_weather")
        for sid in weather.get("source_ids") or []:
            s = sources.get(sid, {})
            need(s.get("status") == "ok" and "weather" in s.get("tags", []), "weather_source_unavailable")
            try:
                need(parse_time(s["fetched_at"]).date().isoformat() == day, "weather_not_today")
            except (KeyError, ValueError, Failure):
                need(False, "weather_timestamp_missing")
        if weather.get("status") == "unavailable":
            need("本次未能取得可靠的实时天气" in weather.get("summary", ""), "weather_failure_disclosure")
            need(
                not re.search(r"\d+\s*(?:℃|%|级)", json.dumps(weather, ensure_ascii=False)),
                "invented_weather_numbers",
            )
        else:
            need(bool(weather.get("source_ids")), "weather_no_source")
            need(bool(weather.get("evidence")), "weather_evidence_missing")
            for ev in weather.get("evidence") or []:
                src = sources.get(ev.get("source_id"), {})
                try:
                    original = (Path(root) / src["text_path"]).read_text(encoding="utf-8")
                    need(
                        len(str(ev.get("quote", ""))) >= 12 and ev["quote"] in original,
                        "weather_quote_not_in_original",
                    )
                except (KeyError, OSError):
                    need(False, "weather_cache_missing")

    # Render & inspect final body metrics, salutation, placeholders, and URL allowlist.
    text = render_markdown(document, sources, coverage, policy=policy)
    body = text.split("## 来源清单")[0]
    body_no_urls = re.sub(r"https?://\S+", "", body)
    body_chars = len(re.sub(r"\s+", "", body_no_urls))
    if policy.get("flexible_pool_capacity"):
        # Multi-domain pool mode: verify per-item substance instead of capping total pool at 8,750 chars.
        min_expected = max(3000, len(items) * 420)
        max_expected = max(policy["body_chars_max"], len(items) * 900 + 2200)
        need(
            min_expected <= body_chars <= max_expected,
            f"body_capacity_{min_expected}_to_{max_expected}_got_{body_chars}",
        )
    else:
        need(
            policy["body_chars_min"] <= body_chars <= policy["body_chars_max"],
            f"body_capacity_{policy['body_chars_min']}_to_{policy['body_chars_max']}_got_{body_chars}",
        )

    if personal_enabled and personal_cfg.get("salutation"):
        sal = str(personal_cfg["salutation"])
        smin = int(personal_cfg.get("salutation_min", 2))
        smax = int(personal_cfg.get("salutation_max", 4))
        need(smin <= text.count(sal) <= smax, f"salutation_count_{text.count(sal)}")

    need(
        not re.search(r"占位|待补充|检索失败底稿|TODO|TBD|Lorem ipsum|作为.?AI", text, re.I),
        "placeholder_or_failure_draft",
    )
    need(not re.search(r"```|<script|javascript:", text, re.I), "unsafe_or_internal_output")
    # Block UTF-8-as-Latin-1 mojibake (e.g. "ä¸»äººï¼Œ" / "ã€‚") from ever passing the gate.
    need(
        not re.search(r"(?:[\u00c3-\u00ef][\u0080-\u00bf]{1,2}){3,}|ï¼Œ|ã€‚|â€œ|â€\x9d", text),
        "mojibake_detected_in_report",
    )

    used_urls = set(re.findall(r"https?://[^\s)\]]+", text))
    approved_urls = {s.get("url") for s in sources.values() if s.get("status") == "ok" and s.get("url")}
    need(used_urls <= approved_urls, "unvisited_external_url_in_report")

    if review is not None and review.get("mode") in ("spot", "full"):
        need(
            review.get("document_sha256") == digest(json.dumps(document, ensure_ascii=False, sort_keys=True)),
            "review_hash_mismatch",
        )
        need(
            review.get("all_key_facts_supported") is True and review.get("no_unverified_claims") is True,
            "semantic_verification_failed",
        )
        need(not review.get("issues"), "review_has_issues")

    metrics = {
        "news_count": len(items),
        "body_chars": body_chars,
        "section_counts": counts,
        "source_ids": sorted(used_sids),
        "reading_minutes_target": policy["reading_minutes"],
        "policy_effective_from": policy["effective_from"],
    }
    return sorted(set(errors)), metrics
