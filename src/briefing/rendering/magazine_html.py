from __future__ import annotations

import html
import re
from datetime import datetime
from pathlib import Path
from typing import Any

from ..i18n.locales import format_localized_date, get_locale
from .markdown import DEFAULT_HEADINGS

# ---------------------------------------------------------------------------
# Institutional Financial Magazine Palette (Static Hex Tokens — 100% Inline)
# ---------------------------------------------------------------------------
E_CANVAS = "#F4F5F7"       # Cool alabaster outer canvas
E_PAPER = "#FFFFFF"        # Pure white broadsheet paper
E_SUBTLE = "#F8F9FB"       # Metadata bar, section header, caption & greeting tint
E_INK = "#0F1722"          # Obsidian ink for headlines & section titles
E_BODY = "#1F2937"         # High-contrast editorial body ink (14.7:1 on white)
E_MUTED = "#5A687A"        # Captions, sources, timestamps & colophon (5.6:1 on white)
E_INDIGO = "#12243B"       # Default deep indigo masthead & structural authority
E_INDIGO_TINT = "#F2F5F9"  # Personal relevance box surface
E_GOLD = "#B88A44"         # Default burnished champagne gold rule & accent
E_GOLD_LIGHT = "#C59B5F"   # Burnished light gold on deep indigo (6.0:1)
E_GOLD_BRIGHT = "#D4AF6A"  # Warm champagne gold telemetry value on deep indigo
E_GOLD_TEXT = "#8A6225"    # Accessible bronze gold label text on light surfaces (5.4:1)
E_GOLD_TINT = "#FAF6EE"    # Deep analysis & morning commute subtle paper surface
E_GOLD_RULE = "#E6DAC6"    # Subtle warm hairline for gold-tinted boxes
E_TEAL = "#165B6B"         # Institutional slate teal for watch & evening commute
E_TEAL_TINT = "#F0F6F7"    # Subtle slate teal box surface
E_TEAL_RULE = "#D3E3E7"    # Subtle teal hairline
E_RULE = "#E2E6EC"         # 1px crisp structural border
E_RULE_SUBTLE = "#EEF1F6"  # Ultra-fine row divider
E_MAX_WIDTH = 680

_WEEKDAYS_CN = ("星期一", "星期二", "星期三", "星期四", "星期五", "星期六", "星期日")

_SECTION_ACCENTS: dict[str, tuple[str, str]] = {
    "ai": ("#0F6B6E", "#E8F4F4"),
    "mechanical": ("#2B5876", "#EAF1F6"),
    "robotics": ("#474999", "#EEEFFA"),
    "macro": ("#A43B2C", "#FAECE9"),
    "work": ("#8A6225", "#FAF3E6"),
    "sharing": ("#6B3C70", "#F4EBF6"),
}

# 9-Language Editorial Typography Matrix (single-quoted families safe inside double-quoted style="")
_TYPOGRAPHY: dict[str, dict[str, str]] = {
    "zh-CN": {
        "serif": "'Songti SC', 'STSong', 'Noto Serif CJK SC', 'SimSun', Georgia, serif",
        "sans": "-apple-system, BlinkMacSystemFont, 'PingFang SC', 'Microsoft YaHei', 'Segoe UI', sans-serif",
        "body_lh": "1.78",
        "analysis_lh": "1.74",
        "body_extra": "",
    },
    "zh-TW": {
        "serif": "'Songti TC', 'PMingLiU', 'Noto Serif CJK TC', Georgia, serif",
        "sans": "-apple-system, BlinkMacSystemFont, 'PingFang TC', 'Microsoft JhengHei', 'Segoe UI', sans-serif",
        "body_lh": "1.78",
        "analysis_lh": "1.74",
        "body_extra": "",
    },
    "en": {
        "serif": "Georgia, 'Times New Roman', 'Liberation Serif', serif",
        "sans": "-apple-system, BlinkMacSystemFont, 'Segoe UI', Helvetica, Arial, sans-serif",
        "body_lh": "1.62",
        "analysis_lh": "1.6",
        "body_extra": "",
    },
    "ja": {
        "serif": "'Hiragino Mincho ProN', 'Yu Mincho', 'MS PMincho', Georgia, serif",
        "sans": "-apple-system, BlinkMacSystemFont, 'Hiragino Kaku Gothic ProN', 'Yu Gothic', 'Meiryo', sans-serif",
        "body_lh": "1.8",
        "analysis_lh": "1.76",
        "body_extra": "",
    },
    "ru": {
        "serif": "Georgia, 'PT Serif', 'Times New Roman', serif",
        "sans": "-apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, Arial, sans-serif",
        "body_lh": "1.65",
        "analysis_lh": "1.62",
        "body_extra": "",
    },
    "fr": {
        "serif": "Georgia, 'Times New Roman', serif",
        "sans": "-apple-system, BlinkMacSystemFont, 'Segoe UI', Helvetica, Arial, sans-serif",
        "body_lh": "1.64",
        "analysis_lh": "1.62",
        "body_extra": "",
    },
    "de": {
        "serif": "Georgia, 'Times New Roman', serif",
        "sans": "-apple-system, BlinkMacSystemFont, 'Segoe UI', Helvetica, Arial, sans-serif",
        "body_lh": "1.64",
        "analysis_lh": "1.62",
        "body_extra": "overflow-wrap:break-word;word-break:break-word;",
    },
    "la": {
        "serif": "Georgia, 'Palatino Linotype', 'Book Antiqua', 'Times New Roman', serif",
        "sans": "Georgia, 'Palatino Linotype', 'Times New Roman', serif",
        "body_lh": "1.68",
        "analysis_lh": "1.65",
        "body_extra": "",
    },
    "zh-en": {
        "serif": "Georgia, 'Songti SC', 'STSong', 'SimSun', serif",
        "sans": "-apple-system, 'Segoe UI', Helvetica, 'PingFang SC', 'Microsoft YaHei', sans-serif",
        "body_lh": "1.72",
        "analysis_lh": "1.68",
        "body_extra": "",
    },
}

_PACKAGE_EMBLEM_PATH = Path(__file__).resolve().parents[1] / "console" / "static" / "brand" / "emblem.png"


