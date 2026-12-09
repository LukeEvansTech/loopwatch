"""The Report renderer is a security boundary: whatever the text, the page gets only the tags
the renderer writes itself, and never a link, an image or the report's own HTML."""

import re

import pytest
from loopwatch import markdown

# Every tag the renderer may write. Anything else in the output is a hole.
ALLOWED = re.compile(
    r"</?(?:h3|h4|p|ul|ol|li|strong|em|code|pre|table|thead|tbody|tr|th)>"
    r'|<td(?: data-label="[^"<>]*")?>|</td>'
    r'|<div class="scroll" tabindex="0" role="region" aria-label="Table">|</div>'
)

HOSTILE = [
    "<script>alert(1)</script>",
    "<img src=x onerror=alert(1)>",
    "[click me](javascript:alert(1))",
    "![cat](https://example.test/cat.png)",
    "<a href='https://example.test'>here</a>",
    "<https://example.test/auto>",
    "https://example.test/bare",
    "**<b onmouseover=alert(1)>bold</b>**",
    "*<i>x</i>* and `<code>`",
    "# <h1 onclick=x>Heading</h1>",
    "- <li>item</li>\n- [x](javascript:void 0)",
    "| a | <script>b</script> |\n|---|---|\n| <img src=x> | [l](javascript:1) |",
    '| "><script>x</script> | b |\n|---|---|\n| 1 | 2 |',
    "```\n<script>never closed",
    "~~~html\n<iframe src=//example.test></iframe>\n~~~",
    "&lt;script&gt; &amp; &#x3c;script&#x3e;",
    "<!-- comment --><style>body{display:none}</style>",
    "<svg/onload=alert(1)>\"'",
    "text\x00with\x1bcontrol <b>chars</b>",
    "*" * 5000,
    "`" * 5001,
    "|" * 3000 + "\n" + "|-" * 3000,
    "#" * 10 + " not a heading <u>x</u>",
]


def tags(out: str) -> list[str]:
    return re.findall(r"<[^>]*>?", out)


@pytest.mark.parametrize("text", HOSTILE)
def test_hostile_text_gets_only_the_renderers_own_tags(text):
    out = str(markdown.render(text))
    assert all(ALLOWED.fullmatch(t) for t in tags(out)), out
    low = out.lower()
    assert "<a" not in low and "<img" not in low and "<script" not in low


def test_nothing_in_any_position_passes_through_unescaped():
    # The same hostile string in every place the renderer puts text.
    x = "<x-evil a='1' b=\"2\">&"
    text = (
        f"# {x}\n\n{x} **{x}** *{x}* `{x}`\n\n- {x}\n\n1. {x}\n\n"
        f"| {x} | h |\n|---|---|\n| {x} | {x} |\n\n```\n{x}\n```\n"
    )
    out = str(markdown.render(text))
    assert "<x-evil" not in out
    assert out.count("&lt;x-evil") == 11  # nine as text, two as a cell's data-label
    assert all(ALLOWED.fullmatch(t) for t in tags(out))


def test_links_and_images_stay_plain_text():
    out = str(
        markdown.render(
            "See [the page](https://example.test/a) and ![pic](https://example.test/p.png)."
        )
    )
    assert out == (
        "<p>See [the page](https://example.test/a) and ![pic](https://example.test/p.png).</p>"
    )


def test_the_subset_is_rendered():
    text = (
        "# Title\n\nSome **bold**, *italic* and `code`.\nSame paragraph.\n\n"
        "## Steps\n\n- one\n- two\n  wrapped\n\n1. first\n2) second\n\n"
        "| Disk | Used |\n|------|-----:|\n| sda | 81% |\n| sdb |\n\n"
        "```sh\ndf -h\n```\n\n---\n\n#### Small\n"
    )
    assert str(markdown.render(text)) == (
        "<h3>Title</h3>"
        "<p>Some <strong>bold</strong>, <em>italic</em> and <code>code</code>. Same paragraph.</p>"
        "<h3>Steps</h3>"
        "<ul><li>one</li><li>two wrapped</li></ul>"
        "<ol><li>first</li><li>second</li></ol>"
        '<div class="scroll" tabindex="0" role="region" aria-label="Table">'
        "<table><thead><tr><th>Disk</th><th>Used</th></tr></thead><tbody>"
        '<tr><td>sda</td><td data-label="Used">81%</td></tr>'
        '<tr><td>sdb</td><td data-label="Used"></td></tr>'
        "</tbody></table></div>"
        "<pre><code>df -h</code></pre>"
        "<h4>Small</h4>"
    )


def test_an_unclosed_fence_keeps_the_rest_as_code():
    out = str(markdown.render("before\n```\n# not a heading\n<b>x</b>"))
    assert out == "<p>before</p><pre><code># not a heading\n&lt;b&gt;x&lt;/b&gt;</code></pre>"


def test_names_with_underscores_are_not_emphasis():
    assert str(markdown.render("max_age_s and every_s")) == "<p>max_age_s and every_s</p>"


def test_the_phone_gets_plain_text_blocks():
    text = "# T\n\nA **b** `c`\n\n- x *y*\n\n| H |\n|---|\n| `v` |\n\n```\nraw <b>\n```"
    assert markdown.plain(markdown.blocks(text)) == [
        {"type": "heading", "level": 1, "text": "T"},
        {"type": "paragraph", "text": "A b c"},
        {"type": "list", "ordered": False, "items": ["x y"]},
        {"type": "table", "header": ["H"], "rows": [["v"]]},
        {"type": "code", "text": "raw <b>"},
    ]


def test_empty_and_odd_input_never_raises():
    for text in ("", "\n\n", "|", "|\n|-", "- ", "1.", "```", "#", "\r\n\r", "\t- x\n\ty"):
        markdown.plain(markdown.blocks(text))
        markdown.render(text)
    assert len(markdown.blocks("a\n\n" * 5000)) == markdown.MAX_BLOCKS
