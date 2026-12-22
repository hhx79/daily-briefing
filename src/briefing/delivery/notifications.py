from __future__ import annotations

import json
import os
import ssl
import urllib.request
from pathlib import Path
from typing import Any, Callable

from ..core.runtime import ROOT, digest, load_delivery_config, now, write_json
from ..core.store import Store
from .channels import DeliveryChannel
from .mailer import send_issue


def _post_webhook(webhook_url: str, payload: dict[str, Any]) -> bool:
    if not webhook_url or not webhook_url.startswith("https://"):
        return False
    body = json.dumps(
        {
            "msg_type": "text",
            "msgtype": "text",
            "content": {"text": payload["summary"]},
            "text": {"content": payload["summary"]},
            "daily_briefing_alert": payload,
        },
        ensure_ascii=False,
    ).encode("utf-8")
    req = urllib.request.Request(
        webhook_url,
        data=body,
        method="POST",
        headers={"Content-Type": "application/json; charset=utf-8"},
    )
    try:
        with urllib.request.urlopen(req, timeout=10, context=ssl.create_default_context()) as resp:
            return 200 <= int(getattr(resp, "status", 200)) < 300
    except Exception:
        return False


def notify_failure(
    store: Store,
    day: str,
    code: str,
    stage: str,
    *,
    root: Path = ROOT,
    channel_factory: Callable[[], DeliveryChannel] | None = None,
) -> str:
    """
    Deduplicated operational failure alert:
    - Same (day, code, stage) alerts at most ONCE per day (never spams).
    - In test_mode, writes local alert JSON only and never sends email.
    - In production mode, sends via isolated `:notice:` ledger and optional HTTPS webhook.
    """
    dedupe_key = digest(f"{day}|{code}|{stage}")[:10]
    alert_path = Path(root) / f"logs/alert-{day}-{dedupe_key}.json"
    if alert_path.is_file():
        return "duplicate_suppressed"

    delivery_cfg = load_delivery_config(root)
    is_test = bool((delivery_cfg.get("delivery") or {}).get("test_mode", True))
    summary = (
        f"# 今日邸报运行异常提醒｜{day}\n\n"
        f"- **异常阶段**：`{stage}`\n"
        f"- **错误代码**：`{code}`\n"
        f"- **发生时间**：{now().isoformat()}\n\n"
        "请登录本机查看 `python run.py status` 与 `cache/` 日志；若存在 `uncertain` 回执，请核对收件箱后再执行 `reconcile`。\n"
    )
    record: dict[str, Any] = {
        "day": day,
        "stage": stage,
        "code": code,
        "at": now().isoformat(),
        "test_mode": is_test,
        "summary": summary,
    }

    if is_test:
        record["result"] = "local_only"
        write_json(alert_path, record)
        store.event(day, "alert_recorded", stage=stage, code=code, result="local_only")
        return "local_only"

    webhook_url = (
        os.environ.get("BRIEFING_ALERT_WEBHOOK", "").strip()
        or str((delivery_cfg.get("alerts") or {}).get("webhook_url", "")).strip()
    )
    if webhook_url:
        record["webhook_sent"] = _post_webhook(webhook_url, record)

    try:
        result = send_issue(
            store,
            day,
            summary,
            root=root,
            channel_factory=channel_factory,
            notice_code=dedupe_key,
        )
    except Exception as exc:
        result = f"notice_failed_{type(exc).__name__}"

    record["result"] = result
    write_json(alert_path, record)
    store.event(day, "alert_sent", stage=stage, code=code, result=result)
    return result
