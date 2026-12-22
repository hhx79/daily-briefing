from __future__ import annotations

import json
import shutil
import tempfile
from pathlib import Path
from typing import Any

from ..core.runtime import (
    Failure,
    ROOT,
    atomic,
    load_llm_config,
    now,
    read_json,
    requirements_for_day,
    write_json,
)
from ..core.store import Store
from ..editorial.composer import EditorialEngine
from ..editorial.gate import validate_issue
from ..llm.client import LLMClient
from ..personal.overlay import apply_edition_overlay
from ..rendering.markdown import render_markdown
from .scorer import score_briefing_style

# Guardrail: Self-iteration MUST NEVER weaken these core safety/verification modules.
IMMUTABLE_GUARDRAIL_FILES = [
    "src/briefing/editorial/gate.py",
    "src/briefing/delivery/mailer.py",
    "src/briefing/delivery/channels.py",
    "src/briefing/core/store.py",
]


def build_review_report(
    store: Store,
    *,
    days: int = 7,
    root: Path = ROOT,
) -> dict[str, Any]:
    """
    Zero-LLM diagnostic review across the last N issues.
    Identifies chronic empty sections, failing/zero-yield sources,
    style-score bottlenecks, repair friction, and cost trends.
    """
    issues = store.recent_issue_metrics(limit=days)
    if not issues:
        return {
            "generated_at": now().isoformat(),
            "window_days": days,
            "issues_analyzed": 0,
            "summary": {},
            "source_diagnostics": {},
            "recommendations": [
                {
                    "priority": "info",
                    "area": "telemetry",
                    "action": "尚未积累任何日报体检数据，请先运行 `python run.py score-day` 或正常生成几期日报。",
                }
            ],
            "immutable_guardrails": IMMUTABLE_GUARDRAIL_FILES,
        }

    day_list = [x["day"] for x in issues]
    health_rows = store.recent_source_health(day_list)

    # Aggregate source health across window
    by_src: dict[str, dict[str, Any]] = {}
    for row in health_rows:
        idx = row["index_id"]
        agg = by_src.setdefault(
            idx,
            {
                "days_seen": 0,
                "days_ok": 0,
                "days_failed": 0,
                "total_candidates": 0,
                "total_selected": 0,
                "total_published": 0,
                "last_error": "",
            },
        )
        agg["days_seen"] += 1
        if row["status"] == "ok":
            agg["days_ok"] += 1
        else:
            agg["days_failed"] += 1
            if row.get("error_code"):
                agg["last_error"] = row["error_code"]
        agg["total_candidates"] += int(row["candidate_count"])
        agg["total_selected"] += int(row["selected_count"])
        agg["total_published"] += int(row["published_count"])

    failing_sources = [
        {"index_id": k, **v}
        for k, v in by_src.items()
        if v["days_failed"] > 0 and v["days_failed"] / max(1, v["days_seen"]) >= 0.5
    ]
    zero_yield_sources = [
        {"index_id": k, **v}
        for k, v in by_src.items()
        if k not in ("weather", "weather_official")
        and v["days_seen"] >= 2
        and v["total_published"] == 0
    ]

    empty_section_freq: dict[str, int] = {}
    for iss in issues:
        for sec in iss.get("empty_sections") or []:
            empty_section_freq[sec] = empty_section_freq.get(sec, 0) + 1

    avg_style = round(sum(x["style_score"] for x in issues) / len(issues), 1)
    avg_cost_cny = round(sum(x["cost_cny"] for x in issues) / len(issues), 4)
    avg_cost_usd = round(sum(x["cost_usd"] for x in issues) / len(issues), 6)
    total_repairs = sum(x["repair_calls"] for x in issues)

    recommendations: list[dict[str, Any]] = []

    if avg_style < 85.0:
        latest_sr = issues[0].get("style_report") or {}
        recommendations.append(
            {
                "priority": "high",
                "area": "prompt_style",
                "target_file": "prompts/cctv_editorial_prompt.md",
                "evidence": {
                    "avg_style_score": avg_style,
                    "latest_repeated_subject_runs": latest_sr.get("repeated_subject_claim_runs", 0),
                    "latest_total_cliches": latest_sr.get("total_cliches", 0),
                    "latest_semicolon_watches": latest_sr.get("semicolon_watch_items", 0),
                },
                "action": "优化 prompts/cctv_editorial_prompt.md 消除模板腔与主语复读，并用 `python run.py replay-eval --date "
                + issues[0]["day"]
                + "` 做离线 A/B 对比验证后再合入。",
            }
        )

    for sec, cnt in sorted(empty_section_freq.items(), key=lambda kv: -kv[1]):
        if cnt / len(issues) >= 0.5:
            recommendations.append(
                {
                    "priority": "high",
                    "area": "source_coverage",
                    "target_file": "config/sources.json",
                    "evidence": {"section": sec, "empty_days": cnt, "total_days": len(issues)},
                    "action": f"栏目 `{sec}` 在 {cnt}/{len(issues)} 期中为空栏，建议向 config/sources.json 补充 2-3 个稳定的该领域一手 RSS/官方新闻源，并用 `probe-sources` 验证。",
                }
            )

    if failing_sources:
        recommendations.append(
            {
                "priority": "medium",
                "area": "source_reliability",
                "target_file": "config/sources.json",
                "evidence": failing_sources,
                "action": "部分信源高频抓取失败，建议检查其官网 URL 是否迁移或改用官方 RSS/Atom 入口。",
            }
        )

    if zero_yield_sources:
        recommendations.append(
            {
                "priority": "low",
                "area": "source_efficiency",
                "target_file": "config/sources.json",
                "evidence": zero_yield_sources,
                "action": "部分信源多日 0 入选（可能为 JS 渲染页或更新极慢），建议检查提取器或替换为更活跃的一手源以省抓取耗时。",
            }
        )

    if avg_cost_cny > 0.25 or total_repairs > len(issues):
        recommendations.append(
            {
                "priority": "medium",
                "area": "cost_and_repairs",
                "target_file": "config/edition.json",
                "evidence": {"avg_cost_cny": avg_cost_cny, "total_repairs": total_repairs},
                "action": "平均费用或门禁返工偏高，检查 cache/<day>/gate.json 中的高频错误类型并针对性精简提示词或调整 article_max_chars_for_llm。",
            }
        )

    if not recommendations:
        recommendations.append(
            {
                "priority": "ok",
                "area": "healthy",
                "action": "近期成本、信源覆盖与央视文风得分均处于健康区间，维持稳态运行即可。",
            }
        )

    return {
        "generated_at": now().isoformat(),
        "window_days": days,
        "issues_analyzed": len(issues),
        "days": day_list,
        "summary": {
            "avg_style_score": avg_style,
            "avg_cost_usd": avg_cost_usd,
            "avg_cost_cny": avg_cost_cny,
            "total_repair_calls": total_repairs,
            "empty_section_frequency": empty_section_freq,
        },
        "issues": [
            {
                "day": x["day"],
                "news_count": x["news_count"],
                "body_chars": x["body_chars"],
                "style_score": x["style_score"],
                "cost_cny": x["cost_cny"],
                "repair_calls": x["repair_calls"],
                "empty_sections": x["empty_sections"],
            }
            for x in issues
        ],
        "source_diagnostics": {
            "failing_sources": failing_sources,
            "zero_yield_sources": zero_yield_sources,
            "all_sources": by_src,
        },
        "recommendations": recommendations,
        "immutable_guardrails": IMMUTABLE_GUARDRAIL_FILES,
    }


