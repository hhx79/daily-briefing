from __future__ import annotations

import concurrent.futures
import gzip
import json
import os
import re
import ssl
import subprocess
import time
import urllib.error
import urllib.request
import zlib
from pathlib import Path
from typing import Any
from urllib.parse import urljoin, urlsplit

from ..core.runtime import Failure, ROOT, atomic, digest, now, write_json

_REDIRECT_CODES = {301, 302, 303, 307, 308}


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):  # type: ignore[override]
        return None


def _validate_url(url: str, allowed_hosts: set[str]) -> None:
    parsed = urlsplit(url)
    if (
        parsed.scheme != "https"
        or parsed.hostname not in allowed_hosts
        or parsed.username
        or (parsed.port and parsed.port != 443)
    ):
        raise Failure("origin_not_authorized")


def _detect_encoding(raw_bytes: bytes, content_type: str) -> str:
    head = raw_bytes[:10000].decode("ascii", errors="ignore")
    m = re.search(r"charset\s*=\s*['\"]?([A-Za-z0-9_-]+)", head, re.I)
    if m:
        return m.group(1)
    m2 = re.search(r"charset\s*=\s*([A-Za-z0-9_-]+)", content_type, re.I)
    if m2:
        return m2.group(1)
    return "utf-8"


def _decode_bytes(raw_bytes: bytes, content_type: str) -> tuple[str, str]:
    enc = _detect_encoding(raw_bytes, content_type)
    for candidate in (enc, "utf-8", "gb18030", "latin-1"):
        try:
            return raw_bytes.decode(candidate), candidate.lower()
        except (LookupError, UnicodeDecodeError):
            continue
    return raw_bytes.decode("utf-8", errors="replace"), "utf-8"


def _fetch_one_python(
    job: dict[str, Any],
    allowed_hosts: set[str],
    root: Path,
    timeout: int,
    max_bytes: int,
) -> dict[str, Any]:
    started = time.monotonic()
    record: dict[str, Any] = {
        "id": job["id"],
        "url": job["url"],
        "fetched_at": now().isoformat(),
        "status": "error",
        "backend": "python",
    }
    opener = urllib.request.build_opener(
        _NoRedirectHandler(),
        urllib.request.HTTPSHandler(context=ssl.create_default_context()),
    )
    current_url = job["url"]
    try:
        for _hop in range(6):
            _validate_url(current_url, allowed_hosts)
            req = urllib.request.Request(
                current_url,
                headers={
                    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) DailyBriefing/2.0",
                    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
                    "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
                },
            )
            try:
                with opener.open(req, timeout=timeout) as resp:
                    status = int(getattr(resp, "status", 200))
                    headers = resp.headers
                    if status in _REDIRECT_CODES:
                        loc = headers.get("Location")
                        if not loc:
                            raise Failure("redirect_without_location")
                        current_url = urljoin(current_url, loc)
                        continue
                    if status != 200:
                        raise Failure(f"http_{status}")
                    raw_bytes = resp.read(max_bytes + 1)
                    if len(raw_bytes) > max_bytes:
                        raise Failure("response_too_large")
                    ce = (headers.get("Content-Encoding") or "").lower()
                    if "gzip" in ce or raw_bytes[:2] == b"\x1f\x8b":
                        try:
                            raw_bytes = gzip.decompress(raw_bytes)
                        except OSError:
                            pass
                    elif "deflate" in ce:
                        try:
                            raw_bytes = zlib.decompress(raw_bytes)
                        except zlib.error:
                            pass
                    if len(raw_bytes) > max_bytes:
                        raise Failure("response_too_large")
                    ct = headers.get("Content-Type", "")
                    body, enc = _decode_bytes(raw_bytes, ct)
                    if len(body) > max_bytes:
                        raise Failure("response_too_large")
                    dest = (root / job["output"]).resolve()
                    dest.relative_to((root / "cache").resolve())
                    atomic(dest, body)
                    record.update(
                        {
                            "status": "ok",
                            "final_url": current_url,
                            "http_status": status,
                            "content_type": ct,
                            "server_date": headers.get("Date", ""),
                            "decoded_encoding": enc,
                            "body_sha256": digest(dest.read_bytes()),
                        }
                    )
                    break
            except urllib.error.HTTPError as exc:
                if exc.code in _REDIRECT_CODES:
                    loc = exc.headers.get("Location") if exc.headers else None
                    if not loc:
                        raise Failure("redirect_without_location") from None
                    current_url = urljoin(current_url, loc)
                    continue
                record["http_status"] = int(exc.code)
                raise Failure(f"http_{exc.code}") from None
        else:
            raise Failure("redirect_limit")
    except Failure as exc:
        record["error_code"] = str(exc)
        record["error_type"] = "Failure"
        record["error_detail"] = str(exc)
    except Exception as exc:
        record["error_code"] = "https_request_failed"
        record["error_type"] = type(exc).__name__
        record["error_detail"] = str(exc)[:200]
    record["elapsed_seconds"] = round(time.monotonic() - started, 2)
    return record


