from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any

from ..collectors.fetch import fetch_jobs
from ..core.runtime import ROOT, digest, load_sources_config, read_json, write_json
from ..i18n.locales import DEFAULT_DOMAINS, localized_domain_name
from ..i18n.translator import translate_bundle_for_language
from ..llm.client import LLMClient
from ..rendering.magazine_html import build_magazine_html
from ..rendering.markdown import render_markdown
from .todo import load_local_todo
from .weather import build_open_meteo_url, weather_from_cache


def normalize_recipient_profile(
    raw_profile: dict[str, Any] | None,
    edition_policy: dict[str, Any],
    *,
    subscriber_name: str = "",
) -> dict[str, Any]:
    """Build a complete recipient profile inheriting sensible defaults from edition policy."""
    raw = raw_profile if isinstance(raw_profile, dict) else {}
    po = edition_policy.get("personal_overlay") or {}
    default_lang = str(edition_policy.get("default_language") or "zh-CN")
    default_sal = subscriber_name.strip() or str(po.get("salutation") or "")
    return {
        "salutation": str(raw.get("salutation") if raw.get("salutation") is not None else default_sal).strip(),
        "role": str(raw.get("role") or "").strip(),
        "language": str(raw.get("language") or default_lang).strip(),
        "domains": [str(d).strip() for d in (raw.get("domains") or []) if str(d).strip()],
        "boost_keywords": [str(k).strip() for k in (raw.get("boost_keywords") or []) if str(k).strip()],
        "block_keywords": [str(k).strip() for k in (raw.get("block_keywords") or []) if str(k).strip()],
        "reading_style": str(raw.get("reading_style") or "full").strip().lower(),
        "max_items": max(3, min(25, int(raw.get("max_items") or edition_policy.get("news_max", 14)))),
        "enable_todo": bool(raw.get("enable_todo", po.get("enabled", True) and po.get("enable_local_todo", True))),
        "enable_weather": bool(raw.get("enable_weather", po.get("enabled", True) and po.get("enable_weather", True))),
        "weather_location": raw.get("weather_location") if isinstance(raw.get("weather_location"), dict) else None,
        "personal_note": str(raw.get("personal_note") or "").strip(),
        "ai_personalize": bool(raw.get("ai_personalize", False)),
    }


def _fetch_custom_city_weather(
    location: dict[str, Any],
    day: str,
    root: Path,
    salutation: str,
    tz_name: str = "Asia/Shanghai",
) -> dict[str, Any] | None:
    lat = location.get("latitude")
    lon = location.get("longitude")
    if lat is None or lon is None:
        return None
    try:
        lat_f, lon_f = float(lat), float(lon)
    except (TypeError, ValueError):
        return None
    url = build_open_meteo_url(lat_f, lon_f, tz_name)
    key = f"city_{lat_f:.3f}_{lon_f:.3f}"
    cache_meta = Path(root) / f"cache/{day}/weather-{digest(url)[:10]}.json"
    if cache_meta.is_file():
        rec = read_json(cache_meta)
    else:
        scfg = load_sources_config(root)
        fetched = fetch_jobs(
            [{"id": "weather", "url": url, "tags": ["weather"], "kind": "index"}],
            day,
            scfg,
            root,
        )
        if not fetched or fetched[0].get("status") != "ok":
            return None
        rec = fetched[0]
        rec["raw_path"] = f"cache/{day}/raw/{digest(url)}.txt"
        write_json(cache_meta, rec)
    try:
        return weather_from_cache({"weather": rec}, day, root=root, location_cfg=location, salutation=salutation)
    except Exception:
        return None


