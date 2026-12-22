from __future__ import annotations

import concurrent.futures
import ssl
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any
from urllib.parse import urljoin, urlsplit

from ..core.runtime import ROOT, atomic, digest, load_sources_config, write_json

_REDIRECT_CODES = {301, 302, 303, 307, 308}


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):  # type: ignore[override]
        return None


def detect_image_format(data: bytes) -> tuple[str, str] | None:
    """Validate real image magic bytes (never trust URL suffix or Content-Type alone)."""
    if len(data) < 16:
        return None
    if data[:3] == b"\xff\xd8\xff":
        return "image/jpeg", "jpg"
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return "image/png", "png"
    if data[:6] in (b"GIF87a", b"GIF89a"):
        return "image/gif", "gif"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp", "webp"
    return None


def _is_allowed_image_url(url: str, allowed_hosts: set[str]) -> bool:
    p = urlsplit(url)
    return (
        p.scheme == "https"
        and p.hostname in allowed_hosts
        and not p.username
        and (not p.port or p.port == 443)
    )


def _fetch_image_bytes(
    url: str,
    allowed_hosts: set[str],
    timeout: int = 15,
    max_bytes: int = 1_800_000,
    min_bytes: int = 8_192,
) -> tuple[bytes, str, str] | None:
    opener = urllib.request.build_opener(
        _NoRedirect(),
        urllib.request.HTTPSHandler(context=ssl.create_default_context()),
    )
    current_url = url
    for _hop in range(5):
        if not _is_allowed_image_url(current_url, allowed_hosts):
            return None
        req = urllib.request.Request(
            current_url,
            headers={
                "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) DailyBriefing/2.3",
                "Accept": "image/jpeg,image/png,image/webp,image/gif,*/*;q=0.5",
            },
        )
        try:
            with opener.open(req, timeout=timeout) as resp:
                status = int(getattr(resp, "status", 200))
                if status in _REDIRECT_CODES:
                    loc = resp.headers.get("Location")
                    if not loc:
                        return None
                    current_url = urljoin(current_url, loc)
                    continue
                if status != 200:
                    return None
                raw = resp.read(max_bytes + 1)
                if len(raw) < min_bytes or len(raw) > max_bytes:
                    return None
                fmt = detect_image_format(raw)
                if not fmt:
                    return None
                return raw, fmt[0], fmt[1]
        except urllib.error.HTTPError as exc:
            if exc.code in _REDIRECT_CODES and exc.headers and exc.headers.get("Location"):
                current_url = urljoin(current_url, exc.headers["Location"])
                continue
            return None
        except Exception:
            return None
    return None


def download_article_images(
    document: dict[str, Any],
    sources: dict[str, dict[str, Any]],
    day: str,
    *,
    root: Path = ROOT,
    fetcher: Any = None,
) -> dict[str, dict[str, Any]]:
    """
    Download official primary-source hero images ONLY for the published news items.
    - Enforces HTTPS + allowed_image_hosts + magic-byte validation + size bound
    - Never fails the newsletter if an image is unavailable; gracefully falls back to editorial card
    - Saves local copies in cache/<day>/images/ and previews/assets/<day>/ + builds CID metadata
    """
    root_path = Path(root)
    cfg = load_sources_config(root_path)
    allowed_hosts = set(cfg.get("allowed_image_hosts") or []) | set(cfg.get("allowed_hosts") or [])
    max_bytes = int(cfg.get("max_image_bytes", 1_800_000))
    timeout = int(cfg.get("request_timeout_seconds", 15))

    jobs: list[tuple[str, list[str], str]] = []
    seen_sids: set[str] = set()
    for item in document.get("news") or []:
        sid = str((item.get("time_evidence") or {}).get("source_id") or "")
        if not sid or sid in seen_sids:
            continue
        seen_sids.add(sid)
        src = sources.get(sid) or {}
        candidates: list[str] = []
        if src.get("hero_image_url"):
            candidates.append(str(src["hero_image_url"]))
        for u in src.get("content_images") or []:
            if u and u not in candidates:
                candidates.append(str(u))
        if candidates:
            jobs.append((sid, candidates[:3], str(src.get("primary_identity") or "官方原文")))

    def _run_one(job: tuple[str, list[str], str]) -> tuple[str, dict[str, Any] | None]:
        sid, urls, credit = job
        for img_url in urls:
            res = (
                fetcher(img_url, allowed_hosts, timeout, max_bytes)
                if fetcher is not None
                else _fetch_image_bytes(img_url, allowed_hosts, timeout, max_bytes)
            )
            if not res:
                continue
            raw, mime, ext = res
            fname = f"{sid}.{ext}"
            cache_rel = f"cache/{day}/images/{fname}"
            preview_rel = f"assets/{day}/{fname}"
            atomic(root_path / cache_rel, raw)
            atomic(root_path / "previews" / preview_rel, raw)
            return sid, {
                "source_id": sid,
                "cid": f"img-{sid}@dailybriefing",
                "mime": mime,
                "ext": ext,
                "bytes": len(raw),
                "sha256": digest(raw),
                "cache_path": cache_rel,
                "preview_rel": preview_rel,
                "source_url": img_url,
                "credit": credit,
            }
        return sid, None

    media_map: dict[str, dict[str, Any]] = {}
    if jobs:
        with concurrent.futures.ThreadPoolExecutor(max_workers=min(6, len(jobs))) as pool:
            for sid, info in pool.map(_run_one, jobs):
                if info is not None:
                    media_map[sid] = info

    write_json(root_path / f"cache/{day}/media.json", media_map)
    return media_map
