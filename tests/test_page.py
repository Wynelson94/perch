"""The page's files, read as text. What the page does in a browser is in page_check.py."""

from __future__ import annotations

import re
from html.parser import HTMLParser

import pytest
from perch import server, store

WEB = server.HERE / "web"
PRIVATE_TYPING = {  # browsers can send what is typed to their maker for these
    "spellcheck": "false",
    "writingsuggestions": "false",
    "autocorrect": "off",
    "autocapitalize": "off",
    "autocomplete": "off",
}


class Tags(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.found: list[tuple[str, dict[str, str | None]]] = []

    def handle_starttag(self, tag, attrs):
        self.found.append((tag, dict(attrs)))


@pytest.fixture
def tags():
    parser = Tags()
    parser.feed((WEB / "index.html").read_text(encoding="utf-8"))
    return parser.found


@pytest.fixture
def script():
    return (WEB / "app.js").read_text(encoding="utf-8")


def test_nothing_typed_is_offered_to_the_browsers_maker(tags):
    boxes = [attrs for tag, attrs in tags if tag in ("input", "textarea")]
    assert len(boxes) >= 3  # a post, a search, the owner's name
    for box in boxes:
        assert {name: box.get(name) for name in PRIVATE_TYPING} == PRIVATE_TYPING, box.get("id")


def test_the_page_makes_no_text_box_the_check_above_would_miss(script):
    assert not re.search(r"contenteditable|designMode|['\"](?:input|textarea)['\"]", script, re.I)


def test_every_card_of_a_window_says_what_to_do_about_it(script):
    says = re.search(r"const ANSWER = \{.*?\n(.*?)\n\};", script, re.S)[1]
    assert set(re.findall(r"^  (\w+): '", says, re.M)) == set(store.WINDOW_KINDS)


def test_nothing_shown_is_offered_for_translation(tags):
    assert ("html", {"lang": "en", "translate": "no"}) in tags
    assert ("meta", {"name": "google", "content": "notranslate"}) in tags


def test_text_can_never_become_part_of_the_page(script):
    ways = (
        r"innerHTML|outerHTML|insertAdjacentHTML|setHTML|document\.write|srcdoc|DOMParser"
        r"|createContextualFragment|\beval\b|new Function|javascript:"
    )
    assert not re.findall(ways, script)


def test_the_page_has_no_code_or_style_of_its_own_in_the_html(tags):
    """The security policy would block it, so it would be dead weight that looks alive."""
    for tag, attrs in tags:
        assert tag != "style" and "style" not in attrs
        assert not [name for name in attrs if name.startswith("on")]
        assert tag != "script" or attrs.get("src") == "/app.js"


def test_every_request_stays_where_it_was_sent(script):
    """No answer may send the page's text on to another address, or leave it in the cache."""
    assert "const ONLY_HERE = { redirect: 'error', cache: 'no-store' };" in script
    assert script.count("fetch(") == script.count("...ONLY_HERE,") == 2
