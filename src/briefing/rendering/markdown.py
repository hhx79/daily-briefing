from __future__ import annotations

from datetime import datetime
from typing import Any

from ..i18n.locales import format_localized_date, get_locale

EMPTY_SECTION_TEXT = "今日暂无达到一手/高信号门槛的新进展。"

DEFAULT_HEADINGS = {
    "ai": "科技、AI 与前沿",
    "mechanical": "机械行业",
    "robotics": "机器人与具身智能",
    "macro": "宏观与监管",
    "work": "工作相关行业",
    "sharing": "业内大佬、高赞博客与推文",
}


def render_markdown(
    document: dict[str, Any],
    sources: dict[str, dict[str, Any]],
    coverage: dict[str, Any],
    policy: dict[str, Any],
) -> str:
    pub_name = str(policy.get("publication_name", "今日邸报"))
    lang = str(policy.get("language") or policy.get("default_language") or "zh-CN")
    is_zh_cn = lang == "zh-CN"
    loc = get_locale(lang)
    brief_mode = str(policy.get("reading_style") or "full").lower() == "brief"

    day = str(document.get("date", ""))
    if is_zh_cn:
        title_date = day
        try:
            dt = datetime.fromisoformat(day)
            title_date = f"{dt.year}年{dt.month}月{dt.day}日"
        except ValueError:
            pass
    else:
        title_date, _wd = format_localized_date(day, lang)

    out: list[str] = [
        f"# {pub_name}｜{title_date}",
        "",
        str(document.get("greeting", "")),
        "",
        f"## {loc['top_three']}",
        "",
    ]

    items = list(document.get("news") or [])
    for idx_num, news_idx in enumerate(document.get("top_three") or [], 1):
        if isinstance(news_idx, int) and 1 <= news_idx <= len(items):
            out.append(f"{idx_num}. **{items[news_idx - 1].get('headline', '')}**")

    out += ["", f"## {loc['primary_news']}", ""]
    headings = policy.get("section_headings") or DEFAULT_HEADINGS
    active_sections = policy.get("sections") or {}
    number = 0

    ordered_tags = [t for t in headings if t in active_sections] + [
        t for t in active_sections if t not in headings
    ]
    for tag in ordered_tags:
        heading = str(headings.get(tag) or tag)
        out += [f"### {heading}", ""]
        if tag == "sharing" and is_zh_cn:
            out += [
                "X 平台本次未完整覆盖。本期技术分享按原始材料与技术价值筛选，未取得的互动数据不作高赞断言。",
                "",
            ]
        group = [x for x in items if (x.get("tags") or [None])[0] == tag]
        if not group and not any(tag in (x.get("tags") or []) for x in items):
            out.append(str(loc["empty_section"]))
            out.append("")
        for x in group:
            number += 1
            sid = (x.get("time_evidence") or {}).get("source_id")
            src = sources.get(sid, {})
            label_parts = [str(x.get("evidence_label", ""))]
            if x.get("ongoing"):
                label_parts[0] += "，仍在发酵" if is_zh_cn else " (Ongoing)"
            if x.get("publication_time_note"):
                label_parts.append(str(x["publication_time_note"]))
            evidence_line = "。".join(p for p in label_parts if p)

            facts_text = " ".join(str(f.get("text", "")).strip() for f in (x.get("facts") or []))
            lbl_src = "来源与时间" if is_zh_cn else loc["source_prefix"].rstrip(":： ")
            lbl_ev = "证据标签" if is_zh_cn else "Tag"
            lbl_facts = "发生了什么" if is_zh_cn else loc["facts"]
            lbl_imp = "为什么重要" if is_zh_cn else loc["importance"]
            lbl_watch = "接下来看什么" if is_zh_cn else loc["watch"]

            out += [
                f"#### {number}. {x.get('headline', '')}",
                "",
                f"- **{lbl_src}** [{src.get('title', '原文')}]({src.get('url', '')})｜{src.get('primary_identity', '')}｜{x.get('published_at', '')}",
                f"- **{lbl_ev}** {evidence_line}",
                f"- **{lbl_facts}** {facts_text}",
                f"- **{lbl_imp}** {x.get('importance', '')}",
            ]
            if x.get("relevance_note"):
                out.append(f"- **{loc['relevance']}** {x.get('relevance_note', '')}")
            if not brief_mode and x.get("watch"):
                out.append(f"- **{lbl_watch}** {x.get('watch', '')}")
            out.append("")

    personal_cfg = policy.get("personal_overlay") or {}
    if personal_cfg.get("enabled", True):
        if personal_cfg.get("enable_local_todo", True) and document.get("todo") is not None:
            todo_h = "待办总结" if is_zh_cn else loc["todo_title"]
            out += [f"## {todo_h}", "", str(document.get("todo", "今日待办输入缺失。")), ""]
        if personal_cfg.get("enable_weather", True) and document.get("weather"):
            w = document.get("weather") or {}
            loc_cfg = personal_cfg.get("location") or {}
            city_name = str(w.get("city_name") or loc_cfg.get("city_name") or "北京")
            weather_h = f"{city_name}天气与关怀" if is_zh_cn else f"{city_name} · {loc['weather_title_suffix']}"
            out += [
                f"## {weather_h}",
                "",
                str(w.get("summary", "")),
                f"按{city_name}市区预报参考" if w.get("mode") == "city_reference" else f"按{w.get('location_label', city_name)}附近预报参考",
                f"{loc['weather_morning']} {w.get('morning', '')}",
                f"{loc['weather_evening']} {w.get('evening', '')}",
                str(w.get("air_quality", "暂无可靠空气质量数据")),
                str(w.get("warnings", "本次预警检索未完成")),
                f"{loc['weather_queried'].rstrip(':： ')} {w.get('queried_at', '')}",
                f"{'预报有效日期' if is_zh_cn else loc['weather_valid']} {w.get('valid_date', '')}",
                str(w.get("care", "")),
                "",
            ]

    sources_h = "来源清单" if is_zh_cn else loc["sources_title"]
    out += [str(document.get("closing", "")), "", f"## {sources_h}", ""]

    used_ids: set[str] = set()
    w = document.get("weather") or {}
    for sid in w.get("source_ids") or []:
        if sid:
            used_ids.add(str(sid))
    for x in items:
        te_sid = (x.get("time_evidence") or {}).get("source_id")
        if te_sid:
            used_ids.add(str(te_sid))
        for f in x.get("facts") or []:
            for ev in f.get("evidence") or []:
                if ev.get("source_id"):
                    used_ids.add(str(ev["source_id"]))

    fetched_label = "本次读取于" if is_zh_cn else loc["fetched_at"]
    for sid in sorted(used_ids):
        src = sources.get(sid, {})
        out.append(f"- [{src.get('title', sid)}]({src.get('url', '')})，{fetched_label} {src.get('fetched_at', '')}")

    return "\n".join(out).strip() + "\n"