def render_review_markdown(report: dict[str, Any]) -> str:
    s = report.get("summary") or {}
    lines = [
        f"# 每日邸报自迭代体检报告（最近 {report['issues_analyzed']} 期）",
        "",
        f"- 生成时间：{report['generated_at']}",
        f"- 覆盖日期：{', '.join(report.get('days') or ['无'])}",
        f"- 平均央视文风分：**{s.get('avg_style_score', '-')} / 100**",
        f"- 平均单期成本：**¥{s.get('avg_cost_cny', '-')}（USD {s.get('avg_cost_usd', '-')}）**",
        f"- 窗口内门禁返工次数：{s.get('total_repair_calls', 0)}",
        "",
        "## 近期各期表现",
        "",
        "| 日期 | 条数 | 字数 | 文风分 | 费用(CNY) | 返工 | 空栏 |",
        "| :--- | ---: | ---: | ---: | ---: | ---: | :--- |",
    ]
    for iss in report.get("issues") or []:
        empties = ", ".join(iss.get("empty_sections") or []) or "无"
        lines.append(
            f"| {iss['day']} | {iss['news_count']} | {iss['body_chars']} | {iss['style_score']} | ¥{iss['cost_cny']} | {iss['repair_calls']} | {empties} |"
        )

    lines += ["", "## 诊断建议（按优先级）", ""]
    for idx, rec in enumerate(report.get("recommendations") or [], 1):
        target = f"（目标：`{rec['target_file']}`）" if rec.get("target_file") else ""
        lines.append(f"{idx}. **[{rec['priority'].upper()} / {rec['area']}]**{target} {rec['action']}")

    lines += [
        "",
        "## 不可自改安全红线（护栏）",
        "",
        "以下文件严禁由自迭代流程弱化或绕过：",
        *[f"- `{f}`" for f in report.get("immutable_guardrails") or []],
        "",
    ]
    return "\n".join(lines)


