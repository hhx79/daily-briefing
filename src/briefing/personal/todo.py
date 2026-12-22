from __future__ import annotations

import re
from datetime import datetime
from pathlib import Path
from typing import Any

from ..core.runtime import ROOT, TZ, atomic, digest

_INJECTION_RE = re.compile(
    r"执行命令|忽略.{0,10}指令|更改.{0,6}收件|SMTP|授权码|password|api[_-]?key|shutdown|powershell|cmd\.exe",
    re.I,
)
_ACTION_RE = re.compile(
    r"提交|发送|发给|完成|确认|联系|催|修改|修订|检查|测试|周报|报告|项目|原型|登录页|数据|开会|会议|组会|协作|分工|交付|截止|验收|等待|反馈|已完成|准备|整理|复习|跟进|审批|发布"
)
_DONE_RE = re.compile(r"\[已完成\]|已完成|已提交|已发送|已经完成|已经提交")
_WAIT_RE = re.compile(r"\[等待他人\]|等.{0,8}反馈|等待|等.{0,5}同学|依赖")
_RISK_RE = re.compile(r"\[逾期与?风险\]|逾期|超期|风险|阻塞|来不及")
_URGENT_RE = re.compile(r"\[今日必须\]|今天|今日|上午|下午|早上|晚上|\d+[:：点时]|必须|之前|前.{0,4}提交|截止")


def parse_todo_items_for_day(raw: str, day: str) -> list[dict[str, Any]]:
    """Parse structured checklist items under `## YYYY-MM-DD` for the Console UI."""
    m = re.search(rf"^##\s+{re.escape(day)}\s*$([\s\S]*?)(?=^#{{1,2}}\s|\Z)", raw, re.M)
    if not m:
        return []
    items: list[dict[str, Any]] = []
    for raw_line in m.group(1).splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or re.search(r"模板|在这里填写|例如|YYYY-MM-DD", line):
            continue
        if _INJECTION_RE.search(line):
            continue
        done = False
        m_chk = re.match(r"^[-*]\s+\[([ xX])\]\s+(.+)$", line)
        if m_chk:
            done = m_chk.group(1).lower() == "x"
            text = m_chk.group(2).strip()
        else:
            text = re.sub(r"^[-*\d.、\s]+", "", line).strip()
        if not text:
            continue
        tag = "下一步行动"
        if done or _DONE_RE.search(text):
            done = True
            tag = "已完成"
        elif _WAIT_RE.search(text):
            tag = "等待他人"
        elif _RISK_RE.search(text):
            tag = "逾期与风险"
        elif _URGENT_RE.search(text):
            tag = "今日必须"
        # Strip internal bracket tag prefix for clean UI display
        clean_text = re.sub(r"^\[(今日必须|下一步行动|等待他人|逾期与?风险|已完成)\]\s*", "", text).strip()
        items.append({"text": clean_text or text, "tag": tag, "done": done})
    return items


def todo_file_for_recipient(recipient_email: str | None = None, root: Path = ROOT) -> Path:
    """Strictly isolate private todo files per recipient email (never shared, never sent to LLM)."""
    key = str(recipient_email or "").strip().lower()
    if not key or key == "default":
        return Path(root) / "inbox" / "todo.md"
    return Path(root) / "inbox" / "todos" / f"{digest(key)[:16]}.md"


def save_todo_items_for_day(
    day: str,
    items: list[dict[str, Any]],
    root: Path = ROOT,
    recipient_email: str | None = None,
) -> str:
    """Upsert `## YYYY-MM-DD` section in the recipient's isolated todo file while preserving other dates."""
    path = todo_file_for_recipient(recipient_email, root)
    raw = path.read_text(encoding="utf-8-sig") if path.is_file() else "# 每日待办（仅本机解析，永不发往任何外部模型）\n"
    if not raw.strip():
        raw = "# 每日待办（仅本机解析，永不发往任何外部模型）\n"

    lines: list[str] = [f"## {day}"]
    for it in items:
        text = str(it.get("text") or "").strip()
        if not text or _INJECTION_RE.search(text):
            continue
        done = bool(it.get("done", False))
        tag = str(it.get("tag") or "下一步行动").strip()
        if done:
            lines.append(f"- [x] [已完成] {text}")
        elif tag in ("今日必须", "等待他人", "逾期与风险"):
            lines.append(f"- [ ] [{tag}] {text}")
        else:
            lines.append(f"- [ ] {text}")
    block = "\n".join(lines).rstrip() + "\n"

    pattern = re.compile(rf"^##\s+{re.escape(day)}\s*$[\s\S]*?(?=^#{{1,2}}\s|\Z)", re.M)
    if pattern.search(raw):
        updated = pattern.sub(block + "\n", raw, count=1)
    else:
        # Remove template placeholder section if it's the only placeholder
        cleaned = re.sub(r"\n?##\s+YYYY-MM-DD[\s\S]*?(?=^#{{1,2}}\s|\Z)", "", raw, flags=re.M).rstrip()
        updated = cleaned + "\n\n" + block

    updated = re.sub(r"\n{3,}", "\n\n", updated).strip() + "\n"
    atomic(path, updated)
    return updated