def _esc(val: Any) -> str:
    return html.escape(str(val or ""), quote=True)


def _safe_hex(val: Any, fallback: str) -> str:
    s = str(val or "").strip()
    return s if re.fullmatch(r"#[0-9a-fA-F]{6}", s) else fallback


def _get_typography(lang: str) -> dict[str, str]:
    return _TYPOGRAPHY.get(lang, _TYPOGRAPHY["zh-CN"])


def _format_cn_date(day: str) -> tuple[str, str]:
    try:
        dt = datetime.fromisoformat(day)
        return f"{dt.year}年{dt.month}月{dt.day}日", _WEEKDAYS_CN[dt.weekday()]
    except ValueError:
        return day, ""


def _extract_temp_range(weather: dict[str, Any] | None) -> str:
    if not weather or weather.get("status") != "ok":
        return ""
    summary = str(weather.get("summary", ""))
    m = re.search(r"最低至最高气温预报约([^\s。]+℃)", summary)
    if m:
        return m.group(1)
    m2 = re.search(r"气温\s*([^\s。，,]+(?:\s*至\s*[^\s。，,]+)?℃)", summary)
    return m2.group(1).strip() if m2 else ""


def _render_callout_box(
    *,
    label: str,
    text: str,
    bar_color: str,
    label_color: str,
    bg_color: str,
    sans_stack: str,
    line_height: str,
    body_extra: str = "",
    margin_top: int = 12,
) -> str:
    return (
        f'<table role="presentation" width="100%" cellspacing="0" cellpadding="0" border="0" '
        f'style="margin:{margin_top}px 0 0;border-collapse:collapse;background-color:{bg_color};">'
        f"<tr>"
        f'<td width="3" bgcolor="{bar_color}" style="width:3px;background-color:{bar_color};font-size:1px;line-height:1px;">&nbsp;</td>'
        f'<td bgcolor="{bg_color}" style="background-color:{bg_color};padding:11px 14px;font-family:{sans_stack};">'
        f'<div style="font-size:11.5px;font-weight:700;color:{label_color};'
        f'letter-spacing:0.6px;text-transform:uppercase;margin:0 0 4px;">{_esc(label)}</div>'
        f'<p style="margin:0;font-size:14px;line-height:{line_height};'
        f'color:{E_BODY};{body_extra}">{_esc(text)}</p>'
        f"</td>"
        f"</tr>"
        f"</table>"
    )


def _render_todo_block(
    todo_md: str,
    *,
    sans_stack: str,
    line_height: str = "1.7",
    body_extra: str = "",
) -> str:
    lines = [ln.strip() for ln in todo_md.splitlines() if ln.strip()]
    parts: list[str] = []
    in_ul = False
    for ln in lines:
        if ln.startswith("### "):
            if in_ul:
                parts.append("</ul>")
                in_ul = False
            parts.append(
                f'<div style="margin:12px 0 6px;font-size:12.5px;font-weight:700;'
                f'letter-spacing:0.4px;color:{E_INK};text-transform:uppercase;">{_esc(ln[4:])}</div>'
            )
        elif ln.startswith("- "):
            if not in_ul:
                parts.append(
                    f'<ul style="margin:4px 0 10px;padding-left:18px;color:{E_BODY};">'
                )
                in_ul = True
            parts.append(
                f'<li style="margin:4px 0;font-size:14px;line-height:{line_height};color:{E_BODY};{body_extra}">'
                f"{_esc(ln[2:])}</li>"
            )
        else:
            if in_ul:
                parts.append("</ul>")
                in_ul = False
            parts.append(
                f'<p style="margin:6px 0;font-size:14px;line-height:{line_height};'
                f'color:{E_MUTED};{body_extra}">{_esc(ln)}</p>'
            )
    if in_ul:
        parts.append("</ul>")
    return "\n".join(parts)