def _apply_ai_personal_overlay(
    doc: dict[str, Any],
    profile: dict[str, Any],
    recipient_email: str,
    day: str,
    root: Path,
    llm: LLMClient,
) -> dict[str, Any]:
    """Optional VIP personalization (~¥0.005/recipient): tailored greeting + per-story relevance note."""
    lang = profile["language"]
    items = doc.get("news") or []
    top_idxs = [i for i in (doc.get("top_three") or [1, 2, 3]) if 1 <= i <= len(items)][:3]
    top_headlines = [
        {"event_key": items[i - 1].get("event_key"), "headline": items[i - 1].get("headline")}
        for i in top_idxs
    ]
    fp = digest(
        json.dumps(
            {
                "email": recipient_email,
                "role": profile["role"],
                "note": profile["personal_note"],
                "lang": lang,
                "sal": profile["salutation"],
                "top": top_headlines,
            },
            ensure_ascii=False,
            sort_keys=True,
        )
    )[:16]
    cache_path = Path(root) / f"cache/{day}/personal/{digest(recipient_email)[:12]}-{fp}.json"
    if cache_path.is_file():
        overlay = read_json(cache_path)
    else:
        instructions = (
            f"Write a short personalized newspaper opening greeting and 1-sentence relevance note ('Why this matters to you') for the top stories in language `{lang}`.\n"
            f"Recipient role: {profile['role'] or 'General reader'}. Salutation: {profile['salutation'] or 'none'}. "
            f"Reader profile note: {profile['personal_note'] or 'none'}.\n"
            "Do NOT invent any new facts or numbers; connect the given headlines cleanly to the reader's role/focus.\n"
            'Output JSON: {"greeting":"60-120 chars","relevance_notes":{"<event_key>":"1 crisp sentence"}}.'
        )
        resp = llm.ask_json(
            day=day,
            stage="personalize_recipient",
            role="fast",
            system_prompt="You are a concise personal editorial assistant. Output valid JSON only.",
            user_instructions=instructions,
            data={"top_stories": top_headlines},
            max_tokens=500,
        )
        overlay = resp.data
        write_json(cache_path, overlay)

    out = copy.deepcopy(doc)
    if overlay.get("greeting"):
        out["greeting"] = str(overlay["greeting"])
    notes = overlay.get("relevance_notes") or {}
    if isinstance(notes, dict):
        for it in out.get("news") or []:
            ek = str(it.get("event_key") or "")
            if ek in notes and notes[ek]:
                it["relevance_note"] = str(notes[ek])
    return out