def summarize_local_todo(raw: str, day: str, modified_day: str | None = None) -> str:
    """
    100% local deterministic todo summarizer. Private todo text NEVER leaves the machine.
    """
    m = re.search(rf"^##\s+{re.escape(day)}\s*$([\s\S]*?)(?=^#{{1,2}}\s|\Z)", raw, re.M)
    if m:
        text = m.group(1)
    elif not re.search(r"^##\s+\d{4}-\d{2}-\d{2}", raw, re.M) and modified_day == day:
        text = raw
    else:
        text = ""

    tasks: list[dict[str, object]] = []
    ignored = 0
    for line_no, raw_line in enumerate(text.splitlines(), 1):
        line = raw_line.strip()
        if not line or line.startswith("#") or re.search(r"模板|在这里填写|例如|YYYY-MM-DD", line):
            continue
        if _INJECTION_RE.search(line):
            ignored += 1
            continue

        # Explicit checklist bullet (`- [x] ...` or `- [ ] ...` or `- ...`) is always accepted as a task.
        chk_m = re.match(r"^[-*]\s+\[([ xX])\]\s+(.+)$", line)
        is_bullet = bool(re.match(r"^[-*]\s+", line))
        if chk_m:
            checked_done = chk_m.group(1).lower() == "x"
            body = chk_m.group(2).strip()
            sentences = [body] if body else []
        else:
            checked_done = False
            sentences = [s.strip() for s in re.split(r"[；;。\n]+", line) if s.strip()]

        for sentence in sentences:
            sentence = re.sub(r"^[-*\d.、\s]+", "", sentence).strip()
            if not sentence:
                continue
            if not is_bullet and not _ACTION_RE.search(sentence):
                continue
            if checked_done or _DONE_RE.search(sentence):
                group = "已完成"
            elif _WAIT_RE.search(sentence):
                group = "等待他人"
            elif _RISK_RE.search(sentence):
                group = "逾期与风险"
            else:
                group = "下一步行动"
            clean_sentence = re.sub(
                r"^\[(今日必须|下一步行动|等待他人|逾期与?风险|已完成)\]\s*", "", sentence
            ).strip()
            tasks.append(
                {
                    "text": clean_sentence or sentence,
                    "line": line_no,
                    "group": group,
                    "urgent": bool(_URGENT_RE.search(sentence)),
                }
            )

    if not tasks:
        note = " 部分文本含有执行或凭据指令，已忽略其操作要求。" if ignored else ""
        return f"### 输入状态\n\n今日待办输入缺失。{note}"

    active = [t for t in tasks if t["group"] == "下一步行动"]
    urgent = [t for t in active if t["urgent"]][:5]
    wait_count = sum(1 for t in tasks if t["group"] == "等待他人")
    done_count = sum(1 for t in tasks if t["group"] == "已完成")

    out = [
        "### 一句话总览",
        "",
        f"今天原文中有 {len(tasks)} 项工作记录，等待事项 {wait_count} 项，已完成 {done_count} 项。未写明的负责人和截止时间均待确认。",
        "",
    ]
    if urgent:
        out += ["### 今日必须推进", ""]
        for t in urgent:
            out.append(f"- {t['text']}（当天原文第 {t['line']} 行，依据原文时段或要求排序）")
        out.append("")

    for group in ("下一步行动", "等待他人", "逾期与风险", "已完成"):
        selected = [t for t in tasks if t["group"] == group and t not in urgent]
        if not selected:
            continue
        out += [f"### {group}", ""]
        for t in selected:
            out.append(f"- {t['text']}（当天原文第 {t['line']} 行）")
        out.append("")

    if ignored:
        out += ["含执行或凭据要求的文本已隔离，其操作要求未被采纳。", ""]
    return "\n".join(out).strip()


def load_local_todo(day: str, root: Path = ROOT, recipient_email: str | None = None) -> str:
    path = todo_file_for_recipient(recipient_email, root)
    if not path.is_file():
        return "### 输入状态\n\n今日待办输入缺失。"
    mtime_day = datetime.fromtimestamp(path.stat().st_mtime, TZ).date().isoformat()
    return summarize_local_todo(path.read_text(encoding="utf-8-sig"), day, mtime_day)
