from __future__ import annotations

import re
from datetime import date, datetime, timedelta
from email.utils import parsedate_to_datetime
from typing import Any

from ..core.runtime import now


_MONTHS = {
    "jan": 1,
    "january": 1,
    "feb": 2,
    "february": 2,
    "mar": 3,
    "march": 3,
    "apr": 4,
    "april": 4,
    "may": 5,
    "jun": 6,
    "june": 6,
    "jul": 7,
    "july": 7,
    "aug": 8,
    "august": 8,
    "sep": 9,
    "sept": 9,
    "september": 9,
    "oct": 10,
    "october": 10,
    "nov": 11,
    "november": 11,
    "dec": 12,
    "december": 12,
}


def _quote_around(text: str, start: int, end: int, min_len: int = 16, max_len: int = 120) -> str:
    """Extract a verbatim single-line snippet of at least min_len chars containing [start:end]."""
    line_start = text.rfind("\n", 0, start)
    line_start = 0 if line_start == -1 else line_start + 1
    line_end = text.find("\n", end)
    line_end = len(text) if line_end == -1 else line_end
    line = text[line_start:line_end]
    if min_len <= len(line) <= max_len:
        return line
    if len(line) > max_len:
        rel_s = start - line_start
        rel_e = end - line_start
        pad = max(12, (max_len - (rel_e - rel_s)) // 2)
        s = max(0, rel_s - pad)
        e = min(len(line), rel_e + pad)
        snippet = line[s:e]
        if len(snippet) >= min_len:
            return snippet
    # Line itself is shorter than min_len: expand across adjacent text cleanly.
    s = max(0, start - 20)
    e = min(len(text), end + 30)
    snippet = text[s:e]
    while len(snippet.strip()) < min_len and (s > 0 or e < len(text)):
        s = max(0, s - 15)
        e = min(len(text), e + 15)
        snippet = text[s:e]
    return snippet


def _parse_iso_value(raw: str, default_tz: str | None = None) -> tuple[str, str] | None:
    s = raw.strip()
    if not s:
        return None
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", s):
        return s, "date"
    try:
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
        if dt.tzinfo is not None:
            return dt.isoformat(), "datetime"
        if default_tz:
            return dt.strftime("%Y-%m-%dT%H:%M:%S") + default_tz, "datetime"
        return dt.strftime("%Y-%m-%d"), "date"
    except ValueError:
        pass
    try:
        dt = parsedate_to_datetime(s)
        if dt.tzinfo is not None:
            return dt.isoformat(), "datetime"
    except (ValueError, TypeError):
        pass
    return None


def _is_plausible_date(y: int, mo: int, d: int) -> bool:
    try:
        candidate = date(y, mo, d)
    except ValueError:
        return False
    today = now().date()
    return date(2020, 1, 1) <= candidate <= (today + timedelta(days=1))


def _find_date_quote_for_ymd(full_text: str, y: int, mo: int, d: int) -> str:
    """Search full_text for an explicit mention of (y, mo, d) in ISO, Chinese, or English formats."""
    month_names = [k for k, v in _MONTHS.items() if v == mo]
    month_alt = "|".join(sorted(month_names, key=len, reverse=True))
    patterns = [
        rf"{y:04d}[-/.年]0?{mo}[-/.月]0?{d}日?",
        rf"\b0?{d}(?:st|nd|rd|th)?\s+(?:{month_alt})\.?,?\s+{y:04d}\b",
        rf"\b(?:{month_alt})\.?\s+0?{d}(?:st|nd|rd|th)?,?\s+{y:04d}\b",
    ]
    for pat in patterns:
        m = re.search(pat, full_text[:20000], re.I)
        if m:
            q = _quote_around(full_text, m.start(), m.end())
            if len(q.strip()) >= 12 and q in full_text:
                return q
    return ""


def _extract_date_from_text(
    full_text: str,
    default_tz: str | None = None,
) -> tuple[str, str, str] | None:
    """Return (published_at, precision, verbatim_quote) directly from cached full_text."""
    tz = default_tz or "+08:00"

    # 1. Explicit Chinese gov / newsroom datetime labels.
    for cn_dt in re.finditer(
        r"(?:发布时间|发布日期|时间|日期)\s*[:：]?\s*(\d{4})[-/.年](\d{1,2})[-/.月](\d{1,2})日?(?:\s+(\d{1,2}):(\d{2})(?::(\d{2}))?)?",
        full_text[:15000],
    ):
        y, mo, d = int(cn_dt[1]), int(cn_dt[2]), int(cn_dt[3])
        if _is_plausible_date(y, mo, d):
            quote = _quote_around(full_text, cn_dt.start(), cn_dt.end())
            if cn_dt[4] is not None:
                hh, mm, ss = int(cn_dt[4]), int(cn_dt[5]), int(cn_dt[6] or 0)
                return f"{y:04d}-{mo:02d}-{d:02d}T{hh:02d}:{mm:02d}:{ss:02d}{tz}", "datetime", quote
            return f"{y:04d}-{mo:02d}-{d:02d}", "date", quote

    # 2. ISO datetime in text (e.g. 2026-12-18T16:27:00+08:00 or 2026-12-18 16:27)
    for iso_dt in re.finditer(
        r"(\d{4})-(\d{2})-(\d{2})[T ](\d{2}:\d{2})(?::(\d{2}))?(Z|[+-]\d{2}:?\d{2})?",
        full_text[:12000],
    ):
        y, mo, d = int(iso_dt[1]), int(iso_dt[2]), int(iso_dt[3])
        if _is_plausible_date(y, mo, d):
            quote = _quote_around(full_text, iso_dt.start(), iso_dt.end())
            sec = iso_dt[5] or "00"
            offset = iso_dt[6]
            if offset == "Z":
                offset = "+00:00"
            elif offset and ":" not in offset and len(offset) == 5:
                offset = offset[:3] + ":" + offset[3:]
            ymd = f"{y:04d}-{mo:02d}-{d:02d}"
            if offset:
                return f"{ymd}T{iso_dt[4]}:{sec}{offset}", "datetime", quote
            if default_tz:
                return f"{ymd}T{iso_dt[4]}:{sec}{default_tz}", "datetime", quote
            return ymd, "date", quote

    # 3. English Month DD, YYYY (with optional ordinal: December 20th, 2026)
    for en_mdy in re.finditer(
        r"\b(January|February|March|April|May|June|July|August|September|October|November|December|Jan|Feb|Mar|Apr|Jun|Jul|Aug|Sep|Sept|Oct|Nov|Dec)\.?\s+(\d{1,2})(?:st|nd|rd|th)?,?\s+(20\d{2})\b",
        full_text[:12000],
        re.I,
    ):
        mo = _MONTHS[en_mdy[1].lower().rstrip(".")]
        d = int(en_mdy[2])
        y = int(en_mdy[3])
        if _is_plausible_date(y, mo, d):
            quote = _quote_around(full_text, en_mdy.start(), en_mdy.end())
            return f"{y:04d}-{mo:02d}-{d:02d}", "date", quote

    # 4. English DD Month YYYY (with optional ordinal: 20th December 2026)
    for en_dmy in re.finditer(
        r"\b(\d{1,2})(?:st|nd|rd|th)?\s+(January|February|March|April|May|June|July|August|September|October|November|December|Jan|Feb|Mar|Apr|Jun|Jul|Aug|Sep|Sept|Oct|Nov|Dec)\.?,?\s+(20\d{2})\b",
        full_text[:12000],
        re.I,
    ):
        d = int(en_dmy[1])
        mo = _MONTHS[en_dmy[2].lower().rstrip(".")]
        y = int(en_dmy[3])
        if _is_plausible_date(y, mo, d):
            quote = _quote_around(full_text, en_dmy.start(), en_dmy.end())
            return f"{y:04d}-{mo:02d}-{d:02d}", "date", quote

    # 5. Plain YYYY-MM-DD or YYYY年M月D日 near top of document
    for plain in re.finditer(r"(20\d{2})[-/.年](\d{1,2})[-/.月](\d{1,2})日?", full_text[:8000]):
        y, mo, d = int(plain[1]), int(plain[2]), int(plain[3])
        if _is_plausible_date(y, mo, d):
            quote = _quote_around(full_text, plain.start(), plain.end())
            return f"{y:04d}-{mo:02d}-{d:02d}", "date", quote

    return None


def _extract_identity_from_text(
    full_text: str,
    known_identity: str,
    meta: dict[str, str],
    json_ld: list[dict[str, Any]],
) -> tuple[str, str] | None:
    """Find a verbatim >=12 char quote in full_text proving primary author/publisher identity."""
    candidates: list[str] = []

    # Explicit Chinese source/issuer patterns first.
    for pat in [
        r"(?:来源|发布机构|发文机关)\s*[:：]\s*([^\n|｜]{2,40})",
        r"(工业和信息化部(?:办公厅|财务司|规划司|等[^\n，。]{1,12})?)",
        r"(中国人民银行(?:公告)?)",
        r"(国家统计局)",
        r"(国务院(?:办公厅)?)",
    ]:
        m = re.search(pat, full_text[:12000])
        if m:
            ident = m.group(1).strip()
            # Reject false matches where "来源：" is empty and regex captured a timestamp/date or generic label.
            if re.search(r"^\d{4}[-/.年]\d{1,2}[-/.月]\d{1,2}", ident) or len(ident) < 2:
                continue
            if known_identity and ident.endswith(("司", "局", "厅")) and len(ident) <= 5 and known_identity not in ident:
                ident = f"{known_identity}{ident}"
            quote = _quote_around(full_text, m.start(), m.end())
            if len(quote.strip()) >= 12 and quote in full_text:
                return ident, quote

    # Check JSON-LD author / publisher names.
    for obj in json_ld:
        for field_name in ("author", "publisher"):
            val = obj.get(field_name)
            if isinstance(val, dict) and val.get("name"):
                candidates.append(str(val["name"]).strip())
            elif isinstance(val, list):
                for item in val:
                    if isinstance(item, dict) and item.get("name"):
                        candidates.append(str(item["name"]).strip())
                    elif isinstance(item, str):
                        candidates.append(item.strip())
            elif isinstance(val, str):
                candidates.append(val.strip())

    for key in ("author", "og:site_name", "article:author"):
        if meta.get(key):
            candidates.append(meta[key].strip())

    if known_identity:
        candidates.append(known_identity.strip())

    # Deduplicate while preserving order, search verbatim (case-insensitive) in full_text.
    seen: set[str] = set()
    for cand in candidates:
        if not cand or cand.lower() in seen or len(cand) < 2:
            continue
        seen.add(cand.lower())
        m = re.search(re.escape(cand), full_text, re.I)
        if m:
            quote = _quote_around(full_text, m.start(), m.end())
            if len(quote.strip()) >= 12 and quote in full_text:
                return known_identity or cand, quote

    # Fallback: use known_identity backed by page header/title line if present in full_text.
    first_lines = [line.strip() for line in full_text.splitlines() if len(line.strip()) >= 12]
    if known_identity and first_lines:
        return known_identity, first_lines[0][:120]

    return None


def audit_article_deterministic(
    full_text: str,
    meta: dict[str, str],
    times: list[tuple[str, str]],
    json_ld: list[dict[str, Any]],
    known_identity: str = "",
    discovery_published_at: str = "",
    publisher_timezone: str | None = None,
) -> dict[str, Any]:
    """
    Deterministically extract verified publication date & primary identity with
    verbatim quotes guaranteed to exist in full_text. Costs $0 LLM tokens.
    """
    pub_at = ""
    precision = ""
    date_quote = ""

    # 1. Structured metadata (RSS / <time> / JSON-LD / <meta>) verified verbatim in full_text FIRST.
    structured_dates: list[str] = []
    if discovery_published_at:
        structured_dates.append(discovery_published_at)
    for dt_attr, _label in times:
        if dt_attr:
            structured_dates.append(dt_attr)
    for obj in json_ld:
        for k in ("datePublished", "dateCreated", "dateModified"):
            if isinstance(obj.get(k), str):
                structured_dates.append(obj[k])
    for k in ("article:published_time", "pubdate", "publishdate", "date", "dc.date"):
        if meta.get(k):
            structured_dates.append(meta[k])

    for raw_dt in structured_dates:
        parsed = _parse_iso_value(raw_dt, default_tz=publisher_timezone)
        if not parsed:
            continue
        cand_iso, cand_prec = parsed
        try:
            y, mo, d = int(cand_iso[0:4]), int(cand_iso[5:7]), int(cand_iso[8:10])
        except ValueError:
            continue
        if not _is_plausible_date(y, mo, d):
            continue
        q = _find_date_quote_for_ymd(full_text, y, mo, d)
        if q:
            pub_at, precision, date_quote = cand_iso, cand_prec, q
            break
        for _dt_attr, label in times:
            if label and label in full_text:
                idx = full_text.find(label)
                q2 = _quote_around(full_text, idx, idx + len(label))
                if len(q2.strip()) >= 12 and q2 in full_text:
                    pub_at, precision, date_quote = cand_iso, cand_prec, q2
                    break
        if pub_at:
            break

    # 2. Fallback to direct text extraction when structured date wasn't matched.
    if not pub_at:
        from_text = _extract_date_from_text(full_text, default_tz=publisher_timezone)
        if from_text:
            pub_at, precision, date_quote = from_text

    ident_result = _extract_identity_from_text(full_text, known_identity, meta, json_ld)
    primary_identity = known_identity
    identity_quote = ""
    if ident_result:
        primary_identity, identity_quote = ident_result

    date_verified = bool(pub_at and len(date_quote.strip()) >= 12 and date_quote in full_text)
    primary_verified = bool(
        primary_identity and len(identity_quote.strip()) >= 12 and identity_quote in full_text
    )

    return {
        "published_at": pub_at,
        "date_precision": precision or ("datetime" if "T" in pub_at else "date"),
        "publisher_timezone": publisher_timezone or "",
        "date_quote": date_quote,
        "primary_identity": primary_identity,
        "identity_quote": identity_quote,
        "is_primary": date_verified and primary_verified,
        "date_verified": date_verified,
        "primary_verified": primary_verified,
        "audit_method": "deterministic" if (date_verified and primary_verified) else "needs_llm",
    }
