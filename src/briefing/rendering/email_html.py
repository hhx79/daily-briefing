from __future__ import annotations

import html
import re


def render_inline(text: str) -> str:
    escaped = html.escape(text, quote=False)
    link_pattern = re.compile(r"\[([^\]\r\n]+)\]\((https?://[^\s)]+)\)")

    def _replace_link(match: re.Match[str]) -> str:
        label = match.group(1)
        url = html.escape(html.unescape(match.group(2)), quote=True)
        return f'<a href="{url}" target="_blank" rel="noopener noreferrer">{label}</a>'

    escaped = link_pattern.sub(_replace_link, escaped)
    escaped = re.sub(r"`([^`\r\n]+)`", r"<code>\1</code>", escaped)
    escaped = re.sub(r"\*\*([^*\r\n]+)\*\*", r"<strong>\1</strong>", escaped)
    return escaped


def markdown_to_html_fragment(markdown_text: str) -> str:
    lines = markdown_text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    output: list[str] = []
    paragraph: list[str] = []
    list_type: str | None = None
    quote_lines: list[str] = []

    def flush_paragraph() -> None:
        nonlocal paragraph
        if paragraph:
            output.append("<p>" + "<br>\n".join(render_inline(x) for x in paragraph) + "</p>")
            paragraph = []

    def close_list() -> None:
        nonlocal list_type
        if list_type:
            output.append(f"</{list_type}>")
            list_type = None

    def flush_quote() -> None:
        nonlocal quote_lines
        if quote_lines:
            inner = "<br>\n".join(render_inline(x) for x in quote_lines)
            output.append(f"<blockquote><p>{inner}</p></blockquote>")
            quote_lines = []

    def flush_all() -> None:
        flush_paragraph()
        close_list()
        flush_quote()

    for raw_line in lines:
        line = raw_line.rstrip()
        stripped = line.strip()
        if not stripped:
            flush_all()
            continue

        heading = re.match(r"^(#{1,6})\s+(.+)$", stripped)
        if heading:
            flush_all()
            level = len(heading.group(1))
            output.append(f"<h{level}>{render_inline(heading.group(2))}</h{level}>")
            continue

        if re.match(r"^(?:---+|\*\*\*+)$", stripped):
            flush_all()
            output.append("<hr>")
            continue

        if stripped.startswith("> "):
            flush_paragraph()
            close_list()
            quote_lines.append(stripped[2:].strip())
            continue

        bullet = re.match(r"^\s*[-*]\s+(.+)$", line)
        if bullet:
            flush_paragraph()
            flush_quote()
            if list_type != "ul":
                close_list()
                output.append("<ul>")
                list_type = "ul"
            output.append("<li>" + render_inline(bullet.group(1).strip()) + "</li>")
            continue

        ordered = re.match(r"^\s*\d+[.)]\s+(.+)$", line)
        if ordered:
            flush_paragraph()
            flush_quote()
            if list_type != "ol":
                close_list()
                output.append("<ol>")
                list_type = "ol"
            output.append("<li>" + render_inline(ordered.group(1).strip()) + "</li>")
            continue

        if list_type and output and output[-1].endswith("</li>"):
            output[-1] = output[-1][:-5] + "<br>\n" + render_inline(stripped) + "</li>"
            continue

        close_list()
        flush_quote()
        paragraph.append(stripped)

    flush_all()
    return "\n".join(output)