def _fetch_batch_powershell(
    jobs: list[dict[str, Any]],
    day: str,
    root: Path,
    powershell_exe: str,
) -> list[dict[str, Any]]:
    req_path = root / f"cache/{day}/requests-{digest(json.dumps(jobs, sort_keys=True))[:12]}.json"
    write_json(req_path, jobs)
    script = root / "scripts" / "fetch_sources.ps1"
    proc = subprocess.run(
        [
            powershell_exe,
            "-NoProfile",
            "-NonInteractive",
            "-File",
            str(script),
            "-Requests",
            str(req_path),
        ],
        capture_output=True,
        timeout=min(210, 25 * len(jobs) + 15),
        encoding="utf-8",
        errors="replace",
    )
    if proc.returncode:
        raise Failure("fetch_process_failed")
    try:
        records = json.loads(proc.stdout.lstrip("\ufeff"))
    except ValueError:
        raise Failure("invalid_fetch_result") from None
    if isinstance(records, dict):
        records = [records]
    for r in records:
        r["backend"] = "powershell"
    return records


def fetch_jobs(
    jobs: list[dict[str, Any]],
    day: str,
    cfg: dict[str, Any],
    root: Path = ROOT,
) -> list[dict[str, Any]]:
    if not jobs:
        return []
    allowed = set(cfg.get("allowed_hosts", []))
    timeout = int(cfg.get("request_timeout_seconds", 20))
    max_bytes = int(cfg.get("max_response_bytes", 4_000_000))
    backend = str(cfg.get("fetch_backend", "auto")).lower()
    ps_exe = str(cfg.get("powershell", "powershell.exe"))

    prepared: list[dict[str, Any]] = []
    for job in jobs:
        _validate_url(job["url"], allowed)
        item = dict(job)
        item["output"] = f"cache/{day}/raw/{digest(item['url'])}.txt"
        prepared.append(item)

    if backend == "powershell":
        return _fetch_batch_powershell(prepared, day, root, ps_exe)

    with concurrent.futures.ThreadPoolExecutor(max_workers=min(8, len(prepared))) as pool:
        results = list(
            pool.map(
                lambda j: _fetch_one_python(j, allowed, root, timeout, max_bytes),
                prepared,
            )
        )

    if backend == "auto" and os.name == "nt" and (root / "scripts" / "fetch_sources.ps1").exists():
        # Retry transport/TLS errors via Windows PowerShell WinHTTP stack.
        by_id = {j["id"]: j for j in prepared}
        retry_jobs = [
            by_id[r["id"]]
            for r in results
            if r["status"] != "ok" and r.get("error_code") == "https_request_failed"
        ]
        if retry_jobs:
            try:
                ps_records = {
                    r["id"]: r
                    for r in _fetch_batch_powershell(retry_jobs, day, root, ps_exe)
                }
                results = [ps_records.get(r["id"], r) for r in results]
            except Failure:
                pass
    return results
