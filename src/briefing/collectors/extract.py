from __future__ import annotations

import html
import json
import re
from dataclasses import dataclass, field
from html.parser import HTMLParser
from typing import Any


_SKIP_TAGS = {"script", "style", "noscript", "svg", "template", "iframe"}
_CHROME_TAGS = {"nav", "header", "footer", "aside", "form", "menu"}
_BLOCK_TAGS = {
    "p",
    "div",
    "br",
    "li",
    "h1",
    "h2",
    "h3",
    "h4",
    "h5",
    "h6",
    "article",
    "section",
    "main",
    "time",
    "tr",
    "td",
    "th",
    "blockquote",
    "pre",
}
_MAIN_ATTR_RE = re.compile(
    r"(?:article|content|post|entry|story|trs_editor|pages_content|con_con|zoom|detail|main)",
    re.I,
)
_NOISE_ATTR_RE = re.compile(
    r"(?:nav|menu|footer|header|sidebar|breadcrumb|cookie|banner|popup|modal|comment|related|recommend|share)",
    re.I,
)


_IMG_NOISE_RE = re.compile(
    r"(?:logo|icon|avatar|favicon|sprite|pixel|tracking|spacer|badge|emoji|gravatar|1x1|dayin|print|share|weibo|wechat|qrcode|erweima|arrow|button|btn|\.svg(?:\?|$)|data:)",
    re.I,
)


@dataclass
class ExtractedPage:
    title: str = ""
    full_text: str = ""
    main_text: str = ""
    links: list[tuple[str, str]] = field(default_factory=list)
    main_links: list[tuple[str, str]] = field(default_factory=list)
    meta: dict[str, str] = field(default_factory=dict)
    times: list[tuple[str, str]] = field(default_factory=list)
    json_ld: list[dict[str, Any]] = field(default_factory=list)
    hero_image_url: str = ""
    content_images: list[str] = field(default_factory=list)