def build_html(
    markdown_text: str,
    publication_name: str,
    date_text: str,
    footer_note: str = "",
) -> str:
    fragment = markdown_to_html_fragment(markdown_text)
    title = html.escape(f"{publication_name}｜{date_text}")
    footer_block = (
        f'\n      <footer class="footer">{html.escape(footer_note)}</footer>'
        if footer_note
        else ""
    )
    return f"""<!doctype html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>{title}</title>
  <style>
    :root {{
      color-scheme: light only;
      --paper: #f4efe4;
      --sheet: #fffdf8;
      --ink: #24313a;
      --muted: #68737a;
      --rust: #a4492c;
      --teal: #276664;
      --rule: #dfd3bf;
    }}
    * {{ box-sizing: border-box; }}
    body {{
      margin: 0;
      padding: 0;
      background: var(--paper);
      color: var(--ink);
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", "Microsoft YaHei",
        "PingFang SC", "Noto Sans CJK SC", sans-serif;
      font-size: 16px;
      line-height: 1.78;
      overflow-wrap: anywhere;
    }}
    .wrap {{ width: 100%; padding: 28px 14px; }}
    .paper {{
      width: 100%;
      max-width: 780px;
      margin: 0 auto;
      background: var(--sheet);
      border: 1px solid var(--rule);
      border-top: 6px solid var(--rust);
      border-radius: 8px;
      padding: 38px 44px 32px;
      box-shadow: 0 8px 28px rgba(51, 42, 28, 0.08);
    }}
    h1 {{
      margin: 0 0 22px;
      padding-bottom: 16px;
      border-bottom: 2px solid var(--ink);
      color: var(--ink);
      font-family: "Songti SC", "STSong", "SimSun", serif;
      font-size: 32px;
      line-height: 1.3;
      text-align: center;
    }}
    h2 {{
      margin: 34px 0 14px;
      padding: 4px 0 4px 12px;
      border-left: 5px solid var(--teal);
      color: #183f3e;
      font-size: 22px;
      line-height: 1.4;
    }}
    h3 {{
      margin: 24px 0 10px;
      color: var(--rust);
      font-size: 18px;
      line-height: 1.45;
    }}
    h4 {{
      margin: 26px 0 8px;
      color: var(--ink);
      font-size: 17px;
      line-height: 1.5;
    }}
    p {{ margin: 9px 0; }}
    blockquote {{
      margin: 0 0 22px;
      padding: 13px 17px;
      background: #f7eadf;
      border-left: 4px solid var(--rust);
      border-radius: 0 6px 6px 0;
      color: #5a3022;
      font-size: 16px;
    }}
    blockquote p {{ margin: 0; }}
    ul, ol {{ margin: 8px 0 14px; padding-left: 1.55em; }}
    li {{ margin: 5px 0; padding-left: 2px; }}
    li strong:first-child {{ color: #26363e; }}
    a {{ color: #146061; text-decoration: underline; text-underline-offset: 2px; }}
    hr {{ border: 0; border-top: 1px solid var(--rule); margin: 26px 0; }}
    code {{
      padding: 1px 5px;
      border-radius: 4px;
      background: #efe7d9;
      font-family: Consolas, "SFMono-Regular", monospace;
      font-size: 0.92em;
    }}
    .footer {{
      margin-top: 28px;
      padding-top: 14px;
      border-top: 1px solid var(--rule);
      color: var(--muted);
      font-size: 13px;
      text-align: center;
    }}
    @media (max-width: 620px) {{
      body {{ font-size: 16px; line-height: 1.72; }}
      .wrap {{ padding: 12px 8px; }}
      .paper {{ padding: 24px 18px 22px; border-radius: 6px; }}
      h1 {{ font-size: 25px; }}
      h2 {{ font-size: 20px; margin-top: 28px; }}
      h3 {{ font-size: 17px; }}
      h4 {{ font-size: 16px; }}
    }}
  </style>
</head>
<body>
  <div class="wrap">
    <article class="paper">
{fragment}{footer_block}
    </article>
  </div>
</body>
</html>
"""


def markdown_to_plain(markdown_text: str) -> str:
    lines: list[str] = []
    for raw in markdown_text.replace("\r\n", "\n").split("\n"):
        line = re.sub(r"^#{1,6}\s+", "", raw.rstrip())
        line = re.sub(r"^>\s?", "", line)
        line = re.sub(r"^\s*[-*]\s+", "• ", line)
        line = re.sub(r"\[([^\]\r\n]+)\]\((https?://[^\s)]+)\)", r"\1 (\2)", line)
        line = line.replace("**", "").replace("`", "")
        lines.append(line)
    return "\n".join(lines).strip() + "\n"