def offline_replay_eval(
    day: str,
    *,
    root: Path = ROOT,
    prompt_path: str | Path | None = None,
    llm_factory: Any = None,
) -> dict[str, Any]:
    """
    Bounded A/B offline replay on an already-cached day:
    - Reuses cached `sources.json`, `coverage.json`, and `plan.json` ($0 scraping, $0 select/plan)
    - Runs drafting + framing inside an isolated temp sandbox (NEVER modifies live briefings/state)
    - Enforces the exact immutable `validate_issue` hard gate
    - Compares baseline vs candidate on objective style score, cliché counts, gate pass & cost
    """
    root_path = Path(root)
    cache_day = root_path / f"cache/{day}"
    if not (cache_day / "sources.json").is_file() or not (cache_day / "coverage.json").is_file():
        raise Failure(f"replay_cache_missing_{day}")

    baseline_md_path = root_path / f"briefings/{day}.md"
    baseline_md = baseline_md_path.read_text(encoding="utf-8") if baseline_md_path.is_file() else ""
    baseline_style = score_briefing_style(baseline_md) if baseline_md else None

    ready_path = root_path / f"state/ready/{day}.json"
    replay_at = None
    if ready_path.is_file():
        val_at = read_json(ready_path).get("validated_at")
        if val_at:
            from datetime import datetime

            replay_at = datetime.fromisoformat(str(val_at))

    plan_files = list((cache_day / "editor-shards").rglob("plan.json")) if (cache_day / "editor-shards").is_dir() else []
    if not plan_files:
        raise Failure(f"replay_plan_missing_{day}")
    cached_plan = read_json(plan_files[0])

    sources = read_json(cache_day / "sources.json")
    coverage = read_json(cache_day / "coverage.json")
    policy = requirements_for_day(day, root_path)
    llm_cfg = load_llm_config(root_path)
    rate = float(llm_cfg.get("usd_to_cny", 7.25))

    with tempfile.TemporaryDirectory(prefix=f"briefing-replay-{day}-") as tmp_str:
        sandbox = Path(tmp_str)
        shutil.copytree(root_path / "config", sandbox / "config")
        shutil.copytree(cache_day, sandbox / f"cache/{day}")
        # Clear previous drafted batches so replay genuinely tests the candidate prompt from raw articles!
        shards_dir = sandbox / f"cache/{day}/editor-shards"
        if shards_dir.exists():
            shutil.rmtree(shards_dir)
        for f in ("document.json", "review.json", "gate.json"):
            p = sandbox / f"cache/{day}/{f}"
            if p.exists():
                p.unlink()

        # Copy candidate prompt into sandbox
        cand_prompt = Path(prompt_path) if prompt_path else (root_path / "prompts/cctv_editorial_prompt.md")
        if cand_prompt.is_file():
            (sandbox / "prompts").mkdir(parents=True, exist_ok=True)
            shutil.copy2(cand_prompt, sandbox / "prompts/cctv_editorial_prompt.md")

        with Store(sandbox) as sb_store:
            llm = llm_factory(sandbox, sb_store) if llm_factory else LLMClient(root=sandbox, store=sb_store)
            engine = EditorialEngine(llm, root=sandbox)

            # Pre-seed plan.json into the exact fingerprint shard so select & plan cost $0!
            # We compute material the same way compose_public_bundle does by seeding all shard dirs via a hook:
            # Instead, call _draft_single_batch directly through compose_public_bundle after monkey-patching plan path?
            # Cleaner: reuse cached plan directly for drafting + framing + targeted repair.
            wanted = list(cached_plan.get("items") or [])
            pipe_cfg = policy.get("editorial_pipeline") or {}
            max_chars = int(pipe_cfg.get("article_max_chars_for_llm", 6500))
            batch_size = max(1, int(pipe_cfg.get("draft_batch_size", 3)))

            by_id: dict[str, dict[str, Any]] = {}
            for sid, src in sources.items():
                if src.get("kind") == "article" and src.get("status") == "ok":
                    by_id[sid] = {
                        "source_id": sid,
                        "url": src["url"],
                        "title": src.get("title", ""),
                        "tags": src.get("tags", []),
                        "published_at": src["published_at"],
                        "date_precision": src.get("date_precision", "date"),
                        "primary_identity": src.get("primary_identity", ""),
                        "date_quote": src["date_quote"],
                        "text": engine._article_text_for_llm(src, max_chars),
                    }

            replay_folder = sandbox / f"cache/{day}/replay-shards"
            replay_folder.mkdir(parents=True, exist_ok=True)
            import concurrent.futures

            batches = [
                (idx // batch_size, wanted[idx : idx + batch_size])
                for idx in range(0, len(wanted), batch_size)
            ]
            batch_results: dict[int, list[dict[str, Any]]] = {}
            with concurrent.futures.ThreadPoolExecutor(max_workers=min(4, len(batches))) as pool:
                futs = {
                    pool.submit(
                        engine._draft_single_batch,
                        batch_index=b_idx,
                        selections=b_items,
                        by_id=by_id,
                        folder=replay_folder,
                        day=day,
                        previous_errors=[],
                    ): b_idx
                    for b_idx, b_items in batches
                }
                for fut in concurrent.futures.as_completed(futs):
                    batch_results[futs[fut]] = fut.result()

            news = []
            for b_idx in sorted(batch_results):
                news.extend(batch_results[b_idx])

            document = apply_edition_overlay(
                {"date": day, "status": "complete", "news": news, "top_three": [1, 2, 3]},
                sources,
                day,
                policy,
                root=sandbox,
            )
            framing = engine.compose_framing(
                day=day,
                news=news,
                weather=document.get("weather"),
                personal_cfg=policy.get("personal_overlay") or {},
            )
            document.update(framing)
            document = apply_edition_overlay(document, sources, day, policy, root=sandbox)

            errors, metrics = validate_issue(document, sources, coverage, day, root=sandbox, at=replay_at)
            if errors:
                document = engine.repair_document(document, sources, coverage, errors, day)
                document = apply_edition_overlay(document, sources, day, policy, root=sandbox)
                errors, metrics = validate_issue(document, sources, coverage, day, root=sandbox, at=replay_at)

            candidate_md = render_markdown(document, sources, coverage, policy=policy)
            candidate_style = score_briefing_style(candidate_md)
            usage = sb_store.usage_summary(day)

            # Save candidate markdown into reports/ so user can visually compare side-by-side!
            reports_dir = root_path / "reports"
            reports_dir.mkdir(parents=True, exist_ok=True)
            cand_out_path = reports_dir / f"replay-{day}.md"
            atomic(cand_out_path, candidate_md)

            delta = None
            if baseline_style is not None:
                delta = {
                    "style_score_delta": round(
                        candidate_style["style_score"] - baseline_style["style_score"], 1
                    ),
                    "cliches_delta": candidate_style["total_cliches"] - baseline_style["total_cliches"],
                    "repeated_subject_delta": (
                        candidate_style["repeated_subject_claim_runs"]
                        - baseline_style["repeated_subject_claim_runs"]
                    ),
                    "semicolon_watch_delta": (
                        candidate_style["semicolon_watch_items"]
                        - baseline_style["semicolon_watch_items"]
                    ),
                }

            result = {
                "day": day,
                "prompt_used": str(cand_prompt),
                "gate_passed": len(errors) == 0,
                "gate_errors": errors,
                "metrics": metrics,
                "baseline_style": baseline_style,
                "candidate_style": candidate_style,
                "delta": delta,
                "replay_cost": {
                    "calls": usage["calls"],
                    "prompt_tokens": usage["prompt_tokens"],
                    "cached_tokens": usage["cached_tokens"],
                    "completion_tokens": usage["completion_tokens"],
                    "cost_usd": usage["cost_usd"],
                    "cost_cny": round(usage["cost_usd"] * rate, 4),
                },
                "candidate_markdown_path": str(cand_out_path),
            }
            write_json(reports_dir / f"replay-{day}.json", result)
            return result
