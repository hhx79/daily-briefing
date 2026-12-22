from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Sequence

from .console.server import run_console
from .core.runtime import (
    Busy,
    ROOT,
    RunLock,
    atomic,
    load_delivery_config,
    load_llm_config,
    now,
    read_json,
    safe_error,
    write_json,
)
from .core.store import Store
from .delivery.channels import load_qq_smtp_code, qq_credential_path
from .delivery.mailer import confirm_inbox_eml, export_acceptance, reconcile_receipt
from .delivery.notifications import notify_failure
from .evolution.reviewer import (
    build_review_report,
    offline_replay_eval,
    render_review_markdown,
)
from .evolution.scorer import collect_issue_metrics
from .llm.client import load_llm_api_key
from .pipeline import probe_sources, run_pipeline


def _check_setup(root: Path = ROOT) -> dict[str, object]:
    llm_cfg = load_llm_config(root)
    delivery_cfg = load_delivery_config(root)
    smtp_cfg = delivery_cfg.get("smtp") or {}

    llm_ok = False
    llm_detail = ""
    try:
        key = load_llm_api_key(llm_cfg, root)
        llm_ok = bool(key)
        llm_detail = f"configured ({llm_cfg.get('base_url')})"
    except Exception as exc:
        llm_detail = safe_error(exc)

    smtp_ok = False
    smtp_detail = ""
    dpapi_path = qq_credential_path(smtp_cfg)
    try:
        code = load_qq_smtp_code(smtp_cfg)
        smtp_ok = bool(code)
        smtp_detail = f"configured ({dpapi_path})"
    except Exception as exc:
        smtp_detail = f"{safe_error(exc)} ({dpapi_path})"

    return {
        "root": str(root),
        "llm_ready": llm_ok,
        "llm_detail": llm_detail,
        "smtp_ready": smtp_ok,
        "smtp_detail": smtp_detail,
        "test_mode": delivery_cfg.get("delivery", {}).get("test_mode", True),
        "recipients": smtp_cfg.get("recipient_emails", []),
    }


