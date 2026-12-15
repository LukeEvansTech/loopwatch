"""The Report renderer is a security boundary: whatever the text, the page gets only the tags
the renderer writes itself, and never an image, the report's own HTML or a link whose words
differ from its address."""

import html
import re

import pytest
from fieldkit import markdown

# Every tag the renderer may write. Anything else in the output is a hole.
ALLOWED = re.compile(
    r"</?(?:h3|h4|p|ul|ol|li|strong|em|code|pre|table|thead|tbody|tr|th)>"
    r'|<ol start="\d+">'
    r'|<td(?: data-label="[^"<>]*")?>|</td>'
    r'|<a href="(https://[^"<>\s]+)" dir="ltr" target="_blank" rel="noopener noreferrer">|</a>'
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
    "2. <b>check</b>\n3. <i>again</i>",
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
    assert "<img" not in low and "<script" not in low
    # Every link's words are its own address.
    for href, words in re.findall(r'<a href="([^"]*)"[^>]*>(.*?)</a>', out):
        assert href == words and href.startswith("https://")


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
    a = '<a href="{0}" dir="ltr" target="_blank" rel="noopener noreferrer">{0}</a>'
    assert out == (
        f"<p>See [the page]({a.format('https://example.test/a')})"
        f" and ![pic]({a.format('https://example.test/p.png')}).</p>"
    )


@pytest.mark.parametrize(
    ("text", "href"),
    [
        (
            "Game £26.69 Good https://shop.example.test/itm/168915840548",
            "https://shop.example.test/itm/168915840548",
        ),
        ("see https://example.test/a?b=1&c=2.", "https://example.test/a?b=1&c=2"),
        ("(https://example.test/x) - check", "https://example.test/x"),
        ("at https://example.test/O'Reilly's now", "https://example.test/O'Reilly's"),
        ("'https://example.test/q'", "https://example.test/q"),
        ("https://example.test/search?q=[python]", "https://example.test/search?q=[python]"),
        ("[https://example.test/x]", "https://example.test/x"),
        ("https://example.test./path", "https://example.test./path"),
        ("Go to https://example.test.", "https://example.test"),
        ("Open \u201chttps://example.test/report\u201d", "https://example.test/report"),
        ("(https://example.test).", "https://example.test"),
        (
            "https://example.test/wiki/Function_(maths)",
            "https://example.test/wiki/Function_(maths)",
        ),
        ("(see https://example.test/wiki/F_(m)).", "https://example.test/wiki/F_(m)"),
    ],
)
def test_a_bare_https_address_is_a_link_to_exactly_what_it_shows(text, href):
    out = str(markdown.linked(text))
    found = re.findall(
        r'<a href="([^"]*)" dir="ltr" target="_blank" rel="noopener noreferrer">(.*?)</a>', out
    )
    assert [(html.unescape(h), html.unescape(w)) for h, w in found] == [(href, href)]


@pytest.mark.parametrize(
    "text",
    [
        "http://example.test/plain",
        "javascript:alert(1)",
        "xhttps://example.test",
        "https://",
        "https://-bad",
        "https://good.example.test@evil.example.test/x",
        "https://www.b\u00fccher.example.test/page",
        "https://example.test:99999999/x",
        "https://shop.\u4f8b\u3048.test/item",
        "\u202ehttps://evil.example.test/tset.elpmaxe.detsurt//:sptth\u202c",
        "see \u2067 and https://example.test/a",
        "https://exam\u200bple.test/a",
        "https://user:password@evil.example.test/path",
        '<a href="https:">x</a>',
        "`https://example.test/in-code`",
        None,
    ],
)
def test_nothing_else_becomes_a_link(text):
    out = str(markdown.render(text) if text and text.startswith("`") else markdown.linked(text))
    assert "<a " not in out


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


def test_a_long_run_of_closing_brackets_is_trimmed_quickly():
    import time

    start = time.monotonic()
    out = str(markdown.linked("https://example.test/a" + ")" * 99_000))
    assert time.monotonic() - start < 0.5
    assert 'href="https://example.test/a"' in out
    start = time.monotonic()
    markdown.render("[a](https://x.example.test/a)" * 3000 + "**done**")
    assert time.monotonic() - start < 0.5


@pytest.mark.parametrize(
    "text",
    [
        "https://attacker.example.test**.trusted.example.test**/login",
        "https://attacker.example.test.**trusted.example.test**/login",
        "https://trusted.example.test/**docs**?next=https://other.example.test/file",
        "**https://trusted.example.test/**https://other.example.test/file",
        "https://attacker.example.test)*.trusted.example.test*",
        "https://example.test/search?q=foo*bar*baz",
        "https://example.test/a`b`",
    ],
)
def test_an_address_that_runs_into_styled_text_is_not_a_link(text):
    assert "<a " not in str(markdown.render(text))


def test_an_address_before_later_styled_text_is_still_a_link():
    out = str(markdown.render("see https://example.test/a then **done**"))
    assert 'href="https://example.test/a"' in out and "<strong>done</strong>" in out


def test_adjacent_markdown_links_are_two_links():
    out = str(markdown.linked("[one](https://a.example.test/one)[two](https://b.example.test/two)"))
    assert re.findall(r'href="([^"]*)"', out) == [
        "https://a.example.test/one",
        "https://b.example.test/two",
    ]
