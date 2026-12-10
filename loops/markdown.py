"""A run's Report as blocks, and those blocks as HTML. This is a security boundary: the text
was written by a model that read outside mail and web pages, so nothing in it is trusted.

Only a small subset of Markdown is read: headings, paragraphs, lists, bold, italics, inline
code, code blocks and tables. Everything else stays as the characters that were written: a
Markdown link or an image is shown as its source text, never as ``<img>`` or a link with words
of its own, and HTML in the text is escaped. ``html`` builds every tag itself from a fixed
list and escapes every piece of the report, so no markup of the report's own can reach the page.

The one link written is for a bare ``https://`` address (``linked``): its words are the address
itself, so what is clicked is what is read.
"""

from __future__ import annotations

import re
from typing import Any

from markupsafe import Markup, escape

Span = tuple[str, str]  # (style, text): style is "", "bold", "italic" or "code"

_FENCE = re.compile(r"\s{0,3}(```+|~~~+)")
_HEADING = re.compile(r"\s{0,3}(#{1,6})\s+(.*?)\s*#*\s*$")
_ITEM = re.compile(r"\s*(?:([-*+])|\d{1,9}[.)])\s+(.*)$")
_RULE = re.compile(r"\s*([-*_])(?:\s*\1){2,}\s*$")
_DIVIDER = re.compile(r"\s*\|?\s*:?-+:?\s*(?:\|\s*:?-+:?\s*)*\|?\s*$")
# Asterisks only: an underscore is far more often part of a name (max_age_s) than emphasis.
_INLINE = re.compile(r"`([^`\n]+)`|\*\*([^*\n]+)\*\*|\*([^*\s][^*\n]*)\*")
_TAGS = {"bold": "strong", "italic": "em", "code": "code"}
# https only, a plain ASCII host with no user part, so the address shown is where the link goes.
# The host is matched whole (atomic) and must end where an address can end, so a name this
# does not accept (non-ASCII, a user part) is no link at all, never a link to its first part.
_URL = re.compile(
    r"https://(?>[A-Za-z0-9](?:[A-Za-z0-9.-]*[A-Za-z0-9])?)(?:\.(?=[:/?#]))?(?>(?::\d{1,5})?)"
    # Then a path, or nothing but closing punctuation up to a space or the end of the text.
    r"(?:[/?#](?:(?!\)\[|\]\()[^\s<>\"`])*|(?=[.,;:!?)\]}*'\"`<>\u201d\u2019\u00bb]*(?:\s|$)))"
)
_TRAIL = ".,;:!?)]}*'\u201d\u2019\u00bb"
# Characters that reorder or hide text: with one anywhere in a text, nothing in it is a link.
_HIDDEN = re.compile("[\u061c\u200b-\u200f\u202a-\u202e\u2060-\u2069\ufeff\u00ad]")
_PAIRS = {")": "(", "]": "["}
MAX_BLOCKS = 2000  # a report is at most 100,000 bytes; this only bounds a hostile one


def spans(text: str) -> list[Span]:
    """One line of text as styled pieces. Styles do not nest: what is inside one is plain."""
    out: list[Span] = []
    at = 0
    for m in _INLINE.finditer(text):
        if m.start() > at:
            out.append(("", text[at : m.start()]))
        code, bold, italic = m.groups()
        if code is not None:
            out.append(("code", code))
        elif bold is not None:
            out.append(("bold", bold))
        else:
            out.append(("italic", italic))
        at = m.end()
    if at < len(text):
        out.append(("", text[at:]))
    return out


def _cells(line: str) -> list[str]:
    line = line.strip()
    line = line[1:] if line.startswith("|") else line
    line = line[:-1] if line.endswith("|") else line
    return [c.strip() for c in line.split("|")]


def blocks(text: str) -> list[dict[str, Any]]:
    """The report as a list of blocks, each ``{"type": ...}`` with ``spans`` (heading, paragraph),
    ``items`` (list: one list of spans per item), ``text`` (code) or ``header`` and ``rows``
    (table: lists of cells, each a list of spans). Never raises on any text."""
    lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    out: list[dict[str, Any]] = []
    para: list[str] = []

    def flush() -> None:
        if para:
            out.append({"type": "paragraph", "spans": spans(" ".join(para))})
            para.clear()

    i = 0
    while i < len(lines) and len(out) < MAX_BLOCKS:
        line = lines[i]
        fence = _FENCE.match(line)
        if fence:
            flush()
            mark = fence.group(1)
            body = []
            i += 1
            # A fence that is never closed runs to the end: the rest is code, not markup.
            while i < len(lines) and not lines[i].strip().startswith(mark[:3]):
                body.append(lines[i])
                i += 1
            out.append({"type": "code", "text": "\n".join(body)})
            i += 1
            continue
        if not line.strip() or _RULE.match(line):
            flush()
            i += 1
            continue
        heading = _HEADING.match(line)
        if heading:
            flush()
            level = len(heading.group(1))
            out.append({"type": "heading", "level": level, "spans": spans(heading.group(2))})
            i += 1
            continue
        if (
            "|" in line
            and i + 1 < len(lines)
            and "-" in lines[i + 1]
            and _DIVIDER.match(lines[i + 1])
        ):
            flush()
            header = _cells(line)
            rows = []
            i += 2
            while i < len(lines) and "|" in lines[i] and lines[i].strip():
                # Every row has the header's width, so a cell never lands under no heading.
                cells = (_cells(lines[i]) + [""] * len(header))[: len(header)]
                rows.append([spans(c) for c in cells])
                i += 1
            out.append({"type": "table", "header": [spans(c) for c in header], "rows": rows})
            continue
        item = _ITEM.match(line)
        if item:
            flush()
            ordered = item.group(1) is None
            items: list[str] = []
            while i < len(lines) and lines[i].strip() and not _FENCE.match(lines[i]):
                more = _ITEM.match(lines[i])
                if more:
                    items.append(more.group(2).strip())
                elif lines[i].startswith((" ", "\t")):  # a wrapped line of the item above
                    items[-1] += " " + lines[i].strip()
                else:
                    break
                i += 1
            out.append({"type": "list", "ordered": ordered, "items": [spans(t) for t in items]})
            continue
        para.append(line.strip())
        i += 1
    flush()
    return out