def _render_weather_card(
    weather: dict[str, Any],
    *,
    theme_accent: str = E_GOLD,
    theme_header: str = E_INDIGO,
    loc: dict[str, Any] | None = None,
    typo: dict[str, str] | None = None,
) -> str:
    tr = loc or get_locale("zh-CN")
    tp = typo or _TYPOGRAPHY["zh-CN"]
    serif_stack = tp["serif"]
    sans_stack = tp["sans"]
    body_extra = tp["body_extra"]

    temp_range = _extract_temp_range(weather)
    city_name = str(weather.get("city_name") or "北京")
    loc_label = str(weather.get("location_label") or city_name)
    if weather.get("mode") == "city_reference":
        mode_label = f"{city_name}市区公开模型预报参考"
    else:
        suffix = "" if loc_label.endswith("附近") else "附近"
        mode_label = f"{loc_label}{suffix}预报参考"

    badge_temp = (
        f'<div style="font-size:22px;font-weight:700;color:{E_GOLD_BRIGHT};'
        f'letter-spacing:0.3px;font-variant-numeric:tabular-nums;white-space:nowrap;">{_esc(temp_range)}</div>'
        if temp_range
        else f'<div style="font-size:15px;font-weight:700;color:{E_GOLD_LIGHT};">--</div>'
    )
    w_sep = "" if str(tr.get("html_lang", "")).startswith(("zh", "ja")) else " · "
    weather_heading = f"{city_name}{w_sep}{tr['weather_title_suffix']}"
    morning_label_color = E_GOLD_TEXT if theme_accent.upper() == E_GOLD else theme_accent

    return (
        f'<table role="presentation" width="100%" cellspacing="0" cellpadding="0" border="0" '
        f'bgcolor="{E_PAPER}" style="margin:26px 0 22px;border:1px solid {E_RULE};'
        f'background-color:{E_PAPER};border-collapse:collapse;">'
        f"<tr>"
        f'<td bgcolor="{theme_header}" style="background-color:{theme_header};padding:18px 20px;'
        f'border-bottom:2px solid {theme_accent};">'
        f'<table role="presentation" width="100%" cellspacing="0" cellpadding="0" border="0" '
        f'style="border-collapse:collapse;">'
        f"<tr>"
        f'<td valign="middle" style="vertical-align:middle;padding-right:12px;font-family:{sans_stack};">'
        f'<div style="font-size:10.5px;font-weight:700;letter-spacing:1.8px;'
        f'color:{E_GOLD_LIGHT};text-transform:uppercase;line-height:1.3;">WEATHER &amp; CARE</div>'
        f'<div style="font-family:{serif_stack};font-size:19px;font-weight:700;color:#FFFFFF;'
        f'line-height:1.35;margin-top:4px;">{_esc(weather_heading)}</div>'
        f'<div style="font-size:12px;color:#CBD5E1;line-height:1.45;'
        f'margin-top:4px;font-variant-numeric:tabular-nums;">'
        f"{_esc(mode_label)} &middot; {_esc(tr['weather_valid'])} {_esc(weather.get('valid_date', ''))}</div>"
        f"</td>"
        f'<td align="right" valign="middle" style="text-align:right;vertical-align:middle;font-family:{sans_stack};">'
        f"{badge_temp}"
        f"</td>"
        f"</tr>"
        f"</table>"
        f"</td>"
        f"</tr>"
        f"<tr>"
        f'<td bgcolor="{E_PAPER}" style="background-color:{E_PAPER};padding:16px 20px 18px;font-family:{sans_stack};">'
        f'<p style="margin:0 0 14px;font-size:14px;line-height:1.7;'
        f'color:{E_BODY};{body_extra}">{_esc(weather.get("summary", ""))}</p>'
        f'<table role="presentation" width="100%" cellspacing="0" cellpadding="0" border="0" '
        f'style="border-collapse:collapse;">'
        f"<tr>"
        f'<td width="48%" valign="top" bgcolor="{E_GOLD_TINT}" class="stack-col" '
        f'style="width:48%;vertical-align:top;background-color:{E_GOLD_TINT};'
        f'border:1px solid {E_GOLD_RULE};padding:12px 14px;font-family:{sans_stack};">'
        f'<div style="font-size:11.5px;font-weight:700;'
        f'color:{morning_label_color};letter-spacing:0.3px;margin:0 0 5px;">{_esc(tr["weather_morning"])}</div>'
        f'<div style="font-size:13.5px;line-height:1.65;'
        f'color:{E_BODY};{body_extra}">{_esc(weather.get("morning", ""))}</div>'
        f"</td>"
        f'<td width="4%" class="stack-gap" style="width:4%;font-size:1px;line-height:1px;">&nbsp;</td>'
        f'<td width="48%" valign="top" bgcolor="{E_TEAL_TINT}" class="stack-col" '
        f'style="width:48%;vertical-align:top;background-color:{E_TEAL_TINT};'
        f'border:1px solid {E_TEAL_RULE};padding:12px 14px;font-family:{sans_stack};">'
        f'<div style="font-size:11.5px;font-weight:700;'
        f'color:{E_TEAL};letter-spacing:0.3px;margin:0 0 5px;">{_esc(tr["weather_evening"])}</div>'
        f'<div style="font-size:13.5px;line-height:1.65;'
        f'color:{E_BODY};{body_extra}">{_esc(weather.get("evening", ""))}</div>'
        f"</td>"
        f"</tr>"
        f"</table>"
        f'<table role="presentation" width="100%" cellspacing="0" cellpadding="0" border="0" '
        f'style="margin:12px 0 0;border:1px solid {E_RULE};background-color:{E_SUBTLE};border-collapse:collapse;">'
        f"<tr>"
        f'<td width="3" bgcolor="{theme_accent}" style="width:3px;background-color:{theme_accent};font-size:1px;line-height:1px;">&nbsp;</td>'
        f'<td bgcolor="{E_SUBTLE}" style="background-color:{E_SUBTLE};padding:10px 14px;'
        f'font-family:{sans_stack};font-size:13.5px;line-height:1.68;color:{E_BODY};{body_extra}">'
        f'{_esc(weather.get("care", ""))}</td>'
        f"</tr>"
        f"</table>"
        f'<div style="margin:12px 0 0;padding-top:10px;border-top:1px solid {E_RULE_SUBTLE};'
        f'font-size:11.5px;line-height:1.65;color:{E_MUTED};'
        f'font-variant-numeric:tabular-nums;">'
        f'{_esc(tr["weather_aqi"])}{_esc(weather.get("air_quality", ""))}<br>'
        f'{_esc(tr["weather_warn"])}{_esc(weather.get("warnings", ""))}<br>'
        f'{_esc(tr["weather_queried"])}{_esc(weather.get("queried_at", ""))}'
        f"</div>"
        f"</td>"
        f"</tr>"
        f"</table>"
    )


