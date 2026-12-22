from __future__ import annotations

from pathlib import Path
from typing import Any

from ..core.runtime import ROOT
from .todo import load_local_todo
from .weather import weather_from_cache


def apply_edition_overlay(
    document: dict[str, Any],
    sources: dict[str, dict[str, Any]],
    day: str,
    policy: dict[str, Any],
    root: Path = ROOT,
) -> dict[str, Any]:
    """
    Attach PersonalOverlay (local todo, dynamic city weather, salutation bounds) OR
    CommercialOverlay (public subscriber edition without private sections).
    """
    enriched = dict(document)
    personal_cfg = policy.get("personal_overlay") or {}
    if personal_cfg.get("enabled", True):
        sal = str(personal_cfg.get("salutation", "读者"))
        if personal_cfg.get("enable_weather", True):
            enriched["weather"] = weather_from_cache(
                sources=sources,
                day=day,
                root=root,
                location_cfg=personal_cfg.get("location"),
                salutation=sal,
            )
        if personal_cfg.get("enable_local_todo", True):
            enriched["todo"] = load_local_todo(day, root=root)
        # Ensure greeting/closing respect salutation count [2, 4] deterministically.
        greeting = str(enriched.get("greeting", "")).strip()
        closing = str(enriched.get("closing", "")).strip()
        if not greeting:
            greeting = f"早安，{sal}。晨光初启，今日一手邸报已为您按证据核验整理就绪，事实与分析分开标注，请先览要闻。"
        elif sal and sal not in greeting:
            greeting = f"早安，{sal}。{greeting}"
        if not closing:
            closing = f"邸报至此收束，原文字句俱可回溯翻检。愿{sal}今日诸事顺遂，从容有度。"
        elif sal and sal not in closing:
            closing = f"{closing} 愿{sal}今日顺遂。"
        enriched["greeting"] = greeting
        enriched["closing"] = closing
    else:
        enriched.pop("todo", None)
        enriched.pop("weather", None)
        enriched.setdefault(
            "greeting",
            "早安。本期晨报基于公开一手信源采编，所有事实均附原始出处与时间戳，事实与分析分离标注。",
        )
        enriched.setdefault(
            "closing",
            "本期晨报至此结束。感谢阅读，如需追溯细节可直接点击每条新闻的原始来源链接。",
        )
    return enriched
