from __future__ import annotations

import ctypes
import hashlib
import json
import os
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

try:
    import msvcrt
except ImportError:  # pragma: no cover - non-Windows
    msvcrt = None  # type: ignore[assignment]

try:
    import fcntl
except ImportError:  # pragma: no cover - Windows
    fcntl = None  # type: ignore[assignment]


ROOT = Path(__file__).resolve().parents[3]
TZ = timezone(timedelta(hours=8))


class Failure(RuntimeError):
    """Expected operational or validation failure with safe error code."""


class Busy(Failure):
    """Raised when another pipeline instance already holds the lock."""


def now() -> datetime:
    return datetime.now(TZ)


def stamp() -> str:
    return now().isoformat()


def digest(data: bytes | str) -> str:
    raw = data if isinstance(data, bytes) else data.encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def read_json(path: str | Path) -> Any:
    return json.loads(Path(path).read_text(encoding="utf-8-sig"))


def atomic(path: str | Path, data: bytes | str) -> None:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(f"{target.name}.{uuid.uuid4().hex}.tmp")
    raw = data if isinstance(data, bytes) else data.encode("utf-8")
    with tmp.open("wb") as handle:
        handle.write(raw)
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(tmp, target)


def write_json(path: str | Path, data: Any) -> None:
    atomic(path, json.dumps(data, ensure_ascii=False, indent=2) + "\n")


def load_edition_config(root: Path = ROOT) -> dict[str, Any]:
    return read_json(Path(root) / "config" / "edition.json")


def load_llm_config(root: Path = ROOT) -> dict[str, Any]:
    return read_json(Path(root) / "config" / "llm.json")


def load_sources_config(root: Path = ROOT) -> dict[str, Any]:
    return read_json(Path(root) / "config" / "sources.json")


def load_delivery_config(root: Path = ROOT) -> dict[str, Any]:
    return read_json(Path(root) / "config" / "delivery.json")


def requirements_for_day(day: str, root: Path = ROOT) -> dict[str, Any]:
    cfg = load_edition_config(root)
    override = (cfg.get("date_overrides") or {}).get(day)
    merged = dict(cfg)
    if override:
        merged.update({k: v for k, v in override.items() if k != "sections"})

    # Synchronize dynamic `domains` -> `sections` & `section_headings` (100% backwards-compatible).
    domains = merged.get("domains")
    if isinstance(domains, list) and domains:
        active_sections: dict[str, int] = {}
        headings: dict[str, str] = {}
        for dom in domains:
            if not isinstance(dom, dict) or not dom.get("id"):
                continue
            did = str(dom["id"])
            names = dom.get("names") or {}
            headings[did] = str(names.get("zh-CN") or names.get("en") or did)
            if dom.get("enabled", True):
                active_sections[did] = max(0, int(dom.get("min_items", 1)))
        if override and isinstance(override.get("sections"), dict):
            active_sections.update(override["sections"])
        merged["sections"] = active_sections
        merged["section_headings"] = headings
        # If user enabled supplement domains beyond the classic 6, scale pool capacity flexibly.
        extra_supps = [d for d in domains if d.get("enabled") and d.get("tier") == "supplement"]
        if extra_supps:
            merged["flexible_pool_capacity"] = True
            merged["news_max"] = max(int(merged.get("news_max", 14)), len(active_sections) * 2 + 4)
    else:
        sections = dict(cfg.get("sections", {}))
        if override and isinstance(override.get("sections"), dict):
            sections.update(override["sections"])
        merged["sections"] = sections
    return merged


def editorial_instructions(day: str, root: Path = ROOT) -> str:
    p = requirements_for_day(day, root)
    text = (
        f"本期生效产品规则：阅读约 {p['reading_minutes']} 分钟，正文 {p['body_chars_min']} 至 {p['body_chars_max']} 个非空字符，"
        f"目标约 {p['body_chars_target']} 字。常规 {p['usual_news_min']} 至 {p['usual_news_max']} 条，"
        f"允许范围 {p['news_min']} 至 {p['news_max']} 条。每条只计一个主要栏目，各栏目最低数量：{p['sections']}。"
    )
    if "robotics" in p["sections"]:
        text += (
            "机器人与具身智能为独立栏目（primary_tag='robotics'），涵盖人形机器人、工业及协作机器人、"
            "具身智能与VLA模型、机械臂与灵巧手、伺服/减速器/传感器、量产交付与真实部署；"
            "原有机械行业（mechanical）仍须满足最低数量，同一事件不得重复占用两栏。"
        )
    return text


def check_date(
    day: str,
    at: datetime | None = None,
    delivery: bool = False,
    delivery_time: str = "07:30",
    retry_until: str = "10:00",
) -> None:
    current = at or now()
    if day != current.date().isoformat():
        raise Failure("stale_issue_date")
    if delivery:
        hhmm = current.strftime("%H:%M")
        if hhmm >= retry_until:
            raise Failure(f"delivery_cutoff_{retry_until.replace(':', '')}")
        if hhmm < delivery_time:
            raise Failure(f"delivery_before_{delivery_time.replace(':', '')}")


