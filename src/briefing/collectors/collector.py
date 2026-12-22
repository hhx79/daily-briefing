from __future__ import annotations

import json
import re
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any
from urllib.parse import urljoin, urlsplit

from ..core.runtime import (
    Failure,
    ROOT,
    atomic,
    digest,
    load_edition_config,
    load_sources_config,
    now,
    read_json,
    write_json,
)
from ..personal.weather import build_open_meteo_url
from .extract import extract_html
from .fetch import fetch_jobs
from .metadata import audit_article_deterministic


class Collector:
    """Allowlisted primary-source collector with compact extraction & $0 deterministic audit."""

    def __init__(self, root: Path = ROOT) -> None:
        self.root = Path(root)
        self.cfg = load_sources_config(self.root)
        self.allowed_hosts = set(self.cfg.get("allowed_hosts", []))

    def _enrich_records(
        self,
        records: list[dict[str, Any]],
        jobs: list[dict[str, Any]],
        day: str,
    ) -> list[dict[str, Any]]:
        by_id = {j["id"]: j for j in jobs}
        out: list[dict[str, Any]] = []
        for rec in records:
            j = by_id[rec["id"]]
            for key in (
                "tags",
                "kind",
                "primary_identity",
                "publisher_timezone",
                "discovery_index_id",
                "discovery_index_sha256",
            ):
                if key in j:
                    rec[key] = j[key]
            if rec.get("status") == "ok":
                raw_rel = f"cache/{day}/raw/{digest(j['url'])}.txt"
                raw = (self.root / raw_rel).read_text(encoding="utf-8")
                extracted = extract_html(raw)
                title = (extracted.title or j.get("title") or j["id"])[:300]
                rec["title"] = title
                if j.get("title"):
                    rec["index_title"] = str(j["title"])[:300]
                text_rel = f"cache/{day}/text/{digest(j['url'])}.txt"
                main_rel = f"cache/{day}/main/{digest(j['url'])}.txt"
                atomic(self.root / text_rel, extracted.full_text)
                atomic(self.root / main_rel, extracted.main_text)
                rec["raw_path"] = raw_rel
                rec["text_path"] = text_rel
                rec["main_text_path"] = main_rel
                rec["text_sha256"] = digest(extracted.full_text)
                rec["meta"] = extracted.meta
                rec["times"] = extracted.times[:12]
                rec["json_ld"] = extracted.json_ld[:4]
                base_url = rec.get("final_url", j["url"])
                if extracted.hero_image_url:
                    img_u = urljoin(base_url, extracted.hero_image_url)
                    if img_u.startswith("http://"):
                        img_u = "https://" + img_u[len("http://") :]
                    rec["hero_image_url"] = img_u
                rec["content_images"] = [
                    (
                        "https://" + urljoin(base_url, u)[len("http://") :]
                        if urljoin(base_url, u).startswith("http://")
                        else urljoin(base_url, u)
                    )
                    for u in extracted.content_images[:6]
                ]

                links: list[str] = []
                link_items: list[dict[str, str]] = []
                seen_links: set[str] = set()

                def _normalize_allowed(raw_href: str) -> str | None:
                    link = urljoin(base_url, raw_href).split("#")[0]
                    parsed = urlsplit(link)
                    # Safely upgrade same-allowlist http:// links to https:// (still fetched over HTTPS 443 only).
                    if parsed.scheme == "http" and parsed.hostname in self.allowed_hosts and not parsed.port:
                        link = "https://" + link[len("http://") :]
                        parsed = urlsplit(link)
                    if (
                        parsed.scheme == "https"
                        and parsed.hostname in self.allowed_hosts
                        and not parsed.username
                        and (not parsed.port or parsed.port == 443)
                    ):
                        return link
                    return None

                for href, anchor_text in extracted.main_links:
                    link = _normalize_allowed(href)
                    if link and link not in seen_links:
                        seen_links.add(link)
                        links.append(link)
                        if anchor_text and len(anchor_text) >= 10:
                            link_items.append({"url": link, "title": anchor_text[:160]})
                for href, _anchor_text in extracted.links:
                    link = _normalize_allowed(href)
                    if link and link not in seen_links:
                        seen_links.add(link)
                        links.append(link)
                rec["links"] = links[:400]
                rec["link_items"] = link_items[:160]

                if j.get("published_at"):
                    rec["published_at"] = j["published_at"]
                    rec["date_provenance"] = "discovery_index"

                if rec.get("kind") == "article":
                    audit = audit_article_deterministic(
                        full_text=extracted.full_text,
                        meta=extracted.meta,
                        times=extracted.times,
                        json_ld=extracted.json_ld,
                        known_identity=str(j.get("primary_identity", "")),
                        discovery_published_at=str(j.get("published_at", "")),
                        publisher_timezone=j.get("publisher_timezone"),
                    )
                    rec.update(audit)
            out.append(rec)
        return out

    def collect_indices(
        self,
        day: str,
        existing: dict[str, dict[str, Any]] | None = None,
    ) -> dict[str, dict[str, Any]]:
        records: dict[str, dict[str, Any]] = dict(existing or {})
        history = self.root / f"cache/{day}/collection-observations"
        configured_index_ids = {s["id"] for s in self.cfg["indices"]}
        # Recover earlier same-day verified observations if current record failed.
        for obs in sorted(history.glob("*.json"), reverse=True) if history.exists() else []:
            for sid, prev in read_json(obs).items():
                if prev.get("kind") == "index" and sid not in configured_index_ids:
                    continue
                if records.get(sid, {}).get("status") == "ok" or prev.get("status") != "ok":
                    continue
                try:
                    text = (self.root / prev["text_path"]).read_text(encoding="utf-8")
                    if digest(text) != prev["text_sha256"]:
                        continue
                except (KeyError, OSError):
                    continue
                if not str(prev.get("fetched_at", "")).startswith(day):
                    continue
                failed = records.get(sid, {})
                records[sid] = {
                    **prev,
                    "refresh_failure": {
                        k: failed.get(k)
                        for k in ("fetched_at", "http_status", "error_type", "error_code")
                    },
                }

        edition_cfg = load_edition_config(self.root)
        loc_cfg = (edition_cfg.get("personal_overlay") or {}).get("location") or {}
        lat = loc_cfg.get("latitude")
        lon = loc_cfg.get("longitude")
        tz_name = str(edition_cfg.get("timezone", "Asia/Shanghai"))

        jobs: list[dict[str, Any]] = []
        for src in self.cfg["indices"]:
            if src.get("enabled", True) is False:
                continue
            item_src = dict(src)
            if item_src["id"] == "weather" and lat is not None and lon is not None:
                try:
                    item_src["url"] = build_open_meteo_url(float(lat), float(lon), tz_name)
                except (TypeError, ValueError):
                    pass
            prev = records.get(item_src["id"], {})
            if prev.get("http_status") in (401, 403):
                continue
            try:
                age = (now() - datetime.fromisoformat(prev["fetched_at"])).total_seconds()
            except (KeyError, ValueError):
                age = 99999
            url_changed = bool(prev.get("url") and prev.get("url") != item_src["url"])
            if prev.get("status") != "ok" or not prev.get("body_sha256") or age > 900 or url_changed:
                jobs.append({**item_src, "kind": "index"})

        for offset in range(0, len(jobs), 6):
            batch = jobs[offset : offset + 6]
            fetched = fetch_jobs(batch, day, self.cfg, self.root)
            for rec in self._enrich_records(fetched, batch, day):
                prev = records.get(rec["id"], {})
                if rec["status"] != "ok" and prev.get("status") == "ok":
                    records[rec["id"]] = {
                        **prev,
                        "refresh_failure": {
                            k: rec.get(k)
                            for k in ("fetched_at", "http_status", "error_type", "error_code")
                        },
                    }
                else:
                    records[rec["id"]] = rec

        write_json(self.root / f"cache/{day}/sources.json", records)
        write_json(
            self.root / f"cache/{day}/collection-observations/{now().strftime('%H%M%S-%f')}.json",
            records,
        )
        return records

    def discover_candidates(
        self,
        sources: dict[str, dict[str, Any]],
        day: str,
        exclude_urls: set[str] | None = None,
    ) -> list[dict[str, Any]]:
        """
        Produce a compact candidate list (titles + URLs + dates) instead of dumping
        40,000-char raw HTML into the LLM. Reduces select() input tokens by >90%.
        """
        out: list[dict[str, Any]] = []
        excluded = {u.strip().split("#")[0] for u in (exclude_urls or set()) if u}
        edition_cfg = load_edition_config(self.root)
        prefs = edition_cfg.get("preferences") or {}
        freshness_hours = int(prefs.get("freshness_hours", 72))
        block_kws = [str(k).strip().lower() for k in (prefs.get("block_keywords") or []) if str(k).strip()]
        boost_kws = [str(k).strip().lower() for k in (prefs.get("boost_keywords") or []) if str(k).strip()]
        disabled_ids = {s["id"] for s in self.cfg.get("indices", []) if s.get("enabled", True) is False}
        current = now()
        cutoff_72h = current - timedelta(hours=freshness_hours)

        for sid, s in sources.items():
            if sid in disabled_ids or s.get("status") != "ok" or s.get("kind") != "index" or "weather" in s.get("tags", []):
                continue
            raw = (self.root / s["raw_path"]).read_text(encoding="utf-8")
            stripped_raw = raw.lstrip()

            # 1. Structured JSON index (e.g. gov.cn ZUIXINZHENGCE.json)
            if stripped_raw.startswith(("[", "{")):
                try:
                    parsed_json = json.loads(stripped_raw)
                except ValueError:
                    parsed_json = None
                if isinstance(parsed_json, list):
                    added_json = 0
                    for entry in parsed_json[:120]:
                        if not isinstance(entry, dict):
                            continue
                        raw_url = str(entry.get("URL") or entry.get("url") or "").strip().split("#")[0]
                        title = str(entry.get("TITLE") or entry.get("title") or "").strip()
                        raw_date = str(
                            entry.get("DOCRELPUBTIME")
                            or entry.get("published_at")
                            or entry.get("date")
                            or ""
                        ).strip()
                        if not raw_url or not title:
                            continue
                        if raw_url.startswith("http://"):
                            raw_url = "https://" + raw_url[len("http://") :]
                        p_url = urlsplit(raw_url)
                        if p_url.scheme != "https" or p_url.hostname not in self.allowed_hosts:
                            continue
                        if raw_url in excluded:
                            continue
                        if raw_date:
                            try:
                                dt_end = datetime.fromisoformat(
                                    raw_date[:10] + "T23:59:59+08:00"
                                )
                                if dt_end < cutoff_72h:
                                    continue
                            except ValueError:
                                pass
                        out.append(
                            {
                                "url": raw_url,
                                "title": title[:180],
                                "published_at": raw_date[:10] if len(raw_date) >= 10 else raw_date,
                                "index_id": sid,
                                "tags": s["tags"],
                                "primary_identity": s["primary_identity"],
                            }
                        )
                        added_json += 1
                        if added_json >= 35:
                            break
                    continue

            # 2. RSS / Atom / RDF XML feed
            tree = None
            try:
                candidate_tree = ET.fromstring(raw)
                root_local = candidate_tree.tag.rsplit("}", 1)[-1].lower()
                if root_local in ("rss", "feed", "rdf"):
                    tree = candidate_tree
            except ET.ParseError:
                tree = None

            if tree is not None:
                entries = (
                    tree.findall(".//item")
                    + tree.findall(".//{http://www.w3.org/2005/Atom}entry")
                    + tree.findall(".//{http://purl.org/rss/1.0/}item")
                )
                for e in entries[:35]:
                    def _val(names: list[str]) -> str:
                        for name in names:
                            v = e.find(name)
                            if v is not None:
                                return "".join(v.itertext()).strip() or v.attrib.get("href", "")
                        return ""

                    url = _val(
                        [
                            "link",
                            "{http://www.w3.org/2005/Atom}link",
                            "{http://purl.org/rss/1.0/}link",
                        ]
                    ).split("#")[0]
                    if url.startswith("http://"):
                        url = "https://" + url[len("http://") :]
                    if not url or url in excluded:
                        continue
                    parsed = urlsplit(url)
                    if parsed.hostname not in self.allowed_hosts:
                        continue
                    raw_date = _val(
                        [
                            "pubDate",
                            "{http://www.w3.org/2005/Atom}published",
                            "{http://www.w3.org/2005/Atom}updated",
                            "{http://purl.org/dc/elements/1.1/}date",
                        ]
                    )
                    dt_iso = raw_date
                    keep = True
                    if raw_date:
                        dt_obj = None
                        try:
                            dt_obj = parsedate_to_datetime(raw_date)
                        except (ValueError, TypeError):
                            try:
                                dt_obj = datetime.fromisoformat(raw_date.replace("Z", "+00:00"))
                            except ValueError:
                                dt_obj = None
                        if dt_obj is not None:
                            dt_iso = dt_obj.isoformat()
                            if dt_obj.tzinfo is not None and dt_obj < cutoff_72h:
                                keep = False
                    if not keep:
                        continue
                    out.append(
                        {
                            "url": url,
                            "title": _val(
                                [
                                    "title",
                                    "{http://www.w3.org/2005/Atom}title",
                                    "{http://purl.org/rss/1.0/}title",
                                ]
                            )[:180],
                            "published_at": dt_iso,
                            "index_id": sid,
                            "tags": s["tags"],
                            "primary_identity": s["primary_identity"],
                        }
                    )
            else:
                # 3. Non-RSS HTML index: extract clean non-nav article links, skip topic/landing pages, cap undated.
                items = s.get("link_items") or []
                skip_url_re = re.compile(
                    r"(?:/(?:region|contact|about|careers|investors|privacy|cookie|legal|en/index|press-contacts|facets_query|ztzl|online-press-kit|press-kit)/?|/index\.html?$)",
                    re.I,
                )
                added = 0
                undated_added = 0
                for item in items:
                    url = item["url"].split("#")[0]
                    title = item["title"]
                    if url == s.get("url") or url == s.get("final_url") or url in excluded:
                        continue
                    if len(title) < 12 or skip_url_re.search(url):
                        continue
                    # Extract embedded date hints from URL (common in gov.cn/miit/pbc/stats/ndrc).
                    date_hint = ""
                    m = re.search(r"(20\d{2})[-/_]?(\d{2})[-/_]?(\d{2})", url)
                    if m:
                        y, mo, d = int(m[1]), int(m[2]), int(m[3])
                        if 2020 <= y <= 2035 and 1 <= mo <= 12 and 1 <= d <= 31:
                            date_hint = f"{y:04d}-{mo:02d}-{d:02d}"
                            try:
                                if datetime.fromisoformat(date_hint + "T23:59:59+08:00") < cutoff_72h:
                                    continue
                            except ValueError:
                                pass
                    if not date_hint:
                        if undated_added >= 20:
                            continue
                        undated_added += 1
                    out.append(
                        {
                            "url": url,
                            "title": title[:180],
                            "published_at": date_hint,
                            "index_id": sid,
                            "tags": s["tags"],
                            "primary_identity": s["primary_identity"],
                        }
                    )
                    added += 1
                    if added >= 30:
                        break
        # Apply user preference keyword rules: drop blocked items, annotate & prioritize boosted items.
        filtered: list[dict[str, Any]] = []
        for cand in out:
            hay = f"{cand.get('title', '')} {cand.get('url', '')}".lower()
            if block_kws and any(kw in hay for kw in block_kws):
                continue
            matched = [kw for kw in boost_kws if kw in hay]
            if matched:
                cand["boosted"] = True
                cand["matched_keywords"] = matched
            filtered.append(cand)
        if boost_kws:
            filtered.sort(key=lambda x: (0 if x.get("boosted") else 1))
        return filtered

    def fetch_articles(
        self,
        selected: list[dict[str, Any]],
        sources: dict[str, dict[str, Any]],
        day: str,
    ) -> dict[str, dict[str, Any]]:
        allowed_urls: set[str] = set()
        for s in sources.values():
            allowed_urls.update(s.get("links", []))
        for cand in self.discover_candidates(sources, day):
            if cand.get("url"):
                allowed_urls.add(cand["url"])

        jobs: list[dict[str, Any]] = []
        for item in selected:
            url = item.get("url", "")
            if not url or url not in allowed_urls:
                continue
            index = sources.get(item.get("index_id", ""), {})
            if index.get("status") != "ok":
                continue
            sid = "article-" + digest(url)[:20]
            prev = sources.get(sid, {})
            if prev.get("status") == "ok" and prev.get("url") == url:
                try:
                    if digest((self.root / prev["text_path"]).read_text(encoding="utf-8")) == prev.get(
                        "text_sha256"
                    ):
                        continue
                except (KeyError, OSError):
                    pass
            jobs.append(
                {
                    "id": sid,
                    "url": url,
                    "title": item.get("title", ""),
                    "tags": index["tags"],
                    "kind": "article",
                    "primary_identity": index["primary_identity"],
                    "publisher_timezone": index.get("publisher_timezone"),
                    "published_at": item.get("published_at", ""),
                    "discovery_index_id": item["index_id"],
                    "discovery_index_sha256": index.get("text_sha256"),
                }
            )

        for _retry in range(2):
            pending = [
                j
                for j in jobs
                if sources.get(j["id"], {}).get("status") != "ok"
                and sources.get(j["id"], {}).get("http_status") not in (401, 403)
            ]
            if not pending:
                break
            for offset in range(0, len(pending), 6):
                batch = pending[offset : offset + 6]
                fetched = fetch_jobs(batch, day, self.cfg, self.root)
                for rec in self._enrich_records(fetched, batch, day):
                    sources[rec["id"]] = rec
            write_json(self.root / f"cache/{day}/sources.json", sources)

        write_json(self.root / f"cache/{day}/sources.json", sources)
        return sources
