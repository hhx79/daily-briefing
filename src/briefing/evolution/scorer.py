from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from ..collectors.collector import Collector
from ..core.runtime import ROOT, load_llm_config, read_json
from ..core.store import Store

_AI_CLICHE_PATTERNS = {
    "分析认为": r"分析认为",
    "分析：": r"分析[：:]",
    "需要说明的是": r"需要说明的是",
    "适用边界": r"适用边界(?:在于|上)",
    "不能直接等同于": r"不能直接等同于|不能据此推断",
    "后续可观察/验证": r"后续可(?:观察|验证方向)[：:]",
}

_REPEATED_SUBJECT_CLAIM_RE = re.compile(
    r"(OpenAI称|谷歌称|Google称|作者称|西门子称|工信部称|方案提出|公告称|通知称|该模型|该公司)"
)


def score_briefing_style(markdown_text: str) -> dict[str, Any]:
    """
    Zero-cost objective CCTV editorial style linter.
    Measures AI-translation/template clichés, repeated subject-claim openings,
    semicolon-list watch items, and source metadata anomalies.
    Returns a 0..100 score + exact counts so prompt iterations can be A/B tested objectively.
    """
    body = markdown_text.split("## 来源清单")[0]
    items_raw = re.split(r"(?m)^####\s+\d+\.\s+", body)[1:]
    item_count = len(items_raw)

    cliche_counts: dict[str, int] = {}
    for label, pat in _AI_CLICHE_PATTERNS.items():
        cliche_counts[label] = len(re.findall(pat, body))

    repeated_claim_runs = 0
    semicolon_watch_items = 0
    source_label_anomalies = 0
    per_item_flags: list[dict[str, Any]] = []

    for idx, block in enumerate(items_raw, 1):
        headline = block.splitlines()[0].strip() if block.splitlines() else f"item-{idx}"
        flags: list[str] = []

        # 1. Check source line for date/timestamp accidentally put in publisher slot.
        src_m = re.search(r"-\s*\*\*来源与时间\*\*\s*(.+)", block)
        if src_m:
            parts = [p.strip() for p in src_m.group(1).split("｜")]
            if len(parts) >= 2 and re.match(r"^\d{4}-\d{2}-\d{2}", parts[1]):
                source_label_anomalies += 1
                flags.append("timestamp_in_publisher_slot")

        # 2. Check facts for consecutive repeated subject-claim ("OpenAI称... OpenAI称...")
        facts_m = re.search(r"-\s*\*\*发生了什么\*\*\s*(.+)", block)
        if facts_m:
            sentences = [s.strip() for s in re.split(r"[。！？]\s*", facts_m.group(1)) if s.strip()]
            prev_subj = ""
            item_repeats = 0
            for sent in sentences:
                m = _REPEATED_SUBJECT_CLAIM_RE.match(sent)
                cur_subj = m.group(1) if m else ""
                if cur_subj and cur_subj == prev_subj:
                    item_repeats += 1
                prev_subj = cur_subj
            if item_repeats > 0:
                repeated_claim_runs += item_repeats
                flags.append(f"repeated_subject_claim_x{item_repeats}")

        # 3. Check watch for lazy semicolon-list enumeration (>=2 semicolons)
        watch_m = re.search(r"-\s*\*\*接下来看什么\*\*\s*(.+)", block)
        if watch_m:
            semis = watch_m.group(1).count("；") + watch_m.group(1).count(";")
            if semis >= 2:
                semicolon_watch_items += 1
                flags.append(f"semicolon_list_watch_{semis}")

        if flags:
            per_item_flags.append({"item": idx, "headline": headline[:45], "flags": flags})

    # Objective deduction rubric (100 = crisp CCTV broadcast standard, 0 = heavy AI template)
    score = 100.0
    # Deduct for each excess cliché above 2 occurrences across the whole issue
    total_excess_cliches = 0
    for label, cnt in cliche_counts.items():
        allowed = 2 if label in ("分析认为", "不能直接等同于") else 1
        excess = max(0, cnt - allowed)
        total_excess_cliches += excess
    score -= min(40.0, total_excess_cliches * 2.5)
    score -= min(25.0, repeated_claim_runs * 4.5)
    score -= min(20.0, semicolon_watch_items * 3.5)
    score -= min(15.0, source_label_anomalies * 8.0)
    score = round(max(0.0, min(100.0, score)), 1)

    return {
        "style_score": score,
        "item_count": item_count,
        "total_cliches": sum(cliche_counts.values()),
        "total_excess_cliches": total_excess_cliches,
        "cliche_counts": cliche_counts,
        "repeated_subject_claim_runs": repeated_claim_runs,
        "semicolon_watch_items": semicolon_watch_items,
        "source_label_anomalies": source_label_anomalies,
        "flagged_items": per_item_flags,
    }