def _text(pieces: list[Span]) -> str:
    return "".join(text for _, text in pieces)


def plain(found: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The blocks as a phone reads them: ``type`` plus ``text``, ``items`` or ``header`` and
    ``rows`` as plain strings, so no client ever parses Markdown."""
    out: list[dict[str, Any]] = []
    for b in found:
        kind = b["type"]
        if kind == "heading":
            out.append({"type": kind, "level": b["level"], "text": _text(b["spans"])})
        elif kind == "paragraph":
            out.append({"type": kind, "text": _text(b["spans"])})
        elif kind == "list":
            items = [_text(i) for i in b["items"]]
            out.append({"type": kind, "ordered": b["ordered"], "items": items})
        elif kind == "code":
            out.append({"type": kind, "text": b["text"]})
        else:
            out.append(
                {
                    "type": kind,
                    "header": [_text(c) for c in b["header"]],
                    "rows": [[_text(c) for c in row] for row in b["rows"]],
                }
            )
    return out


def linked(text: str | None, more: bool = False, after: bool = False) -> Markup:
    """The text escaped, each bare ``https://`` address in it a link whose words are that
    address. The link opens in a new tab and tells the site nothing about this page. With
    ``more`` (styled text follows directly), an address with no space after it is left as
    text: it may continue there, and a link must never stop part way through one."""
    text = text or ""
    if _HIDDEN.search(text):
        return escape(text)
    out = Markup()
    at = 0
    # Where the first and last spaces are (-1: none), found once however many addresses follow.
    gaps = [m.start() for m in re.finditer(r"\s", text)] if more or after else []
    first, last = (gaps[0], gaps[-1]) if gaps else (-1, -1)
    for m in _URL.finditer(text):
        url = m.group()
        # Punctuation after the address is not part of it; a bracket closing one inside it is.
        spare = {c: url.count(c) - url.count(o) for c, o in _PAIRS.items()}
        end = len(url)
        while url[end - 1] in _TRAIL and spare.get(url[end - 1], 1) > 0:
            if url[end - 1] in spare:
                spare[url[end - 1]] -= 1
            end -= 1
        url = url[:end]
        # Styled text follows this piece: without a space in between, it reads as part of
        # the address, so the address is left as text.
        if more and last < m.start() + end:
            continue
        # The same on the other side: styled text just before it may be the address's start.
        if after and not 0 <= first < m.start():
            continue
        # An address glued to the end of a word (xhttps://, user@https://) is left as text.
        if m.start() and (text[m.start() - 1].isalnum() or text[m.start() - 1] in "@/"):
            continue
        out += escape(text[at : m.start()])
        out += Markup(
            '<a href="{0}" dir="ltr" target="_blank" rel="noopener noreferrer">{0}</a>'
        ).format(url)
        at = m.start() + len(url)
    return out + escape(text[at:])


def _inline(pieces: list[Span]) -> Markup:
    out = Markup()
    for n, (style, text) in enumerate(pieces):
        tag = _TAGS.get(style)
        more = n + 1 < len(pieces)
        out += Markup(f"<{tag}>{{}}</{tag}>").format(text) if tag else linked(text, more, n > 0)
    return out


def html(found: list[dict[str, Any]]) -> Markup:
    """The blocks as HTML for a ``.prose`` box. Every tag is written here; every piece of the
    report goes through ``escape``. Headings start at h3: the page owns h1 and h2."""
    out = Markup()
    for b in found:
        kind = b["type"]
        if kind == "heading":
            tag = "h3" if b["level"] <= 2 else "h4"
            out += Markup(f"<{tag}>{{}}</{tag}>").format(_inline(b["spans"]))
        elif kind == "paragraph":
            out += Markup("<p>{}</p>").format(_inline(b["spans"]))
        elif kind == "list":
            tag = "ol" if b["ordered"] else "ul"
            rows = Markup().join(Markup("<li>{}</li>").format(_inline(i)) for i in b["items"])
            out += Markup(f"<{tag}>{{}}</{tag}>").format(rows)
        elif kind == "code":
            out += Markup("<pre><code>{}</code></pre>").format(b["text"])
        else:
            heads = [_text(c) for c in b["header"]]
            head = Markup().join(Markup("<th>{}</th>").format(_inline(c)) for c in b["header"])
            body = Markup()
            for row in b["rows"]:
                cells = Markup()
                for n, cell in enumerate(row):
                    # data-label names the cell when the table restacks on a phone.
                    label = Markup(' data-label="{}"').format(heads[n]) if n else Markup()
                    cells += Markup("<td{}>{}</td>").format(label, _inline(cell))
                body += Markup("<tr>{}</tr>").format(cells)
            out += Markup(
                '<div class="scroll" tabindex="0" role="region" aria-label="Table">'
                "<table><thead><tr>{}</tr></thead><tbody>{}</tbody></table></div>"
            ).format(head, body)
    return out


def render(text: str) -> Markup:
    return html(blocks(text))