def safe_error(exc: BaseException) -> str:
    if isinstance(exc, Failure):
        return str(exc)[:140]
    return type(exc).__name__


class RunLock:
    """Cross-process non-blocking file lock (Windows msvcrt + POSIX fcntl)."""

    def __init__(self, root: Path = ROOT) -> None:
        self.path = Path(root) / "state" / "pipeline.lock"
        self.handle = None

    def __enter__(self) -> "RunLock":
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.handle = self.path.open("a+b")
        if os.fstat(self.handle.fileno()).st_size == 0:
            self.handle.write(b"0")
            self.handle.flush()
        self.handle.seek(0)
        try:
            if msvcrt is not None:
                msvcrt.locking(self.handle.fileno(), msvcrt.LK_NBLCK, 1)
            elif fcntl is not None:  # pragma: no cover - non-Windows
                fcntl.flock(self.handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            self.handle.close()
            self.handle = None
            raise Busy("duplicate_trigger") from None
        return self

    def __exit__(self, *args: Any) -> None:
        if self.handle is not None:
            try:
                self.handle.seek(0)
                if msvcrt is not None:
                    msvcrt.locking(self.handle.fileno(), msvcrt.LK_UNLCK, 1)
                elif fcntl is not None:  # pragma: no cover - non-Windows
                    fcntl.flock(self.handle.fileno(), fcntl.LOCK_UN)
            finally:
                self.handle.close()
                self.handle = None


class _DataBlob(ctypes.Structure):
    _fields_ = [("cbData", ctypes.c_uint32), ("pbData", ctypes.POINTER(ctypes.c_ubyte))]


def _make_blob(data: bytes) -> tuple[_DataBlob, Any]:
    buf = ctypes.create_string_buffer(data, len(data))
    ptr = ctypes.cast(buf, ctypes.POINTER(ctypes.c_ubyte))
    return _DataBlob(len(data), ptr), buf


def dpapi_unprotect(data: bytes, entropy: bytes = b"") -> bytes:
    if os.name != "nt":  # pragma: no cover
        raise Failure("dpapi_requires_windows")
    crypt32 = ctypes.windll.crypt32
    kernel32 = ctypes.windll.kernel32
    crypt32.CryptUnprotectData.argtypes = [
        ctypes.POINTER(_DataBlob),
        ctypes.POINTER(ctypes.c_wchar_p),
        ctypes.POINTER(_DataBlob),
        ctypes.c_void_p,
        ctypes.c_void_p,
        ctypes.c_uint32,
        ctypes.POINTER(_DataBlob),
    ]
    crypt32.CryptUnprotectData.restype = ctypes.c_int
    kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    kernel32.LocalFree.restype = ctypes.c_void_p

    in_blob, _in_buf = _make_blob(data)
    ent_blob, _ent_buf = _make_blob(entropy)
    out_blob = _DataBlob()
    ok = crypt32.CryptUnprotectData(
        ctypes.byref(in_blob),
        None,
        ctypes.byref(ent_blob) if entropy else None,
        None,
        None,
        0x1,
        ctypes.byref(out_blob),
    )
    if not ok:
        raise Failure("dpapi_unprotect_failed")
    try:
        return ctypes.string_at(out_blob.pbData, out_blob.cbData)
    finally:
        kernel32.LocalFree(out_blob.pbData)


def dpapi_protect(data: bytes, entropy: bytes = b"") -> bytes:
    if os.name != "nt":  # pragma: no cover
        raise Failure("dpapi_requires_windows")
    crypt32 = ctypes.windll.crypt32
    kernel32 = ctypes.windll.kernel32
    crypt32.CryptProtectData.argtypes = [
        ctypes.POINTER(_DataBlob),
        ctypes.c_wchar_p,
        ctypes.POINTER(_DataBlob),
        ctypes.c_void_p,
        ctypes.c_void_p,
        ctypes.c_uint32,
        ctypes.POINTER(_DataBlob),
    ]
    crypt32.CryptProtectData.restype = ctypes.c_int
    kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    kernel32.LocalFree.restype = ctypes.c_void_p

    in_blob, _in_buf = _make_blob(data)
    ent_blob, _ent_buf = _make_blob(entropy)
    out_blob = _DataBlob()
    ok = crypt32.CryptProtectData(
        ctypes.byref(in_blob),
        "DailyBriefingSecret",
        ctypes.byref(ent_blob) if entropy else None,
        None,
        None,
        0x1,
        ctypes.byref(out_blob),
    )
    if not ok:
        raise Failure("dpapi_protect_failed")
    try:
        return ctypes.string_at(out_blob.pbData, out_blob.cbData)
    finally:
        kernel32.LocalFree(out_blob.pbData)