class _PageParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=False)
        self.full_parts: list[str] = []
        self.main_parts: list[str] = []
        self.focused_parts: list[str] = []
        self.titles: list[str] = []
        self.links: list[tuple[str, str]] = []
        self.main_links: list[tuple[str, str]] = []
        self.meta: dict[str, str] = {}
        self.times: list[tuple[str, str]] = []
        self.json_ld_raw: list[str] = []
        self.content_images: list[str] = []

        self._skip_depth = 0
        self._chrome_depth = 0
        self._focus_depth = 0
        self._in_title = False
        self._in_json_ld = False
        self._json_ld_buf: list[str] = []
        self._in_anchor = False
        self._anchor_href = ""
        self._anchor_buf: list[str] = []
        self._in_time = False
        self._time_dt = ""
        self._time_buf: list[str] = []
        self._tag_stack: list[tuple[str, bool, bool]] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        tag = tag.lower()
        attr_map = {k.lower(): (v or "") for k, v in attrs}

        if tag == "meta":
            key = (attr_map.get("property") or attr_map.get("name") or "").strip().lower()
            content = attr_map.get("content", "").strip()
            if key and content and key not in self.meta:
                self.meta[key] = html.unescape(content)
            return

        if tag == "script":
            self._skip_depth += 1
            if "ld+json" in attr_map.get("type", "").lower():
                self._in_json_ld = True
                self._json_ld_buf = []
            return

        if tag in _SKIP_TAGS:
            self._skip_depth += 1
            return

        if tag == "title":
            self._in_title = True

        if tag == "a" and attr_map.get("href"):
            self._in_anchor = True
            self._anchor_href = attr_map["href"].strip()
            self._anchor_buf = []

        if tag == "time":
            self._in_time = True
            self._time_dt = attr_map.get("datetime", "").strip()
            self._time_buf = []

        if tag == "img" and self._chrome_depth == 0:
            src_img = (attr_map.get("src") or attr_map.get("data-src") or "").strip()
            if src_img and not _IMG_NOISE_RE.search(src_img):
                w_raw = attr_map.get("width", "").rstrip("px")
                h_raw = attr_map.get("height", "").rstrip("px")
                too_small = (w_raw.isdigit() and int(w_raw) < 120) or (h_raw.isdigit() and int(h_raw) < 80)
                if not too_small and src_img not in self.content_images:
                    self.content_images.append(src_img)

        id_cls = f"{attr_map.get('id', '')} {attr_map.get('class', '')}".strip()
        is_chrome = tag in _CHROME_TAGS or (
            tag in {"div", "section", "ul"} and bool(_NOISE_ATTR_RE.search(id_cls))
        )
        is_focus = tag in {"article", "main"} or (
            tag in {"div", "section"}
            and bool(_MAIN_ATTR_RE.search(id_cls))
            and not is_chrome
        )
        if is_chrome:
            self._chrome_depth += 1
        if is_focus:
            self._focus_depth += 1
        self._tag_stack.append((tag, is_chrome, is_focus))

        if tag in _BLOCK_TAGS:
            self.full_parts.append("\n")
            if self._chrome_depth == 0:
                self.main_parts.append("\n")
            if self._focus_depth > 0 and self._chrome_depth == 0:
                self.focused_parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        tag = tag.lower()
        if tag == "script":
            if self._in_json_ld:
                self.json_ld_raw.append("".join(self._json_ld_buf).strip())
                self._in_json_ld = False
                self._json_ld_buf = []
            self._skip_depth = max(0, self._skip_depth - 1)
            return

        if tag in _SKIP_TAGS:
            self._skip_depth = max(0, self._skip_depth - 1)
            return

        if tag == "title":
            self._in_title = False

        if tag == "a" and self._in_anchor:
            anchor_text = _compact_inline("".join(self._anchor_buf))
            pair = (self._anchor_href, anchor_text[:200])
            self.links.append(pair)
            if self._chrome_depth == 0:
                self.main_links.append(pair)
            self._in_anchor = False
            self._anchor_href = ""
            self._anchor_buf = []

        if tag == "time" and self._in_time:
            label = _compact_inline("".join(self._time_buf))
            self.times.append((self._time_dt, label[:120]))
            self._in_time = False
            self._time_dt = ""
            self._time_buf = []

        # Pop matching tag safely even for malformed HTML.
        for idx in range(len(self._tag_stack) - 1, -1, -1):
            t, is_chrome, is_focus = self._tag_stack[idx]
            if t == tag:
                for _, c, f in self._tag_stack[idx:]:
                    if c:
                        self._chrome_depth = max(0, self._chrome_depth - 1)
                    if f:
                        self._focus_depth = max(0, self._focus_depth - 1)
                del self._tag_stack[idx:]
                break

    def handle_data(self, data: str) -> None:
        if self._in_json_ld:
            self._json_ld_buf.append(data)
            return
        if self._skip_depth > 0:
            return
        unescaped = html.unescape(data)
        self.full_parts.append(unescaped)
        if self._chrome_depth == 0:
            self.main_parts.append(unescaped)
        if self._focus_depth > 0 and self._chrome_depth == 0:
            self.focused_parts.append(unescaped)
        if self._in_title:
            self.titles.append(unescaped)
        if self._in_anchor:
            self._anchor_buf.append(unescaped)
        if self._in_time:
            self._time_buf.append(unescaped)

    def handle_entityref(self, name: str) -> None:
        self.handle_data(f"&{name};")

    def handle_charref(self, name: str) -> None:
        self.handle_data(f"&#{name};")


def _compact_inline(text: str) -> str:
    return re.sub(r"\s+", " ", html.unescape(text)).strip()


