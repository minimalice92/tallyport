# SPDX-License-Identifier: Apache-2.0
"""Help → How to use / What's next and About (F29, F36): rendered from the same
Markdown as the docs (docs/user-guide.md, bundled by lane H) with a small standard
library converter for the subset the docs use: headings, paragraphs, lists, bold,
italics, inline code and links. Missing docs fall back to a short glossary text."""

from __future__ import annotations

import html
import re
from pathlib import Path

from tallyport.ui.glossary import t
from tallyport.ui.platform import assets_dir

USER_GUIDE = Path("docs") / "user-guide.md"
SECTIONS = {"how_to_use": "How to use", "whats_next": "What's next"}  # glossary: ok
_INLINE = [
    (re.compile(r"`([^`]+)`"), r"<code>\1</code>"),
    (re.compile(r"\*\*([^*]+)\*\*"), r"<b>\1</b>"),
    (re.compile(r"(?<![*\w])\*([^*]+)\*(?!\w)"), r"<i>\1</i>"),
    (re.compile(r"\[([^\]]+)\]\((https?://[^)\s]+)\)"), r'<a href="\2">\1</a>'),  # glossary: ok
    (re.compile(r"\[([^\]]+)\]\(([^)\s]+)\)"), r"\1"),  # relative links: text only
]


def inline(text: str) -> str:
    out = html.escape(text, quote=False)
    for pattern, repl in _INLINE:
        out = pattern.sub(repl, out)
    return out


def to_html(markdown: str) -> str:
    lines: list[str] = []
    para: list[str] = []
    lists: list[str] = []  # open list tags

    def flush() -> None:
        if para:
            lines.append(f"<p>{inline(' '.join(para))}</p>")
            para.clear()

    def close_lists() -> None:
        while lists:
            lines.append(f"</{lists.pop()}>")

    in_code = False
    for raw in markdown.splitlines():
        line = raw.rstrip()
        if line.startswith("```"):
            flush()
            close_lists()
            lines.append("</pre>" if in_code else "<pre>")
            in_code = not in_code
            continue
        if in_code:
            lines.append(html.escape(raw, quote=False))
            continue
        heading = re.match(r"^(#{1,6})\s+(.*)$", line)
        item = re.match(r"^\s*([-*]|\d+\.)\s+(.*)$", line)
        if heading:
            flush()
            close_lists()
            n = len(heading.group(1))
            lines.append(f"<h{n}>{inline(heading.group(2))}</h{n}>")
        elif item:
            flush()
            tag = "ol" if item.group(1)[0].isdigit() else "ul"
            if not lists or lists[-1] != tag:
                close_lists()
                lines.append(f"<{tag}>")
                lists.append(tag)
            lines.append(f"<li>{inline(item.group(2))}</li>")
        elif not line.strip():
            flush()
            close_lists()
        elif line.startswith("<!--"):
            continue
        else:
            if lists and raw.startswith("  "):
                lines[-1] = lines[-1].replace("</li>", f" {inline(line.strip())}</li>")
            else:
                close_lists()
                para.append(line.strip())
    flush()
    close_lists()
    if in_code:
        lines.append("</pre>")
    return "\n".join(lines)


def section(markdown: str, title: str) -> str | None:
    """The Markdown under the heading named `title` (any level), up to the next
    heading of the same or a higher level; None if there is no such heading."""
    out: list[str] = []
    level = 0
    for line in markdown.splitlines():
        m = re.match(r"^(#{1,6})\s+(.*?)\s*#*\s*$", line)
        if m and level and len(m.group(1)) <= level:
            break
        if level:
            out.append(line)
        elif m and m.group(2).strip().lower() == title.lower():
            level = len(m.group(1))
            out.append(line)
    return "\n".join(out) if out else None


def user_guide(root: Path | None = None) -> str | None:
    path = (root or assets_dir()) / USER_GUIDE
    try:
        return path.read_text(encoding="utf-8")
    except OSError:
        return None


def help_page(topic: str, root: Path | None = None) -> str:
    """HTML for a Help topic (`how_to_use`, `whats_next`)."""
    guide = user_guide(root)
    part = section(guide, SECTIONS[topic]) if guide else None
    if part is None:
        return f"<h2>{inline(t(f'help.{topic}'))}</h2><p>{inline(t('help.missing'))}</p>"
    return to_html(part)