def build_magazine_html(
    document: dict[str, Any],
    sources: dict[str, dict[str, Any]],
    coverage: dict[str, Any],
    policy: dict[str, Any],
    *,
    media_map: dict[str, dict[str, Any]] | None = None,
    mode: str = "preview",
    footer_note: str = "",
    include_brand_emblem: bool | None = None,
) -> str:
    """
    Build an institutional Financial Times / Bloomberg grade illustrated HTML
    newsletter with pure nested <table> layout and 100% inline CSS styles
    compatible with QQ Mail, Gmail, Apple Mail, Outlook, and mobile preview.
    - mode='email': references official article photos via `cid:<cid>` and
      brand emblem via `cid:brand_emblem` (embedded multipart/related).
    - mode='preview': references local copies via `assets/<day>/<file>` and
      brand emblem via `/static/brand/emblem.png` with graceful fallback.
    """
    media = media_map or {}
    lang = str(policy.get("language") or document.get("language") or policy.get("default_language") or "zh-CN")
    tr = get_locale(lang)
    typo = _get_typography(lang)
    serif_stack = typo["serif"]
    sans_stack = typo["sans"]
    body_lh = typo["body_lh"]
    analysis_lh = typo["analysis_lh"]
    body_extra = typo["body_extra"]

    pub_name = str(policy.get("publication_name", "今日邸报"))
    day = str(document.get("date", ""))
    date_cn, weekday_cn = format_localized_date(day, lang)
    reading_min = int(policy.get("reading_minutes", 25))
    items = list(document.get("news") or [])
    headings = policy.get("section_headings") or DEFAULT_HEADINGS
    active_sections = policy.get("sections") or {}
    domain_meta = policy.get("domain_meta") or {}
    if not domain_meta and isinstance(policy.get("domains"), list):
        domain_meta = {str(d["id"]): d for d in policy["domains"] if isinstance(d, dict) and d.get("id")}

    personal_cfg = policy.get("personal_overlay") or {}
    agent_cfg = policy.get("agent_profile") or {}
    theme_accent = _safe_hex(agent_cfg.get("theme_accent"), E_GOLD)
    theme_header = _safe_hex(agent_cfg.get("theme_header"), E_INDIGO)
    analysis_label_color = E_GOLD_TEXT if theme_accent.upper() == E_GOLD else theme_accent

    weather_enabled = bool(personal_cfg.get("enabled", True) and personal_cfg.get("enable_weather", True))
    weather = (document.get("weather") or {}) if weather_enabled else {}
    city_name = str(weather.get("city_name") or (personal_cfg.get("location") or {}).get("city_name") or "北京")
    temp_range = _extract_temp_range(weather) if weather_enabled else ""

    img_count = sum(
        1
        for x in items
        if (x.get("time_evidence") or {}).get("source_id") in media
    )

    # Brand emblem resolution (avoid broken CID icon if emblem file is absent)
    has_emblem = _PACKAGE_EMBLEM_PATH.is_file() if include_brand_emblem is None else bool(include_brand_emblem)
    if has_emblem:
        if mode == "email":
            emblem_cell = (
                f'<td width="56" valign="middle" style="width:56px;vertical-align:middle;padding-right:16px;">'
                f'<img src="cid:brand_emblem" width="42" height="42" alt="{_esc(pub_name)}" '
                f'style="display:block;width:42px;height:42px;border:1px solid {E_GOLD_LIGHT};'
                f'border-radius:4px;background-color:{theme_header};">'
                f"</td>"
            )
        else:
            emblem_cell = (
                f'<td width="56" valign="middle" style="width:56px;vertical-align:middle;padding-right:16px;">'
                f'<img src="/static/brand/emblem.png" width="42" height="42" alt="{_esc(pub_name)}" '
                f'onerror="this.style.display=\'none\'" '
                f'style="display:block;width:42px;height:42px;border:1px solid {E_GOLD_LIGHT};'
                f'border-radius:4px;background-color:{theme_header};">'
                f"</td>"
            )
    else:
        emblem_cell = ""

    # Hidden inbox preheader snippet (Top-3 headlines + issue telemetry)
    top_indices = [
        idx for idx in (document.get("top_three") or [])
        if isinstance(idx, int) and 1 <= idx <= len(items)
    ]
    preheader_headlines = [
        str(items[idx - 1].get("headline") or "").strip()
        for idx in (top_indices[:3] if top_indices else list(range(1, min(4, len(items)) + 1)))
    ]
    preheader_headlines = [h for h in preheader_headlines if h]
    preheader_text = f"{pub_name} · {date_cn} · {len(items)} {tr['items_unit']}"
    if preheader_headlines:
        preheader_text += " — " + " | ".join(preheader_headlines)

    # 4-cell tabular metadata telemetry strip (3 cells if weather temp unavailable)
    telemetry_items: list[tuple[str, str]] = [
        (str(tr["kpi_news"]), str(len(items))),
        (str(tr["kpi_images"]), str(img_count)),
        (str(tr["kpi_read"]), f"{reading_min} {tr['kpi_min']}"),
    ]
    if temp_range:
        telemetry_items.append((city_name, temp_range))
    col_pct = f"{100 // len(telemetry_items)}%"
    telemetry_cells: list[str] = []
    for idx_t, (t_label, t_val) in enumerate(telemetry_items):
        is_first = idx_t == 0
        is_last = idx_t == len(telemetry_items) - 1
        pad = "0 10px 0 0" if is_first else ("0 0 0 10px" if is_last else "0 10px")
        border_r = "" if is_last else f"border-right:1px solid {E_RULE};"
        telemetry_cells.append(
            f'<td width="{col_pct}" valign="top" class="meta-cell" '
            f'style="width:{col_pct};vertical-align:top;padding:{pad};{border_r}font-family:{sans_stack};">'
            f'<div style="font-size:10.5px;font-weight:600;color:{E_MUTED};'
            f'letter-spacing:0.4px;text-transform:uppercase;line-height:1.35;">{_esc(t_label)}</div>'
            f'<div style="font-size:14px;font-weight:700;color:{E_INK};'
            f'line-height:1.4;margin-top:2px;font-variant-numeric:tabular-nums;">{_esc(t_val)}</div>'
            f"</td>"
        )
    telemetry_strip_html = (
        f'<tr>'
        f'<td bgcolor="{E_SUBTLE}" class="meta-strip-pad" '
        f'style="background-color:{E_SUBTLE};border-bottom:1px solid {E_RULE};padding:11px 28px;">'
        f'<table role="presentation" width="100%" cellspacing="0" cellpadding="0" border="0" '
        f'style="border-collapse:collapse;"><tr>{"".join(telemetry_cells)}</tr></table>'
        f"</td>"
        f"</tr>"
    )

    # Editorial Opening Greeting
    greeting_text = str(document.get("greeting") or "").strip()
    greeting_html = (
        f'<table role="presentation" width="100%" cellspacing="0" cellpadding="0" border="0" '
        f'style="margin:0 0 22px;border:1px solid {E_RULE};background-color:{E_SUBTLE};border-collapse:collapse;">'
        f"<tr>"
        f'<td width="3" bgcolor="{theme_accent}" style="width:3px;background-color:{theme_accent};font-size:1px;line-height:1px;">&nbsp;</td>'
        f'<td bgcolor="{E_SUBTLE}" style="background-color:{E_SUBTLE};padding:15px 18px;'
        f'font-family:{sans_stack};font-size:14.5px;line-height:{body_lh};color:{E_BODY};{body_extra}">'
        f"{_esc(greeting_text)}</td>"
        f"</tr>"
        f"</table>"
        if greeting_text
        else ""
    )

    # Top-3 Executive Digest Matrix
    top3_rows: list[str] = []
    valid_top3 = [idx for idx in (document.get("top_three") or []) if isinstance(idx, int) and 1 <= idx <= len(items)]
    for rank, idx in enumerate(valid_top3, 1):
        it = items[idx - 1]
        tag = (it.get("tags") or ["ai"])[0]
        dm_top = domain_meta.get(tag) or {}
        default_acc, default_tint = _SECTION_ACCENTS.get(tag, (E_TEAL, E_TEAL_TINT))
        accent = _safe_hex(dm_top.get("accent"), default_acc)
        tint = _safe_hex(dm_top.get("tint"), default_tint)
        sec_title = headings.get(tag, tag)
        sid_top = str((it.get("time_evidence") or {}).get("source_id") or "")
        src_ident_top = str((sources.get(sid_top) or {}).get("primary_identity") or "")
        src_note_html = (
            f'<div style="font-size:11.5px;color:{E_MUTED};'
            f'line-height:1.4;margin-top:3px;">{_esc(src_ident_top)}</div>'
            if src_ident_top
            else ""
        )
        row_border = "" if rank == len(valid_top3) else f"border-bottom:1px solid {E_RULE_SUBTLE};"
        top3_rows.append(
            f"<tr>"
            f'<td width="48" valign="top" bgcolor="{E_PAPER}" '
            f'style="width:48px;vertical-align:top;background-color:{E_PAPER};'
            f'padding:12px 4px 12px 18px;{row_border}">'
            f'<span style="font-family:{serif_stack};font-size:20px;font-weight:700;line-height:1.15;'
            f'color:{theme_accent};font-variant-numeric:tabular-nums;">0{rank}</span>'
            f"</td>"
            f'<td valign="top" bgcolor="{E_PAPER}" '
            f'style="vertical-align:top;background-color:{E_PAPER};'
            f'padding:12px 18px 12px 6px;{row_border}font-family:{sans_stack};">'
            f'<span style="display:inline-block;padding:2px 7px;background-color:{tint};color:{accent};'
            f'font-size:10.5px;font-weight:700;letter-spacing:0.3px;">'
            f"{_esc(sec_title)}</span>"
            f'<div style="font-family:{serif_stack};font-size:15.5px;font-weight:700;color:{E_INK};'
            f'line-height:1.42;margin:5px 0 0;{body_extra}">{_esc(it.get("headline", ""))}</div>'
            f"{src_note_html}"
            f"</td>"
            f"</tr>"
        )
    top3_html = (
        f'<table role="presentation" width="100%" cellspacing="0" cellpadding="0" border="0" '
        f'bgcolor="{E_PAPER}" style="margin:0 0 26px;border:1px solid {E_RULE};'
        f'border-top:2px solid {theme_header};background-color:{E_PAPER};border-collapse:collapse;">'
        f"<tr>"
        f'<td colspan="2" bgcolor="{E_SUBTLE}" style="background-color:{E_SUBTLE};padding:10px 18px;'
        f'border-bottom:1px solid {E_RULE};">'
        f'<span style="display:inline-block;width:7px;height:7px;background-color:{theme_accent};'
        f'margin-right:8px;vertical-align:middle;font-size:1px;line-height:7px;">&nbsp;</span>'
        f'<span style="font-family:{sans_stack};font-size:12px;font-weight:700;letter-spacing:0.7px;'
        f'color:{theme_header};text-transform:uppercase;vertical-align:middle;">{_esc(tr["top_three"])}</span>'
        f"</td>"
        f"</tr>"
        f'{"".join(top3_rows)}'
        f"</table>"
        if top3_rows
        else ""
    )

    # Illustrated Sections & High-Contrast Institutional Article Cards
    sections_html: list[str] = []
    number = 0
    for tag, heading in headings.items():
        if tag not in active_sections:
            continue
        dm = domain_meta.get(tag) or {}
        default_acc, default_tint = _SECTION_ACCENTS.get(tag, (E_TEAL, E_TEAL_TINT))
        accent = _safe_hex(dm.get("accent"), default_acc)
        tint = _safe_hex(dm.get("tint"), default_tint)
        tier_badge = tr["supplement_badge"] if dm.get("tier") == "supplement" else ""
        tier_pill = (
            f' <span style="display:inline-block;padding:2px 7px;background-color:{E_GOLD_TINT};'
            f'border:1px solid {E_GOLD_RULE};color:{E_GOLD_TEXT};font-family:{sans_stack};'
            f'font-size:10.5px;font-weight:700;vertical-align:middle;margin-left:8px;">{_esc(tier_badge)}</span>'
            if tier_badge
            else ""
        )
        group = [x for x in items if (x.get("tags") or [None])[0] == tag]

        # Pure table-based Section Header (ZERO float:right!)
        block: list[str] = [
            f'<table role="presentation" width="100%" cellspacing="0" cellpadding="0" border="0" '
            f'bgcolor="{E_SUBTLE}" style="margin:28px 0 14px;border-top:2px solid {theme_header};'
            f'border-bottom:1px solid {E_RULE};background-color:{E_SUBTLE};border-collapse:collapse;">'
            f"<tr>"
            f'<td valign="middle" bgcolor="{E_SUBTLE}" style="background-color:{E_SUBTLE};'
            f'padding:10px 14px;vertical-align:middle;">'
            f'<span style="display:inline-block;width:8px;height:8px;background-color:{accent};'
            f'margin-right:8px;vertical-align:middle;font-size:1px;line-height:8px;">&nbsp;</span>'
            f'<span style="font-family:{serif_stack};font-size:17px;font-weight:700;color:{E_INK};'
            f'letter-spacing:0.3px;vertical-align:middle;">{_esc(heading)}</span>{tier_pill}'
            f"</td>"
            f'<td align="right" valign="middle" bgcolor="{E_SUBTLE}" style="background-color:{E_SUBTLE};'
            f'padding:10px 14px;vertical-align:middle;text-align:right;font-family:{sans_stack};'
            f'font-size:12px;color:{E_MUTED};white-space:nowrap;font-variant-numeric:tabular-nums;">'
            f"{len(group)} {_esc(tr['items_unit'])}</td>"
            f"</tr>"
            f"</table>"
        ]

        if tag == "sharing" and lang.startswith("zh"):
            block.append(
                f'<table role="presentation" width="100%" cellspacing="0" cellpadding="0" border="0" '
                f'bgcolor="{E_SUBTLE}" style="margin:0 0 12px;border:1px solid {E_RULE};'
                f'background-color:{E_SUBTLE};border-collapse:collapse;">'
                f'<tr><td bgcolor="{E_SUBTLE}" style="background-color:{E_SUBTLE};padding:8px 14px;'
                f'font-family:{sans_stack};font-size:12.5px;line-height:1.6;color:{E_MUTED};">'
                f"X 平台本次未完整覆盖。本期技术分享按原始材料与技术价值筛选，未取得的互动数据不作高赞断言。"
                f"</td></tr></table>"
            )

        if not group and not any(tag in (x.get("tags") or []) for x in items):
            block.append(
                f'<table role="presentation" width="100%" cellspacing="0" cellpadding="0" border="0" '
                f'bgcolor="{E_SUBTLE}" style="margin:0 0 14px;border:1px dashed #CBD5E1;'
                f'background-color:{E_SUBTLE};border-collapse:collapse;">'
                f'<tr><td bgcolor="{E_SUBTLE}" style="background-color:{E_SUBTLE};padding:14px 16px;'
                f'font-family:{sans_stack};font-size:13.5px;line-height:1.6;color:{E_MUTED};">'
                f'{_esc(tr["empty_section"])}</td></tr></table>'
            )

        for x in group:
            number += 1
            sid = str((x.get("time_evidence") or {}).get("source_id") or "")
            src = sources.get(sid) or {}
            src_url = str(src.get("url") or "")
            src_title = str(src.get("title") or "原文")
            src_ident = str(src.get("primary_identity") or "")
            pub_at = str(x.get("published_at") or "")

            ev_label = str(x.get("evidence_label") or "")
            if x.get("ongoing"):
                ev_label += " · 仍在发酵"
            time_note = str(x.get("publication_time_note") or "")

            # Official hero image row (CID in email mode, assets/{day}/... in preview mode)
            hero_rows = ""
            m_info = media.get(sid)
            if m_info:
                img_src = f"cid:{m_info['cid']}" if mode == "email" else m_info["preview_rel"]
                hero_rows = (
                    f'<tr><td bgcolor="{E_INK}" style="background-color:{E_INK};padding:0;line-height:0;font-size:0;">'
                    f'<img src="{_esc(img_src)}" width="622" alt="{_esc(x.get("headline", ""))}" '
                    f'style="display:block;width:100%;max-width:622px;max-height:360px;height:auto;border:0;">'
                    f"</td></tr>"
                    f'<tr><td bgcolor="{E_SUBTLE}" style="background-color:{E_SUBTLE};padding:7px 20px;'
                    f'border-bottom:1px solid {E_RULE_SUBTLE};font-family:{sans_stack};font-size:11.5px;'
                    f'color:{E_MUTED};line-height:1.45;">'
                    f'{_esc(tr["evidence_photo"])} &middot; {_esc(m_info.get("credit") or src_ident)}'
                    f"</td></tr>"
                )

            facts_text = " ".join(str(f.get("text", "")).strip() for f in (x.get("facts") or []))
            time_note_html = (
                f'<div style="margin-top:4px;font-size:11.5px;color:{E_MUTED};">{_esc(time_note)}</div>'
                if time_note
                else ""
            )

            importance_box = _render_callout_box(
                label=str(tr["importance"]),
                text=str(x.get("importance", "")),
                bar_color=theme_accent,
                label_color=analysis_label_color,
                bg_color=E_GOLD_TINT,
                sans_stack=sans_stack,
                line_height=analysis_lh,
                body_extra=body_extra,
                margin_top=13,
            )

            rel_note = str(x.get("relevance_note") or "").strip()
            rel_box = (
                _render_callout_box(
                    label=str(tr["relevance"]),
                    text=rel_note,
                    bar_color=theme_header,
                    label_color=theme_header,
                    bg_color=E_INDIGO_TINT,
                    sans_stack=sans_stack,
                    line_height=analysis_lh,
                    body_extra=body_extra,
                    margin_top=10,
                )
                if rel_note
                else ""
            )

            watch_box = (
                ""
                if policy.get("reading_style") == "brief"
                else _render_callout_box(
                    label=str(tr["watch"]),
                    text=str(x.get("watch", "")),
                    bar_color=E_TEAL,
                    label_color=E_TEAL,
                    bg_color=E_TEAL_TINT,
                    sans_stack=sans_stack,
                    line_height=analysis_lh,
                    body_extra=body_extra,
                    margin_top=10,
                )
            )

            block.append(
                f'<table role="presentation" width="100%" cellspacing="0" cellpadding="0" border="0" '
                f'bgcolor="{E_PAPER}" style="margin:0 0 18px;border:1px solid {E_RULE};'
                f'background-color:{E_PAPER};border-collapse:collapse;">'
                f"{hero_rows}"
                f"<tr>"
                f'<td bgcolor="{E_PAPER}" style="background-color:{E_PAPER};padding:18px 20px 18px;font-family:{sans_stack};">'
                f'<div style="margin:0 0 9px;">'
                f'<span style="display:inline-block;padding:2px 8px;background-color:{theme_header};'
                f'color:#FFFFFF;font-size:11.5px;font-weight:700;'
                f'letter-spacing:0.5px;font-variant-numeric:tabular-nums;margin-right:6px;">{number:02d}</span>'
                f'<span style="display:inline-block;padding:2px 8px;background-color:{tint};'
                f'color:{accent};font-size:11.5px;font-weight:700;">'
                f"{_esc(ev_label)}</span>"
                f"</div>"
                f'<h4 style="margin:0 0 9px;font-family:{serif_stack};font-size:18px;font-weight:700;'
                f'line-height:1.4;color:{E_INK};{body_extra}">{_esc(x.get("headline", ""))}</h4>'
                f'<div style="font-size:12px;color:{E_MUTED};line-height:1.55;'
                f'padding-bottom:11px;border-bottom:1px solid {E_RULE_SUBTLE};'
                f'overflow-wrap:break-word;word-wrap:break-word;">'
                f'{_esc(tr["source_prefix"])}'
                f'<a href="{_esc(src_url)}" target="_blank" rel="noopener noreferrer" '
                f'style="color:{theme_header};text-decoration:underline;font-weight:600;">{_esc(src_title)}</a>'
                f' &nbsp;|&nbsp; {_esc(src_ident)} &nbsp;|&nbsp; '
                f'<span style="font-variant-numeric:tabular-nums;">{_esc(pub_at)}</span>'
                f"{time_note_html}"
                f"</div>"
                f'<div style="margin:13px 0 0;">'
                f'<div style="font-size:11.5px;font-weight:700;color:{E_INK};'
                f'letter-spacing:0.6px;text-transform:uppercase;margin:0 0 5px;">{_esc(tr["facts"])}</div>'
                f'<p style="margin:0;font-size:14.5px;line-height:{body_lh};'
                f'color:{E_BODY};{body_extra}">{_esc(facts_text)}</p>'
                f"</div>"
                f"{importance_box}{rel_box}{watch_box}"
                f"</td>"
                f"</tr>"
                f"</table>"
            )
        sections_html.append("\n".join(block))

    # Optional Personalization Modules (Private Action Checklist + Weather Commute Dashboard)
    personal_html = ""
    if personal_cfg.get("enabled", True):
        if personal_cfg.get("enable_local_todo", True) and document.get("todo"):
            todo_inner = _render_todo_block(
                str(document.get("todo", "")),
                sans_stack=sans_stack,
                line_height=analysis_lh,
                body_extra=body_extra,
            )
            personal_html += (
                f'<table role="presentation" width="100%" cellspacing="0" cellpadding="0" border="0" '
                f'bgcolor="{E_PAPER}" style="margin:26px 0 20px;border:1px solid {E_RULE};'
                f'border-top:2px solid {theme_header};background-color:{E_PAPER};border-collapse:collapse;">'
                f"<tr>"
                f'<td bgcolor="{E_SUBTLE}" style="background-color:{E_SUBTLE};padding:11px 18px;'
                f'border-bottom:1px solid {E_RULE};">'
                f'<span style="display:inline-block;width:7px;height:7px;background-color:{theme_accent};'
                f'margin-right:8px;vertical-align:middle;font-size:1px;line-height:7px;">&nbsp;</span>'
                f'<span style="font-family:{serif_stack};font-size:16px;font-weight:700;color:{E_INK};'
                f'vertical-align:middle;">{_esc(tr["todo_title"])}</span>'
                f"</td>"
                f"</tr>"
                f"<tr>"
                f'<td bgcolor="{E_PAPER}" style="background-color:{E_PAPER};padding:14px 20px 16px;font-family:{sans_stack};">'
                f"{todo_inner}"
                f"</td>"
                f"</tr>"
                f"</table>"
            )
        if weather_enabled and weather:
            personal_html += _render_weather_card(
                weather,
                theme_accent=theme_accent,
                theme_header=theme_header,
                loc=tr,
                typo=typo,
            )

    # Editorial Closing
    closing_text = str(document.get("closing") or "").strip()
    closing_html = (
        f'<table role="presentation" width="100%" cellspacing="0" cellpadding="0" border="0" '
        f'bgcolor="{E_SUBTLE}" style="margin:24px 0 22px;border-top:1px solid {E_RULE};'
        f'border-bottom:1px solid {E_RULE};background-color:{E_SUBTLE};border-collapse:collapse;">'
        f'<tr><td align="center" bgcolor="{E_SUBTLE}" style="background-color:{E_SUBTLE};padding:15px 20px;'
        f'text-align:center;font-family:{serif_stack};font-size:14.5px;line-height:1.72;color:{E_BODY};'
        f'{body_extra}">{_esc(closing_text)}</td></tr></table>'
        if closing_text
        else ""
    )

    # Verified Primary Sources Appendix
    used_ids: set[str] = set()
    for sid in weather.get("source_ids") or []:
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

    source_lis: list[str] = []
    for sid in sorted(used_ids):
        s = sources.get(sid) or {}
        source_lis.append(
            f'<li style="margin:4px 0;font-size:12px;line-height:1.6;'
            f'color:{E_MUTED};overflow-wrap:anywhere;word-break:break-word;">'
            f'<a href="{_esc(s.get("url", ""))}" target="_blank" rel="noopener noreferrer" '
            f'style="color:{theme_header};text-decoration:underline;">{_esc(s.get("title", sid))}</a>'
            f' (<span style="font-variant-numeric:tabular-nums;">{_esc(tr["fetched_at"])} '
            f'{_esc(s.get("fetched_at", ""))}</span>)</li>'
        )
    sources_html = (
        f'<table role="presentation" width="100%" cellspacing="0" cellpadding="0" border="0" '
        f'style="margin:20px 0 0;border-top:2px solid {theme_header};border-collapse:collapse;">'
        f'<tr><td style="padding:14px 0 0;font-family:{sans_stack};">'
        f'<div style="font-family:{serif_stack};font-size:14px;font-weight:700;color:{E_INK};'
        f'margin:0 0 8px;">{_esc(tr["sources_title"])}</div>'
        f'<ul style="margin:0;padding-left:18px;overflow-wrap:anywhere;word-break:break-word;">'
        f'{"".join(source_lis)}</ul>'
        f"</td></tr></table>"
    )

    # Optional Commercial Footer
    footer_html = (
        f'<table role="presentation" width="100%" cellspacing="0" cellpadding="0" border="0" '
        f'style="margin:18px 0 0;border-top:1px solid {E_RULE};border-collapse:collapse;">'
        f'<tr><td align="center" style="padding:14px 8px 0;text-align:center;font-family:{sans_stack};'
        f'font-size:11.5px;line-height:1.6;color:{E_MUTED};">{_esc(footer_note)}</td></tr></table>'
        if footer_note
        else ""
    )

    date_line = f"{_esc(date_cn)} &nbsp;&middot;&nbsp; {_esc(weekday_cn)}" if weekday_cn else _esc(date_cn)

    return f"""<!doctype html>
<html lang="{_esc(tr['html_lang'])}" xmlns="http://www.w3.org/1999/xhtml">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1.0">
  <meta http-equiv="X-UA-Compatible" content="IE=edge">
  <meta name="x-apple-disable-message-reformatting">
  <meta name="format-detection" content="telephone=no,date=no,address=no,email=no">
  <meta name="color-scheme" content="light only">
  <meta name="supported-color-schemes" content="light only">
  <title>{_esc(pub_name)}｜{_esc(day)}</title>
  <style type="text/css">
    :root {{ color-scheme: light only; }}
    body, table, td, p, a {{ -webkit-text-size-adjust: 100%; -ms-text-size-adjust: 100%; }}
    table, td {{ mso-table-lspace: 0pt; mso-table-rspace: 0pt; }}
    img {{ -ms-interpolation-mode: bicubic; border: 0; outline: none; text-decoration: none; max-width: 100%; height: auto; }}
    body {{ margin: 0; padding: 0; background-color: {E_CANVAS}; color: {E_BODY}; font-family: {sans_stack}; -webkit-font-smoothing: antialiased; }}
    a {{ color: {theme_header}; }}
    @media only screen and (max-width: 620px) {{
      .outer-pad {{ padding: 8px 4px !important; }}
      .mobile-pad {{ padding: 18px 14px !important; }}
      .meta-strip-pad {{ padding: 10px 14px !important; }}
      .masthead-title {{ font-size: 24px !important; }}
      .stack-col {{ display: block !important; width: 100% !important; box-sizing: border-box !important; }}
      .stack-gap {{ display: block !important; width: 100% !important; height: 10px !important; }}
      .meta-cell {{ display: inline-block !important; width: 46% !important; box-sizing: border-box !important; padding: 4px 8px 4px 0 !important; border-right: 0 !important; }}
    }}
  </style>
</head>
<body bgcolor="{E_CANVAS}" style="margin:0;padding:0;background-color:{E_CANVAS};color:{E_BODY};font-family:{sans_stack};">
  <div style="display:none;max-height:0;overflow:hidden;font-size:1px;line-height:1px;color:{E_CANVAS};mso-hide:all;">
    {_esc(preheader_text)}&zwnj;&nbsp;&zwnj;&nbsp;&zwnj;&nbsp;&zwnj;&nbsp;&zwnj;&nbsp;&zwnj;&nbsp;&zwnj;&nbsp;&zwnj;&nbsp;
  </div>
  <table role="presentation" width="100%" cellspacing="0" cellpadding="0" border="0" bgcolor="{E_CANVAS}" style="width:100%;background-color:{E_CANVAS};margin:0;padding:0;border-collapse:collapse;">
    <tr>
      <td align="center" bgcolor="{E_CANVAS}" class="outer-pad" style="background-color:{E_CANVAS};padding:22px 12px;">
        <!--[if mso]>
        <table role="presentation" align="center" width="{E_MAX_WIDTH}" cellspacing="0" cellpadding="0" border="0" style="width:{E_MAX_WIDTH}px;border-collapse:collapse;">
        <tr><td style="padding:0;">
        <![endif]-->
        <table role="presentation" align="center" width="100%" cellspacing="0" cellpadding="0" border="0" bgcolor="{E_PAPER}" style="width:100%;max-width:{E_MAX_WIDTH}px;margin:0 auto;background-color:{E_PAPER};border:1px solid {E_RULE};border-collapse:collapse;">
          <!-- Top 3px Burnished Gold Masthead Rule -->
          <tr>
            <td height="3" bgcolor="{theme_accent}" style="height:3px;line-height:3px;font-size:1px;background-color:{theme_accent};">&nbsp;</td>
          </tr>
          <!-- Deep Indigo Institutional Masthead -->
          <tr>
            <td bgcolor="{theme_header}" class="mobile-pad" style="background-color:{theme_header};padding:24px 28px 22px;">
              <table role="presentation" width="100%" cellspacing="0" cellpadding="0" border="0" style="border-collapse:collapse;">
                <tr>
                  {emblem_cell}
                  <td valign="middle" style="vertical-align:middle;font-family:{sans_stack};">
                    <div style="font-size:10.5px;font-weight:700;letter-spacing:2px;color:{E_GOLD_LIGHT};text-transform:uppercase;line-height:1.4;">
                      {_esc(tr['masthead_kicker'])}
                    </div>
                    <h1 class="masthead-title" style="margin:5px 0 5px;font-family:{serif_stack};font-size:30px;font-weight:700;line-height:1.22;letter-spacing:1.4px;color:#FFFFFF;">
                      {_esc(pub_name)}
                    </h1>
                    <div style="font-size:13px;color:#CBD5E1;line-height:1.45;font-variant-numeric:tabular-nums;">
                      {date_line}
                    </div>
                  </td>
                </tr>
              </table>
            </td>
          </tr>
          <!-- Bottom 2px Burnished Gold Masthead Rule -->
          <tr>
            <td height="2" bgcolor="{theme_accent}" style="height:2px;line-height:2px;font-size:1px;background-color:{theme_accent};">&nbsp;</td>
          </tr>
          <!-- 4-Cell Institutional Metadata Telemetry Strip -->
          {telemetry_strip_html}
          <!-- Main Broadsheet Body -->
          <tr>
            <td bgcolor="{E_PAPER}" class="mobile-pad" style="background-color:{E_PAPER};padding:24px 28px 28px;">
              {greeting_html}
              {top3_html}
              {''.join(sections_html)}
              {personal_html}
              {closing_html}
              {sources_html}
              {footer_html}
            </td>
          </tr>
          <!-- Closing Institutional Rule -->
          <tr>
            <td height="3" bgcolor="{theme_header}" style="height:3px;line-height:3px;font-size:1px;background-color:{theme_header};">&nbsp;</td>
          </tr>
        </table>
        <!--[if mso]>
        </td></tr>
        </table>
        <![endif]-->
      </td>
    </tr>
  </table>
</body>
</html>
"""