def _normalize_lines(parts: list[str]) -> str:
    raw = "".join(parts)
    lines = [re.sub(r"[ \t\u00a0]+", " ", line).strip() for line in raw.splitlines()]
    cleaned: list[str] = []
    prev_empty = False
    for line in lines:
        if not line:
            if not prev_empty and cleaned:
                cleaned.append("")
            prev_empty = True
        else:
            cleaned.append(line)
            prev_empty = False
    return "\n".join(cleaned).strip()


def _parse_json_ld(blocks: list[str]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for raw in blocks:
        if not raw:
            continue
        try:
            obj = json.loads(raw)
        except ValueError:
            continue
        if isinstance(obj, dict):
            if "@graph" in obj and isinstance(obj["@graph"], list):
                out.extend(x for x in obj["@graph"] if isinstance(x, dict))
            else:
                out.append(obj)
        elif isinstance(obj, list):
            out.extend(x for x in obj if isinstance(x, dict))
    return out


def extract_html(raw: str) -> ExtractedPage:
    if re.search(r"<\s*(?:rss|feed)\b", raw[:2000], re.I):
        return ExtractedPage(full_text=raw, main_text=raw)
    parser = _PageParser()
    try:
        parser.feed(raw)
        parser.close()
    except Exception:
        return ExtractedPage(full_text=raw, main_text=raw)

    full_text = _normalize_lines(parser.full_parts)
    focused = _normalize_lines(parser.focused_parts)
    main = _normalize_lines(parser.main_parts)
    # Prefer focused <article>/<main>/content container when substantial.
    chosen_main = focused if len(focused) >= 350 else (main if len(main) >= 200 else full_text)
    title = _compact_inline("".join(parser.titles))
    if not title:
        title = parser.meta.get("og:title", "") or parser.meta.get("twitter:title", "")
    json_ld = _parse_json_ld(parser.json_ld_raw)
    hero_candidates: list[str] = []
    for k in ("og:image", "og:image:secure_url", "twitter:image", "twitter:image:src"):
        if parser.meta.get(k):
            hero_candidates.append(parser.meta[k].strip())
    for obj in json_ld:
        img_val = obj.get("image")
        if isinstance(img_val, str):
            hero_candidates.append(img_val.strip())
        elif isinstance(img_val, dict) and isinstance(img_val.get("url"), str):
            hero_candidates.append(img_val["url"].strip())
        elif isinstance(img_val, list):
            for el in img_val:
                if isinstance(el, str):
                    hero_candidates.append(el.strip())
                elif isinstance(el, dict) and isinstance(el.get("url"), str):
                    hero_candidates.append(el["url"].strip())
    hero_candidates.extend(parser.content_images)
    hero_image_url = next((u for u in hero_candidates if u and not _IMG_NOISE_RE.search(u)), "")

    return ExtractedPage(
        title=title[:300],
        full_text=full_text or raw,
        main_text=chosen_main or full_text or raw,
        links=parser.links,
        main_links=parser.main_links or parser.links,
        meta=parser.meta,
        times=parser.times,
        json_ld=json_ld,
        hero_image_url=hero_image_url,
        content_images=parser.content_images[:8],
    )


def extract_main_excerpt(
    main_text: str,
    full_text: str,
    max_chars: int = 6500,
    date_quote: str = "",
    identity_quote: str = "",
) -> str:
    """Build a compact high-signal text block for the LLM while guaranteeing quotes stay visible."""
    base = main_text if len(main_text) >= 200 else full_text
    if len(base) <= max_chars:
        excerpt = base
    else:
        head = int(max_chars * 0.78)
        tail = max_chars - head - 30
        excerpt = base[:head].rstrip() + "\n[...中间略...]\n" + base[-tail:].lstrip()
    extras: list[str] = []
    if date_quote and date_quote not in excerpt:
        extras.append(date_quote)
    if identity_quote and identity_quote not in excerpt:
        extras.append(identity_quote)
    if extras:
        excerpt = "\n".join(extras) + "\n\n" + excerpt
    return excerpt