def collect_issue_metrics(
    day: str,
    store: Store,
    root: Path = ROOT,
) -> dict[str, Any]:
    """
    Aggregate daily zero-cost telemetry (source health, cost, gate metrics,
    and objective CCTV style score) and persist into SQLite.
    """
    base = Path(root) / f"cache/{day}"
    sources = read_json(base / "sources.json") if (base / "sources.json").is_file() else {}
    selected = read_json(base / "selected.json") if (base / "selected.json").is_file() else []
    gate = read_json(base / "gate.json") if (base / "gate.json").is_file() else {}
    doc = read_json(base / "document.json") if (base / "document.json").is_file() else {}
    briefing_path = Path(root) / f"briefings/{day}.md"
    markdown_text = briefing_path.read_text(encoding="utf-8") if briefing_path.is_file() else ""

    style_report = score_briefing_style(markdown_text) if markdown_text else {"style_score": 0.0}

    # Source health per index
    collector = Collector(root)
    try:
        candidates = collector.discover_candidates(sources, day)
    except Exception:
        candidates = []
    cand_by_idx: dict[str, int] = {}
    for c in candidates:
        idx_id = str(c.get("index_id", ""))
        if idx_id:
            cand_by_idx[idx_id] = cand_by_idx.get(idx_id, 0) + 1

    sel_by_idx: dict[str, int] = {}
    for s in selected:
        idx_id = str(s.get("index_id", ""))
        if idx_id:
            sel_by_idx[idx_id] = sel_by_idx.get(idx_id, 0) + 1

    pub_by_idx: dict[str, int] = {}
    for item in doc.get("news") or []:
        sid = (item.get("time_evidence") or {}).get("source_id")
        art = sources.get(sid, {})
        idx_id = str(art.get("discovery_index_id", ""))
        if idx_id:
            pub_by_idx[idx_id] = pub_by_idx.get(idx_id, 0) + 1

    health_rows: list[dict[str, Any]] = []
    failed_indices: dict[str, str] = {}
    indices_ok = 0
    indices_failed = 0
    for sid, rec in sources.items():
        if rec.get("kind") != "index":
            continue
        status = str(rec.get("status", "error"))
        err = str(rec.get("error_code") or rec.get("http_status") or "") if status != "ok" else ""
        if status == "ok":
            indices_ok += 1
        else:
            indices_failed += 1
            failed_indices[sid] = err or "error"
        health_rows.append(
            {
                "index_id": sid,
                "status": status,
                "candidate_count": cand_by_idx.get(sid, 0),
                "selected_count": sel_by_idx.get(sid, 0),
                "published_count": pub_by_idx.get(sid, 0),
                "error_code": err,
            }
        )

    det_count = sum(
        1 for s in sources.values() if s.get("kind") == "article" and s.get("audit_method") == "deterministic"
    )
    llm_count = sum(
        1 for s in sources.values() if s.get("kind") == "article" and s.get("audit_method") == "llm_fallback"
    )

    usage = store.usage_summary(day)
    rate = float(load_llm_config(root).get("usd_to_cny", 7.25))
    repair_calls = (usage.get("by_stage") or {}).get("repair_item", {}).get("calls", 0)
    section_counts = gate.get("section_counts") or {}
    empty_sections = [k for k, v in section_counts.items() if int(v) == 0]

    metrics = {
        "day": day,
        "news_count": int(gate.get("news_count", len(doc.get("news") or []))),
        "body_chars": int(gate.get("body_chars", 0)),
        "empty_sections": empty_sections,
        "section_counts": section_counts,
        "indices_ok": indices_ok,
        "indices_failed": indices_failed,
        "failed_indices": failed_indices,
        "deterministic_audit_count": det_count,
        "llm_audit_count": llm_count,
        "repair_calls": int(repair_calls),
        "total_calls": int(usage.get("calls", 0)),
        "cost_usd": float(usage.get("cost_usd", 0.0)),
        "cost_cny": round(float(usage.get("cost_usd", 0.0)) * rate, 4),
        "style_score": float(style_report.get("style_score", 0.0)),
        "style_report": style_report,
    }
    store.save_issue_metrics(metrics)
    if health_rows:
        store.save_source_health_rows(day, health_rows)
    return metrics