def _codex_summary(day: str, exit_code: int, root: Path = ROOT) -> dict[str, object]:
    llm_cfg = load_llm_config(root)
    rate = float(llm_cfg.get("usd_to_cny", 7.25))
    delivery_cfg = load_delivery_config(root)
    with Store(root) as store:
        issue = store.issue(day)
        acc_issue = store.issue(day + ":acceptance")
        usage = store.usage_summary(day)
        receipts = store.receipts(day)
        acc_receipts = store.receipts(day + ":acceptance")
        recent = store.recent_issue_metrics(limit=1)
        today_telemetry = recent[0] if (recent and recent[0]["day"] == day) else None
    ready_path = Path(root) / f"state/ready/{day}.json"
    metrics = read_json(ready_path).get("metrics", {}) if ready_path.is_file() else {}
    return {
        "date": day,
        "exit_code": exit_code,
        "test_mode": delivery_cfg.get("delivery", {}).get("test_mode", True),
        "stage": (issue or {}).get("stage"),
        "error": (issue or {}).get("error"),
        "acceptance_stage": (acc_issue or {}).get("stage"),
        "news_count": metrics.get("news_count"),
        "body_chars": metrics.get("body_chars"),
        "images_embedded": metrics.get("images_embedded", 0),
        "section_counts": metrics.get("section_counts"),
        "style_score": today_telemetry.get("style_score") if today_telemetry else None,
        "briefing_path": str(Path(root) / f"briefings/{day}.md") if (Path(root) / f"briefings/{day}.md").is_file() else None,
        "preview_path": str(Path(root) / f"previews/{day}.html") if (Path(root) / f"previews/{day}.html").is_file() else None,
        "receipts": {k: v["status"] for k, v in receipts.items()},
        "acceptance_receipts": {k: v["status"] for k, v in acc_receipts.items()},
        "cost": {
            "calls": usage["calls"],
            "prompt_tokens": usage["prompt_tokens"],
            "cached_tokens": usage["cached_tokens"],
            "completion_tokens": usage["completion_tokens"],
            "reasoning_tokens": usage["reasoning_tokens"],
            "cost_usd": usage["cost_usd"],
            "cost_cny": round(usage["cost_usd"] * rate, 4),
        },
    }


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="briefing", description="Daily Briefing v2 CLI")
    parser.add_argument(
        "command",
        choices=[
            "tick",
            "codex-run",
            "console",
            "generate-acceptance",
            "send-acceptance",
            "status",
            "cost-report",
            "score-day",
            "weekly-review",
            "replay-eval",
            "probe-sources",
            "check-setup",
            "reconcile",
            "confirm-inbox",
            "acceptance-status",
            "cancel-shutdown",
        ],
    )
    parser.add_argument("--date", help="Override target date YYYY-MM-DD for reports")
    parser.add_argument("--port", type=int, default=8765, help="Local port for console (127.0.0.1 only)")
    parser.add_argument("--no-browser", action="store_true", help="Do not auto-open browser for console")
    parser.add_argument("--days", type=int, default=7, help="Lookback window in days for weekly-review")
    parser.add_argument("--prompt", help="Candidate editorial prompt path for replay-eval")
    parser.add_argument("--all", action="store_true", help="Aggregate all days in cost-report")
    parser.add_argument("--address", help="Recipient email address")
    parser.add_argument("--evidence", help="Path to .eml or evidence file")
    parser.add_argument("--result", choices=["accepted", "not_accepted"])
    parser.add_argument("--acceptance", action="store_true")
    parser.add_argument("--send-acceptance", action="store_true", help="Used with codex-run to send via acceptance ledger")
    args = parser.parse_args(list(argv) if argv is not None else None)
    day = args.date or now().date().isoformat()

    try:
        if args.command == "console":
            return run_console(port=args.port, open_browser=not args.no_browser, root=ROOT)
        if args.command == "check-setup":
            print(json.dumps(_check_setup(ROOT), ensure_ascii=False, indent=2))
            return 0
        if args.command == "probe-sources":
            print(json.dumps(probe_sources(day, ROOT), ensure_ascii=False, indent=2))
            return 0
        if args.command == "codex-run":
            rc = run_pipeline(
                acceptance=bool(args.acceptance or args.send_acceptance),
                send_acceptance=bool(args.send_acceptance),
                root=ROOT,
            )
            print(json.dumps(_codex_summary(day, rc, ROOT), ensure_ascii=False, indent=2))
            return rc
        if args.command in ("tick", "generate-acceptance", "send-acceptance"):
            return run_pipeline(
                acceptance=(args.command != "tick"),
                send_acceptance=(args.command == "send-acceptance"),
                root=ROOT,
            )
        if args.command == "cost-report":
            llm_cfg = load_llm_config(ROOT)
            rate = float(llm_cfg.get("usd_to_cny", 7.25))
            with Store(ROOT) as store:
                summary = store.usage_summary(None if args.all else day)
                summary["cost_cny"] = round(summary["cost_usd"] * rate, 4)
                print(json.dumps(summary, ensure_ascii=False, indent=2))
            return 0
        if args.command == "score-day":
            with Store(ROOT) as store:
                metrics = collect_issue_metrics(day, store, root=ROOT)
                print(json.dumps(metrics, ensure_ascii=False, indent=2))
            return 0
        if args.command == "weekly-review":
            with Store(ROOT) as store:
                report = build_review_report(store, days=args.days, root=ROOT)
            reports_dir = ROOT / "reports"
            reports_dir.mkdir(parents=True, exist_ok=True)
            write_json(reports_dir / f"review-{day}.json", report)
            atomic(reports_dir / f"review-{day}.md", render_review_markdown(report))
            print(json.dumps(report, ensure_ascii=False, indent=2))
            return 0
        if args.command == "replay-eval":
            result = offline_replay_eval(day, root=ROOT, prompt_path=args.prompt)
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return 0 if result["gate_passed"] else 2

        with RunLock(ROOT), Store(ROOT) as store:
            if args.command == "status":
                print(
                    json.dumps(
                        {
                            "date": day,
                            "issue": store.issue(day),
                            "receipts": store.receipts(day),
                            "acceptance_issue": store.issue(day + ":acceptance"),
                            "acceptance_receipts": store.receipts(day + ":acceptance"),
                        },
                        ensure_ascii=False,
                        indent=2,
                    )
                )
            elif args.command == "cancel-shutdown":
                store.cancel_power(day)
            elif args.command == "reconcile":
                key = day + (":acceptance" if args.acceptance else "")
                reconcile_receipt(store, key, str(args.address or ""), str(args.result or ""), str(args.evidence or ""))
            elif args.command == "confirm-inbox":
                key = day + (":acceptance" if args.acceptance else "")
                confirm_inbox_eml(store, key, str(args.address or ""), str(args.evidence or ""))
                export_acceptance(store, day, root=ROOT)
            elif args.command == "acceptance-status":
                print(json.dumps(export_acceptance(store, day, root=ROOT), ensure_ascii=False, indent=2))
            return 0
    except Busy:
        print("duplicate_trigger_ignored")
        return 0
    except Exception as exc:
        code = safe_error(exc)
        try:
            with Store(ROOT) as store:
                store.phase(day, "failed", code)
                if args.command in ("tick", "codex-run") and not args.acceptance and not args.send_acceptance:
                    notify_failure(store, day, code, "failed", root=ROOT)
        except Exception:
            pass
        print(code, file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