def assemble_recipient_edition(
    base_doc: dict[str, Any],
    sources: dict[str, dict[str, Any]],
    coverage: dict[str, Any],
    base_policy: dict[str, Any],
    day: str,
    *,
    recipient_email: str | None = None,
    raw_profile: dict[str, Any] | None = None,
    subscriber_name: str = "",
    media_map: dict[str, dict[str, Any]] | None = None,
    root: Path = ROOT,
    llm: LLMClient | None = None,
    allow_live_weather_fetch: bool = True,
) -> dict[str, Any]:
    """
    3-Layer Newspaper + Point-to-Point Personalization Assembler:
    - Layer 1 (Shared Core Front-Page): retains all `core` domain items so every recipient receives the newspaper base.
    - Layer 2 (Supplement & Profile Selection, $0): selects recipient's subscribed `supplement` domains, filters
      block_keywords, boosts boost_keywords, applies reading_style (full/brief) & max_items cap.
    - Layer 3 (Language & 1-to-1 Private Overlay): applies lazy cached translation for recipient language,
      recipient-isolated private todo (100% local), optional recipient city weather, and optional VIP AI persona note.
    """
    profile = normalize_recipient_profile(raw_profile, base_policy, subscriber_name=subscriber_name)
    lang = profile["language"]

    # Step 1: Lazy cached translation shared across all recipients using `lang`
    doc = translate_bundle_for_language(base_doc, lang, day=day, root=root, llm=llm)

    # Step 2: Determine Core vs Supplement domains
    domains = list(base_policy.get("domains") or DEFAULT_DOMAINS)
    core_ids = {d["id"] for d in domains if d.get("enabled", True) and d.get("tier", "core") == "core"}
    supp_ids = {d["id"] for d in domains if d.get("enabled", True) and d.get("tier") == "supplement"}
    chosen_domains = set(profile["domains"])

    # If recipient explicitly listed domains: keep Core front-page + their selected Supplement domains
    # (or if they explicitly chose only specific core/supplement tags, keep all Core + their chosen Supplements).
    allowed_domains = core_ids | (chosen_domains & supp_ids if chosen_domains else supp_ids)
    # Also include any explicitly selected custom domains
    if chosen_domains:
        allowed_domains |= chosen_domains

    block_kws = [k.lower() for k in profile["block_keywords"]]
    boost_kws = [k.lower() for k in profile["boost_keywords"]]

    filtered_items: list[dict[str, Any]] = []
    for it in doc.get("news") or []:
        primary_tag = (it.get("tags") or [""])[0]
        if allowed_domains and primary_tag not in allowed_domains:
            continue
        hay = f"{it.get('headline', '')} {it.get('importance', '')}".lower()
        if block_kws and any(kw in hay for kw in block_kws):
            continue
        item_copy = copy.deepcopy(it)
        if boost_kws and any(kw in hay for kw in boost_kws):
            item_copy["_boosted"] = True
        if profile["reading_style"] == "brief":
            # Concise executive digest mode: trim importance to 1-2 crisp sentences, keep facts intact.
            imp = str(item_copy.get("importance") or "")
            first_sent = imp.split("。", 1)[0] + "。" if "。" in imp else imp[:180]
            item_copy["importance"] = first_sent
        filtered_items.append(item_copy)

    # Fall back to all items if aggressive block keywords emptied everything
    if not filtered_items:
        filtered_items = copy.deepcopy(doc.get("news") or [])

    # Sort boosted items earlier within their tier while preserving Core before Supplement
    def _sort_key(item: dict[str, Any]) -> tuple[int, int]:
        pt = (item.get("tags") or [""])[0]
        tier_rank = 0 if pt in core_ids else 1
        boost_rank = 0 if item.get("_boosted") else 1
        return (tier_rank, boost_rank)

    filtered_items.sort(key=_sort_key)
    filtered_items = filtered_items[: profile["max_items"]]
    for it in filtered_items:
        it.pop("_boosted", None)

    doc["news"] = filtered_items
    doc["top_three"] = list(range(1, min(3, len(filtered_items)) + 1))

    # Step 3: 1-to-1 Private Overlay (Salutation, Isolated Todo, Recipient City Weather, Optional AI Note)
    eff_policy = copy.deepcopy(base_policy)
    eff_policy["language"] = lang
    eff_policy["reading_style"] = profile["reading_style"]

    # Localized headings & active sections for this recipient
    active_tags_in_doc = {(it.get("tags") or [""])[0] for it in filtered_items}
    eff_sections: dict[str, int] = {}
    eff_headings: dict[str, str] = {}
    domain_meta: dict[str, dict[str, Any]] = {}
    for d in domains:
        did = str(d["id"])
        eff_headings[did] = localized_domain_name(d, lang)
        domain_meta[did] = d
        if did in allowed_domains or did in active_tags_in_doc:
            if d.get("enabled", True) or did in active_tags_in_doc:
                eff_sections[did] = int(d.get("min_items", 1))
    eff_policy["sections"] = eff_sections
    eff_policy["section_headings"] = eff_headings
    eff_policy["domain_meta"] = domain_meta

    po = dict(eff_policy.get("personal_overlay") or {})
    po["enabled"] = bool(profile["enable_todo"] or profile["enable_weather"] or profile["salutation"])
    po["salutation"] = profile["salutation"]
    po["enable_local_todo"] = profile["enable_todo"]
    po["enable_weather"] = profile["enable_weather"]
    eff_policy["personal_overlay"] = po

    if profile["enable_todo"]:
        doc["todo"] = load_local_todo(day, root=root, recipient_email=recipient_email)
    else:
        doc.pop("todo", None)

    if profile["enable_weather"]:
        if profile["weather_location"] and allow_live_weather_fetch:
            custom_w = _fetch_custom_city_weather(
                profile["weather_location"],
                day,
                root,
                profile["salutation"],
                str(base_policy.get("timezone", "Asia/Shanghai")),
            )
            if custom_w:
                doc["weather"] = custom_w
                po["location"] = profile["weather_location"]
        elif profile["weather_location"]:
            po["location"] = profile["weather_location"]
    else:
        doc.pop("weather", None)

    if profile["ai_personalize"] and llm is not None and recipient_email:
        doc = _apply_ai_personal_overlay(doc, profile, recipient_email, day, root, llm)

    comm_cfg = eff_policy.get("commercial_overlay") or {}
    footer = str(comm_cfg.get("footer_note", "")) if comm_cfg.get("enabled") else ""

    md = render_markdown(doc, sources, coverage, policy=eff_policy)
    html_preview = build_magazine_html(
        doc, sources, coverage, eff_policy, media_map=media_map, mode="preview", footer_note=footer
    )
    html_email = build_magazine_html(
        doc, sources, coverage, eff_policy, media_map=media_map, mode="email", footer_note=footer
    )
    return {
        "language": lang,
        "profile": profile,
        "document": doc,
        "policy": eff_policy,
        "markdown": md,
        "html_preview": html_preview,
        "html_email": html_email,
        "body_hash": digest(md + "|" + lang + "|" + str(recipient_email or "default")),
    }
