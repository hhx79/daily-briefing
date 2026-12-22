from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any

from ..core.runtime import ROOT, digest, read_json, write_json
from ..llm.client import LLMClient

_LANG_PROMPTS: dict[str, str] = {
    "zh-TW": "繁體中文（台灣/香港正式財經報刊用語，精準專業）",
    "en": "authoritative financial & technology newspaper English (Financial Times / Economist register)",
    "ja": "格調高いビジネス・技術報道向けの自然な日本語（日本経済新聞調）",
    "ru": "авторитетный деловой и научно-технологический русский язык (стиль деловой прессы)",
    "fr": "français journalistique rigoureux et élégant (style presse économique de référence)",
    "de": "präzises, seriöses Wirtschafts- und Technik-Deutsch (Qualitätszeitungsstil)",
    "la": (
        "Classical / Neo-Latin newspaper prose (Acta Diurna register: crisp, dignified, grammatically accurate Latin). "
        "Keep modern company, model, and product proper nouns (e.g., OpenAI, NVIDIA, GPT-6.2, LPR, ISO) verbatim."
    ),
}


def _merge_bilingual(zh_doc: dict[str, Any], en_doc: dict[str, Any]) -> dict[str, Any]:
    out = copy.deepcopy(zh_doc)
    en_by_key = {it.get("event_key"): it for it in (en_doc.get("news") or [])}
    if en_doc.get("greeting"):
        out["greeting"] = f"{zh_doc.get('greeting', '')}\n{en_doc['greeting']}"
    if en_doc.get("closing"):
        out["closing"] = f"{zh_doc.get('closing', '')}\n{en_doc['closing']}"
    for item in out.get("news") or []:
        en_it = en_by_key.get(item.get("event_key"))
        if not en_it:
            continue
        if en_it.get("headline"):
            item["headline"] = f"{item.get('headline', '')} | {en_it['headline']}"
        en_facts = en_it.get("facts") or []
        for idx, fact in enumerate(item.get("facts") or []):
            if idx < len(en_facts) and en_facts[idx].get("text"):
                fact["text"] = f"{fact.get('text', '')} ({en_facts[idx]['text']})"
        if en_it.get("importance"):
            item["importance"] = f"{item.get('importance', '')}\n[EN] {en_it['importance']}"
        if en_it.get("watch"):
            item["watch"] = f"{item.get('watch', '')}\n[EN] {en_it['watch']}"
    return out


def translate_bundle_for_language(
    document: dict[str, Any],
    target_lang: str,
    *,
    day: str,
    root: Path = ROOT,
    llm: LLMClient | None = None,
) -> dict[str, Any]:
    """
    On-demand cached batch translation shared by ALL subscribers who share `target_lang`.
    - `zh-CN` returns immediately ($0).
    - `zh-en` reuses the cached `en` translation and merges cleanly ($0 extra if `en` already cached).
    - Preserves all event_key, tags, published_at, source_id, evidence quotes, and numbers intact.
    """
    lang = (target_lang or "zh-CN").strip()
    if lang == "zh-CN":
        return copy.deepcopy(document)

    if lang == "zh-en":
        en_doc = translate_bundle_for_language(document, "en", day=day, root=root, llm=llm)
        return _merge_bilingual(document, en_doc)

    if lang not in _LANG_PROMPTS:
        return copy.deepcopy(document)

    source_payload = {
        "greeting": document.get("greeting", ""),
        "closing": document.get("closing", ""),
        "news": [
            {
                "event_key": it.get("event_key", ""),
                "headline": it.get("headline", ""),
                "facts": [f.get("text", "") for f in (it.get("facts") or [])],
                "importance": it.get("importance", ""),
                "watch": it.get("watch", ""),
            }
            for it in (document.get("news") or [])
        ],
    }
    fp = digest(json.dumps(source_payload, ensure_ascii=False, sort_keys=True))[:16]
    cache_path = Path(root) / f"cache/{day}/i18n/{lang}-{fp}.json"
    if cache_path.is_file():
        translated_fields = read_json(cache_path)
    else:
        if llm is None:
            return copy.deepcopy(document)
        style_desc = _LANG_PROMPTS[lang]
        instructions = (
            f"Translate this daily intelligence newspaper bundle into {style_desc}.\n"
            "STRICT FIDELITY RULES:\n"
            "1. Keep EVERY number, percentage, date, document code, and proper noun/model/company name 100% accurate—do NOT add or drop facts.\n"
            "2. Keep the exact array length of `news` and each item's `facts` array, preserving exact `event_key` values.\n"
            '3. Output strictly one JSON object: {"greeting":"...","closing":"...","news":[{"event_key":"...","headline":"...","facts":["..."],"importance":"...","watch":"..."}]}.'
        )
        resp = llm.ask_json(
            day=day,
            stage=f"translate_{lang}",
            role="writer",
            system_prompt="You are a senior multilingual editorial translator for an authoritative daily newspaper. Output valid JSON only.",
            user_instructions=instructions,
            data={"target_language": lang, "bundle": source_payload},
            max_tokens=6000,
        )
        translated_fields = resp.data
        write_json(cache_path, translated_fields)

    out = copy.deepcopy(document)
    if translated_fields.get("greeting"):
        out["greeting"] = str(translated_fields["greeting"])
    if translated_fields.get("closing"):
        out["closing"] = str(translated_fields["closing"])
    by_key = {
        str(x.get("event_key")): x
        for x in (translated_fields.get("news") or [])
        if isinstance(x, dict) and x.get("event_key")
    }
    for item in out.get("news") or []:
        tr = by_key.get(str(item.get("event_key")))
        if not tr:
            continue
        if tr.get("headline"):
            item["headline"] = str(tr["headline"])
        tr_facts = tr.get("facts") or []
        for idx, fact in enumerate(item.get("facts") or []):
            if idx < len(tr_facts) and tr_facts[idx]:
                fact["text"] = str(tr_facts[idx])
        if tr.get("importance"):
            item["importance"] = str(tr["importance"])
        if tr.get("watch"):
            item["watch"] = str(tr["watch"])
    out["language"] = lang
    return out
