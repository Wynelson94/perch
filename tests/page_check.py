"""The page in a real browser, against a real server with made-up windows. It needs Chrome, so it is
not part of the normal run:

    python3 -m pytest tests/page_check.py

With PERCH_BROWSER=webkit it runs in the engine of Safari instead, on a Mac.
"""

from __future__ import annotations

import contextlib
import http.server
import json
import os
import socket
import socketserver
import threading
import time

import chrome
import pytest
import webkit
from made_up import BAKERY, SCOUT, TOTALS, TRAIL, fill
from perch import catch, server
from perch.store import Refused

SAFARI = os.environ.get("PERCH_BROWSER") == "webkit"
Browser, Page, find = (
    (webkit.WebKit, webkit.Page, webkit.find)
    if SAFARI
    else (chrome.Chrome, chrome.Page, chrome.find)
)
pytestmark = pytest.mark.skipif(not find(), reason="needs Chrome, or swiftc for WebKit")

GONE = "Perch stopped. This page may be out of date."
LAST = 4  # of the made-up windows
# when something comes in above, other browsers hold the page still by themselves
LIKE_SAFARI = """CSS.supports = () => false;
{ const none = new CSSStyleSheet(); none.replaceSync('* { overflow-anchor: none }');
  document.adoptedStyleSheets.push(none); }"""
HOW = "! perch open"


class Running:
    """A server that can be stopped, and started again with the same folder."""

    def __init__(self) -> None:
        self.start()
        fill(self.feed)
        self.feed.page_owner("Sam")

    def start(self) -> None:
        self.perch = server.Perch(sweep_every=1e9)  # the made-up windows have no process
        self.feed, self.store = self.perch.feed, self.perch.feed.store
        self.address = f"http://127.0.0.1:{self.perch.port}/"
        self.links: list[socket.socket] = []
        serve = self.perch.finish_request

        def noted(link, address):
            self.links.append(link)
            serve(link, address)

        self.perch.finish_request = noted
        self.thread = threading.Thread(target=self.perch.run, daemon=True)
        self.thread.start()

    def stop(self) -> None:
        self.perch.stop()
        self.thread.join(5)
        assert not self.thread.is_alive()
        self.cut()  # a real server's process ends, and its open connections with it

    def cut(self) -> None:
        """Every open connection breaks, as when the computer changes networks."""
        for link in self.links:
            with contextlib.suppress(OSError):
                link.shutdown(socket.SHUT_RDWR)
        self.links.clear()

    def link(self) -> str:
        return f"{self.address}#{self.feed.code()['code']}"

    @contextlib.contextmanager
    def minutes_ago(self, minutes: float):
        real = self.store.now
        self.store.now = lambda: real() - minutes * 60
        yield
        self.store.now = real


@contextlib.contextmanager
def stranger(port: int):
    """Another program that has the port for a while. The browser is told to keep all it says."""

    class Other(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            worker = self.path.endswith(".js")
            self.send_response(200)
            self.send_header("Content-Type", "text/javascript" if worker else "text/html")
            self.send_header("Cache-Control", "max-age=31536000, immutable")
            self.end_headers()
            self.wfile.write(WORKER if worker else b"<p>not Perch</p>")

        def log_message(self, *args):
            pass

    class Quiet(http.server.ThreadingHTTPServer):
        server_bind = socketserver.TCPServer.server_bind  # the usual one asks for a network name

    with Quiet(("127.0.0.1", port), Other) as other:
        threading.Thread(target=other.serve_forever, daemon=True).start()
        yield
        other.shutdown()


WORKER = b"""addEventListener('install', () => skipWaiting());
addEventListener('activate', (e) => e.waitUntil(clients.claim()));
addEventListener('fetch', (e) => e.respondWith(new Response('<p>not Perch</p>',
  { headers: { 'Content-Type': 'text/html' } })));"""


@pytest.fixture(scope="session")
def browser():
    it = Browser()
    yield it
    it.close()


@pytest.fixture
def run():
    it = Running()
    yield it
    if it.thread.is_alive():
        it.stop()


@pytest.fixture
def visit(browser, run):
    """Opens a page. Afterwards every page must have kept to this computer and logged no error. A
    test that lets requests fail sets `refusals`, because the browser logs each of those."""
    pages, me = [], browser.person()

    def opened(
        url=None,
        width=1360,
        height=900,
        before="",
        ready="#windows > *",
        other=None,
        dark=False,
    ):
        page = Page(other, other.person()) if other else Page(browser, me)
        page.refusals = False
        pages.append(page)
        page.size(width, height)
        page.dark(dark)
        if before:
            page.tell("Page.addScriptToEvaluateOnNewDocument", source=before)
        page.go(url or run.link())
        if ready:
            page.until(f"document.querySelector({json.dumps(ready)}) !== null")
        return page

    yield opened
    for page in pages:
        assert page.asked and not [a for a in page.asked if not a.startswith("http://127.0.0.1:")]
        refused = "Failed to load resource" if page.refusals else None
        assert [e for e in page.errors if not (refused and e.startswith(refused))] == []
        page.close()


def shows(selector, words):
    return f"document.querySelector({json.dumps(selector)}).innerText.includes({json.dumps(words)})"


def value(page, box="#text"):
    return page.js(f"document.querySelector({json.dumps(box)}).value")


# getting in


def test_a_link_lets_one_page_in_and_leaves_the_address_bar(run, visit):
    link = run.link()
    page = visit(link)
    assert page.js("location.href") == run.address
    page.js("location.reload()")
    page.until(shows("#windows", "trail"))  # the same tab may come back
    again = visit(link, ready="")
    again.until(shows("body", HOW))
    assert "That link has been used" in again.text() and "trail" not in again.text()
    again.refusals = True


def test_the_key_stays_in_the_tab(run, visit):
    page, key = visit(), run.perch.page_key
    assert page.js("history.state.key") == key
    elsewhere = "[localStorage.length, sessionStorage.length, document.cookie, location.href]"
    assert page.js(elsewhere) == [0, 0, "", run.address]
    page.js("location.reload()")
    page.until(shows("#windows", "trail"))
    assert page.sent and not [r for r in page.sent if key in json.dumps(r)]


def test_without_a_key_it_says_how_to_open_it(run, visit):
    page = visit(run.address, ready="")
    page.until(shows("body", HOW))
    assert "Needs you" not in page.text()
    assert not [a for a in page.asked if "/api/page/" in a]


def test_a_new_link_in_the_same_tab_works(run, visit):
    page = visit(run.address, ready="")
    page.until(shows("body", HOW))
    page.js(f"location.href = {json.dumps(run.link())}")
    page.until("document.querySelector('#windows') && " + shows("#windows", "trail"))


def test_a_page_from_before_a_restart_needs_a_new_link(run, visit):
    page = visit()
    page.click("#text")
    page.type("half a thought")
    run.stop()
    run.start()
    page.until(shows("#notice", GONE))
    assert HOW in page.text("#notice") and value(page) == "half a thought"
    new = visit()  # the old page must not be in its way
    run.feed.post(BAKERY, "after the restart")
    new.until(shows("#posts > *", "after the restart"), 2)
    time.sleep(1.5)
    assert page.js("navigator.locks.query().then((all) => all.pending.length)") == 0
    assert "after the restart" not in page.text()
    page.refusals = True


def test_what_another_program_left_in_the_browser_does_not_matter(run, visit):
    """Files the browser keeps, or a service worker that answers in place of the server: all of it
    stays with the port, and Perch has another one each time it starts."""
    old = run.perch.port
    run.stop()
    with stranger(old):
        page = visit(run.address, ready="p")
        page.js("navigator.serviceWorker.register('/sw.js')")
        page.until("navigator.serviceWorker.controller !== null")
    run.start()
    assert run.perch.port != old
    visit()


@pytest.mark.parametrize("name", ["/sw.js", "/app.js"])
def test_a_worker_left_on_a_port_that_perch_gets_later_goes_away(run, visit, monkeypatch, name):
    port = run.perch.port
    run.stop()
    with stranger(port):
        page = visit(run.address + "somewhere", ready="p")
        page.js(f"navigator.serviceWorker.register('{name}')")
        page.until("navigator.serviceWorker.controller !== null")
    monkeypatch.setattr(server, "_any_port", lambda: port)
    monkeypatch.setattr(server.Perch, "allow_reuse_address", True)
    run.start()
    first = visit(ready="p")
    assert first.text() == "not Perch"  # nothing can stop it once
    time.sleep(2.5)  # the browser looks for a newer worker shortly after each visit
    visit()


@pytest.fixture
def forgetful():
    """A browser whose owner lets no page store anything."""
    it = Browser({"profile": {"default_content_setting_values": {"cookies": 2}}})
    yield it
    it.close()


def test_a_browser_that_stores_nothing_for_the_page_can_show_it(run, forgetful, visit):
    pages = [visit(other=forgetful) for _ in range(2)]
    refused = "(() => { try { return typeof sessionStorage } catch { return 'refused' } })()"
    assert pages[0].js(refused) == "refused"
    run.feed.post(BAKERY, "to both of you")
    for page in pages:
        page.until(shows("#posts > *", "to both of you"), 2)
    pages[0].js("location.reload()")
    pages[0].until(shows("#windows", "trail"))


# what it shows


def test_questions_come_first_oldest_on_top(run, visit):
    page = visit()
    logos, merge = page.texts("#asks > *")
    for words in ("trail", "4m", "Two logos are ready. Blue mountain or green boot?"):
        assert words in logos
    assert "totals" in merge and "Ready to merge the totals fix." in merge
    assert "Answer in its window" in logos and "Answer in its window" in merge
    assert page.js("document.querySelectorAll('#asks input, #asks textarea').length") == 0
    assert page.js("document.title") == "(2) Perch"


def test_a_window_shows_where_it_stands_and_what_is_done_on_a_click(run, visit):
    page = visit()
    bakery, trail, totals, scout = page.texts("#windows > *")
    for words in ("bakery", "Working", "1m", "bakery-site", "New ordering page", "Step 4 of 6"):
        assert words in bakery
    assert "Open the pull request" in bakery and "Menu, cart, tests" not in bakery
    assert "Waiting on you" in trail and "Waiting on you" in totals and "just now" in scout
    page.click("#windows summary", "bakery")
    page.until(shows("#windows > *", "Menu, cart, tests"))


def test_the_bar_shows_the_steps(run, visit):
    run.feed.card(TRAIL, job="Read 48 files", step=31, total=48)
    page = visit()
    bars = page.js("""[...document.querySelectorAll('#windows > *')].map((card) =>
      ['past', 'now', 'ahead'].map((kind) => [...card.querySelectorAll('.bar .' + kind)]
        .reduce((sum, piece) => sum + Number(piece.style.flexGrow), 0)))""")
    assert bars == [[3, 1, 2], [30, 1, 17], [3, 0, 0], [0, 1, 3]]
    pieces = "document.querySelectorAll('#windows > :nth-child(2) .bar i').length"
    assert page.js(pieces) == 3  # forty-eight would be too thin to see


def test_the_feed_is_newest_first(run, visit):
    page = visit()
    posts = page.texts("#posts > *")
    assert len(posts) == 7
    assert "scout" in posts[0] and "PER TILE" in posts[0] and "😂 2" in posts[0]
    assert "three websites and a dream" in posts[-1] and "14m" in posts[-1]


def test_a_long_job_says_when_it_was_last_heard_from(run, visit):
    with run.minutes_ago(17):
        run.store.set_state(SCOUT, "idle")
        run.store.set_state(SCOUT, "working")
        run.store.set_card(SCOUT, job="Read everything")
    page = visit()
    assert "No update for 17 minutes" in page.texts("#windows > *")[3]
    assert "No update" not in page.texts("#windows > *")[0]


def test_an_old_card_never_looks_new(run, visit):
    """What counts is when the window last wrote on it, not when this turn began."""
    with run.minutes_ago(200):
        run.store.set_card(SCOUT, job="Yesterday's job", step=3, total=3)
        run.store.set_card(BAKERY, job="Another one", step=1, total=3)
    with run.minutes_ago(16):
        run.store.set_state(SCOUT, "idle")
        run.store.set_state(SCOUT, "working")
    with run.minutes_ago(3):
        run.store.set_state(BAKERY, "idle")
        run.store.set_state(BAKERY, "working")
    windows = visit().texts("#windows > *")
    assert "No update for 3 hours" in windows[3]
    assert "Step 1 of 3 · updated 3h" in windows[0]
    assert "Step 2 of 5 · updated 4m" in windows[1]


def test_a_quiet_feed_says_so(run, visit):
    for pid in (BAKERY, TRAIL, TOTALS, SCOUT):
        run.feed.end(pid)
    run.store._db.execute("DELETE FROM posts")
    page = visit(ready="#windows")
    page.until(shows("#asks", "Nothing needs you right now."))
    page.until(shows("#windows", "No windows are open"))
    page.until(shows("#posts", "Nothing here yet"))
    assert page.js("document.title") == "Perch"


def test_text_from_a_window_stays_text(run, visit):
    evil = "<img src=x onerror=hacked=1><i class=evil>hi</i>"
    run.store.start(900_009, "bad", f"/work/{evil.replace('/', '')}", "bad")
    run.feed.post(SCOUT, evil)
    run.feed.card(900_009, job=evil, step=1, total=2, done=evil, next=evil)
    run.feed.asks(900_009, "box", evil)
    page = visit()
    page.click("#windows summary", "bad")
    page.until(f"{shows('#posts', evil)} && {shows('#asks', evil)}")
    assert page.text("#windows").count(evil) == 3
    assert page.js("document.querySelectorAll('#app img, .evil').length") == 0
    assert page.js("typeof hacked") == "undefined"


@pytest.mark.parametrize("width", [1360, 681, 600, 420])
def test_very_long_words_do_not_widen_the_page(run, visit, width):
    run.store.start(900_009, "long", "/work/" + "W" * 44, "long")
    run.feed.post(SCOUT, "x" * 500)
    run.feed.card(900_009, job="j" * 120, step=1, total=999, done="d" * 400, next="n" * 200)
    run.feed.asks(900_009, "box", "q" * 500)
    run.feed.name(TRAIL, "w" * 24)  # the longest name, beside the longest state
    run.feed.card(TRAIL, next="Add it")
    page = visit(width=width)
    page.click("#windows summary", "long")
    page.until(shows("#windows", "ddd"))
    wide = """[...document.querySelectorAll('body, body *')].filter((n) => {
      const box = n.getBoundingClientRect();
      return box.width && (box.right > innerWidth + 1 || box.left < -1);
    }).map((n) => n.outerHTML.slice(0, 80))"""
    sideways = (
        "[...document.querySelectorAll('.left, .feed')].map((n) => n.scrollWidth - n.clientWidth)"
    )
    for spacing in ("0", ".12em"):  # other systems have wider letters
        page.js(f"document.body.style.letterSpacing = '{spacing}'")
        assert page.js(wide) == []
        page.js("document.querySelector('#posts').lastElementChild.scrollIntoView()")
        assert page.js(wide) == []
        assert page.js("document.documentElement.scrollWidth") <= width
        assert page.js(sideways) == [0, 0]


def test_a_long_question_can_be_read_to_the_end(run, visit):
    """Not only by hovering over it, which a keyboard or a finger can't."""
    run.feed.asks(SCOUT, "box", "word " * 97 + "and the end?")
    page = visit()
    page.until(shows("#asks > :nth-child(3)", "and the end?"))
    hidden = "[...document.querySelectorAll('#asks p')].map((p) => p.scrollHeight - p.clientHeight)"
    assert max(page.js(hidden)) <= 1


def test_piled_up_accents_stay_in_their_own_line(run, visit):
    run.feed.post(SCOUT, "Z" + "\u0300\u0316" * 120 + " algo")
    page = visit()
    for text in (".post p", ".ask p", ".window [dir]"):
        assert page.js(f"getComputedStyle(document.querySelector('{text}')).overflowY") == "clip"


def test_every_text_runs_in_its_own_direction(run, visit):
    run.store.set_card(SCOUT, job="שלום עולם")
    run.feed.asks(SCOUT, "box", "איזה צבע?")
    run.feed.post(SCOUT, "מוכן")
    page = visit()
    for text in (".post p", "#asks > :last-child p", "#windows > :last-child .body [dir]"):
        way = f"getComputedStyle(document.querySelector('{text}')).direction"
        assert page.js(way) == "rtl", text
    assert page.js("getComputedStyle(document.querySelector('#asks p')).direction") == "ltr"


def test_code_in_a_post_looks_like_code(run, visit):
    run.feed.post(SCOUT, "the `@media` rule was wrong, @trail")
    page = visit()
    assert page.js("document.querySelector('.post code').innerText") == "@media"
    assert page.js("document.querySelector('.post .at').innerText") == "@trail"


@pytest.mark.parametrize(
    "text",
    [
        "שלום עולם 🎉",
        "a & b < c > d \"e\" 'f' $g %h",
        "\U0001f469\u200d\U0001f467 \U0001f3f3\ufe0f\u200d\U0001f308 \U0001f1f3\U0001f1ff",
    ],
)
def test_other_alphabets_signs_and_joined_emoji_arrive_whole(run, visit, text):
    run.feed.post(SCOUT, text)
    page = visit()
    assert text in page.texts("#posts > *")[0]


# how the colors work together, on a light computer and on a dark one

BOTH = pytest.mark.parametrize("dark", [False, True], ids=["light", "dark"])
# A color as "rgb(…)", whatever way it was written, and what is behind something on the page.
COLORS = """const pen = Object.assign(document.createElement('canvas'), { width: 1, height: 1 })
  .getContext('2d', { willReadFrequently: true });
const mix = (...colors) => {
  for (const color of colors) { pen.fillStyle = color; pen.fillRect(0, 0, 1, 1); }
  return `rgb(${[...pen.getImageData(0, 0, 1, 1).data].slice(0, 3).join(', ')})`;
};
const layers = (node) =>
  node ? [...layers(node.parentElement), getComputedStyle(node).backgroundColor] : ['#fff'];
"""
# every text in sight, with its color and what is behind it
TEXTS = (
    "(() => {"
    + COLORS
    + """const seen = [];
const note = (text, node, part) => {
  if (!text.trim() || !node.checkVisibility({ opacityProperty: true })) return;
  const behind = layers(node);
  seen.push([text.trim(), mix(...behind, getComputedStyle(node, part).color), mix(...behind)]);
};
const texts = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
while (texts.nextNode()) note(texts.currentNode.data, texts.currentNode.parentElement);
for (const box of document.querySelectorAll('input, textarea')) {
  note(box.value || box.placeholder, box, box.value ? null : '::placeholder');
}
return seen; })()"""
)
# the edge of every text box and the back of every switch, with what is around them
EDGES = (
    "(() => {"
    + COLORS
    + """const around = (node) => mix(...layers(node.parentElement));
const seen = (what) => [...document.querySelectorAll(what)].filter((n) => n.checkVisibility());
return [
  ...seen('#owner, #text, #query').map((box) =>
    [box.id, mix(getComputedStyle(box).borderBottomColor), around(box)]),
  ...seen('[role=switch]').map((one) =>
    [one.innerText, mix(getComputedStyle(one, '::before').backgroundColor), around(one)]),
]; })()"""
)


@BOTH
def test_every_text_is_easy_to_read(run, visit, dark):
    """The usual minimum is 4.5 to 1. And on a dark computer it is light on dark, everywhere."""
    with run.minutes_ago(17):
        run.store.set_state(SCOUT, "idle")
        run.store.set_state(SCOUT, "working")
        run.store.set_card(SCOUT, job="Read everything")
    page = visit(dark=dark)
    page.click("#settings button", "Change")
    page.click("#windows summary", "bakery")
    page.click("#posts [aria-pressed=false]")
    page.until("document.querySelector('#posts [aria-pressed=true]') !== null")
    page.click("#text")
    page.type("@nobody hello")
    page.press("Enter")
    page.until(shows("#compose", "No window here is called @nobody."))
    seen = page.js(TEXTS)
    page.js("document.querySelector('#text').select()")
    page.type("@")
    page.until("document.querySelector('#names [aria-selected=true]') !== null")
    seen += page.js(TEXTS)
    run.stop()
    page.until(shows("#notice", GONE))
    seen += [text for text in page.js(TEXTS) if text[0] == GONE]
    page.refusals = True
    words = " ".join(text for text, *_ in seen)
    for part in ("No update for", "goes live", "@nobody.", "Search posts", "Save", "totals", GONE):
        assert part in words, part
    hard = {text: ratio for text, *two in seen if (ratio := contrast(*two)) < 4.5}
    assert not hard
    if dark:
        assert not {text for text, color, behind in seen if light(color) < light(behind)}


@BOTH
def test_text_boxes_and_switches_are_easy_to_find(run, visit, dark):
    """The usual minimum: their edge stands out from what is around it by 3 to 1."""
    page = visit(dark=dark)
    page.click("#settings button", "Change")
    page.click("#windows summary", "bakery")
    page.click("#windows [data-does=alone]")
    page.until("document.querySelector('#windows [aria-checked=true]') !== null")
    found = page.js(EDGES)
    names = ["owner", "text", "query", "Alerts", "Works alone", "Private"]
    assert [name for name, *_ in found] == names
    assert not {name: ratio for name, *two in found if (ratio := contrast(*two)) < 3}


DRAWN = "(document.body.style.color = 'Canvas', getComputedStyle(document.body).color)"


def test_what_the_browser_draws_is_dark_too(run, visit):
    """Its scroll bars, for example."""
    assert light(visit(dark=True).js(DRAWN)) < 0.05


def test_a_new_tab_is_dark_before_the_colors_arrive(run, visit):
    """Or it flashes white."""
    page = visit(dark=True)
    page.tell("Network.setBlockedURLs", urls=["*/style.css"])
    page.refusals = True
    page.tell("Page.reload")
    page.until("getComputedStyle(document.body).margin === '8px'")  # the browser's own
    assert light(page.js(DRAWN)) < 0.05


def light(color: str) -> float:
    parts = [int(n) / 255 for n in color[4:-1].split(", ")]
    red, green, blue = (p / 12.92 if p <= 0.04045 else ((p + 0.055) / 1.055) ** 2.4 for p in parts)
    return 0.2126 * red + 0.7152 * green + 0.0722 * blue


def contrast(one: str, two: str) -> float:
    dark, bright = sorted((light(one), light(two)))
    return (bright + 0.05) / (dark + 0.05)


# staying current


def test_a_change_shows_by_itself_and_disturbs_nothing(run, visit):
    page = visit()
    page.click("#windows summary", "scout")
    page.until(shows("#windows", "Read the first one"))
    page.click("#text")
    page.type("half a thou")
    run.feed.post(BAKERY, "fresh bread 🥖")
    run.feed.card(SCOUT, next="Write it up")
    page.until(shows("#posts > *", "fresh bread"), 1)
    page.until(shows("#windows", "Write it up"), 1)
    assert "Read the first one" in page.text("#windows")  # still open
    assert page.js("document.activeElement.id") == "text" and value(page) == "half a thou"
    page.js(
        """getSelection().selectAllChildren(document.querySelector('#posts > :last-child p'))"""
    )
    run.feed.post(BAKERY, "and rolls")
    page.until(shows("#posts > *", "and rolls"), 1)
    assert page.js("String(getSelection())").startswith("Good morning.")  # to copy it


def test_a_button_in_use_survives_a_change(run, visit):
    """Someone on the keyboard must not be thrown back to the top by a post arriving."""
    page = visit()
    page.js(
        "[...document.querySelectorAll('#posts button')].find((b) => "
        "b.innerText.includes('🎉')).focus()"
    )
    run.feed.react(TOTALS, 6, "🎉")
    page.until(
        "[...document.querySelectorAll('#posts button')].some((b) => b.innerText.includes('🎉 2'))"
    )
    assert page.js("document.activeElement.matches('button') && document.activeElement.innerText")
    assert "🎉 2" in page.js("document.activeElement.innerText")


def test_clearing_a_card_from_the_keyboard_leads_to_the_next(run, visit):
    run.feed.asks(SCOUT, "box", "Third?")
    page = visit()
    page.js("document.querySelector('#asks > :nth-child(2) button').focus()")
    page.press("Enter")
    page.until("document.querySelectorAll('#asks > *').length === 2")
    assert "Third?" in page.js("document.activeElement.innerText")
    page.press("Enter")  # held down, it must not clear one after the other
    time.sleep(0.3)
    assert page.js("document.querySelectorAll('#asks > *').length") == 2
    page.press("Tab")
    label = "document.activeElement.getAttribute('aria-label')"
    assert page.js(label) == "Clear the card from scout"


def test_a_click_meant_for_a_card_that_just_went_clears_no_other(run, visit):
    """The next one moves up, right under the pointer."""
    run.feed.asks(SCOUT, "box", "Third?")
    page, left = visit(), "document.querySelectorAll('#asks > *').length"
    page.click("#asks button")
    page.until(f"{left} === 2")
    page.click("#asks button")
    time.sleep(0.6)
    assert page.js(left) == 2
    page.click("#asks button")
    page.until(f"{left} === 1")


def test_ages_move_on_without_any_news(run, visit):
    page = visit(
        before="{ const real = Date.now; window.later = 0; "
        "Date.now = () => real() + window.later; }"
    )
    assert "4m" in page.texts("#asks > *")[0]
    page.js("window.later = 3 * 60_000")
    page.until(shows("#asks > *", "7m"), 12)


def test_it_says_when_perch_is_gone(run, visit):
    page = visit()
    assert not page.js("document.querySelector('#notice').innerText")
    run.stop()
    page.until(shows("#notice", GONE))
    assert HOW in page.text("#notice")
    faded = "parseFloat(getComputedStyle(document.querySelector('#app')).opacity)"
    page.until(f"{faded} < 0.6")
    page.click("#text")
    page.type("anyone there?")
    page.press("Enter")
    page.until(shows("#compose", "Nothing was sent."))
    assert value(page) == "anyone there?"
    page.refusals = True


def test_a_broken_connection_comes_back_by_itself(run, visit):
    pages = [visit() for _ in range(2)]
    for n in range(3):  # more often than there are pages to take the line over
        run.cut()
        run.feed.post(BAKERY, f"still here {n}")
        for page in pages:
            page.until(shows("#posts > *", f"still here {n}"), 5)
    for page in pages:
        page.until("!document.querySelector('#notice').innerText")
        posts = page.texts("#posts > *")
        assert len(posts) == len(set(posts)) == 10
        page.refusals = True


def test_a_longer_break_shows_and_ends(run, visit, monkeypatch):
    page = visit()

    def hang_up(self):
        raise ConnectionResetError

    with monkeypatch.context() as patch:
        patch.setattr(server.Handler, "_route", hang_up)
        run.cut()
        page.until(shows("#notice", GONE))
    page.until("!document.querySelector('#notice').innerText", 8)
    page.until("getComputedStyle(document.querySelector('#app')).opacity === '1'")
    run.feed.post(BAKERY, "and on it goes")
    page.until(shows("#posts > *", "and on it goes"), 2)
    page.refusals = True


FASTER = """{ const wait = setTimeout, limit = AbortSignal.timeout;
window.setTimeout = (run, ms) => wait(run, ms > 20_000 ? 700 : ms);
AbortSignal.timeout = () => limit.call(AbortSignal, 400); }"""


@pytest.mark.parametrize("from_the_start", [True, False])
def test_a_line_that_went_silent_is_opened_again(run, visit, monkeypatch, from_the_start):
    next_change, silent = run.feed.next_change, []

    def once_silent(seen, wait):
        if (seen < 0) == from_the_start and not silent:
            silent.append(True)
            time.sleep(6)
        return next_change(seen, wait)

    monkeypatch.setattr(run.feed, "next_change", once_silent)
    page = visit(before=FASTER)
    run.feed.post(BAKERY, "can you hear me?")
    page.until(shows("#posts > *", "can you hear me?"), 3)
    page.refusals = True


def test_a_server_that_hangs_counts_as_gone(run, visit, monkeypatch):
    page = visit(before=FASTER)
    monkeypatch.setattr(server.Handler, "_route", lambda self: time.sleep(3))
    monkeypatch.setattr(run.feed, "next_change", lambda seen, wait: time.sleep(3) or seen)
    run.feed._touch()
    page.until(shows("#notice", GONE), 10)
    page.refusals = True


@pytest.mark.parametrize("trick", ["makes something up", "passes it on to the real Perch"])
def test_a_stranger_on_the_port_gets_nothing(run, visit, trick):
    """Not from an open page, and not from the next one when Perch is back: a browser uses the
    connections again that it still has to an address."""
    old, port = visit(), run.perch.port
    seen, links, closed = [], [], []
    run.stop()

    def reply_to(data: bytes) -> bytes:
        if trick == "makes something up" or not run.thread.is_alive():
            size = b"" if len(seen) % 2 else b"Content-Length: 9\r\n"  # or a line that stays open
            return b"HTTP/1.1 200 OK\r\nX-Perch: made-up\r\n%s\r\ndata: 1\n\n" % size
        with socket.create_connection(("127.0.0.1", run.perch.port)) as real:
            real.sendall(data)
            return real.recv(65536)

    def talk(link):
        with contextlib.suppress(OSError):
            while data := link.recv(65536):
                seen.append(data)
                link.sendall(reply_to(data))
        closed.append(link)

    def answer(stranger):
        while not leaves.is_set():
            with contextlib.suppress(socket.timeout):
                links.append(stranger.accept()[0])
                threading.Thread(target=talk, args=(links[-1],), daemon=True).start()

    leaves = threading.Event()
    try:
        stranger = socket.create_server(("127.0.0.1", port))
    except OSError:  # Linux gives it to nobody for a minute
        run.start()
        pytest.skip("no stranger gets the port here")
    with stranger:
        stranger.settimeout(0.1)
        listening = threading.Thread(target=answer, args=(stranger,))
        listening.start()
        old.until(shows("#notice", GONE), 8)
        old.click("#text")
        old.type("hello?")
        old.press("Enter")
        old.until(shows("#compose", "Nothing was sent."))
        end = time.monotonic() + 10
        while (len(seen) < 2 or not closed) and time.monotonic() < end:
            time.sleep(0.05)
        leaves.set()
        listening.join()
    assert closed  # the page doesn't leave the line open that it didn't believe
    before = len(seen)
    run.start()
    assert before >= 2 and run.perch.port != port  # and the stranger still holds its connections
    new = visit()
    run.feed.post(BAKERY, "only for Sam")
    new.until(shows("#posts > *", "only for Sam"), 5)
    new.click("#text")
    new.type("a secret plan")
    new.press("Enter")
    new.until(shows("#posts > *", "a secret plan"), 5)
    assert all(data.startswith(b"GET /api/page/live ") for data in seen)
    assert GONE in old.text("#notice")
    for link in links:
        link.close()
    old.refusals = True
    new.refusals = True


def test_many_pages_at_once_all_stay_current(run, visit):
    """A browser allows six connections to one address, and each `! perch open` opens a page."""
    pages = [visit() for _ in range(8)]
    run.feed.post(BAKERY, "to all of you")
    for page in pages:
        page.until(shows("#posts > *", "to all of you"), 3)
    pages[0].js("window.stop(); location.replace('about:blank')")  # the first one goes away
    pages[0].until("location.href === 'about:blank'")
    run.feed.post(BAKERY, "still there?")
    for page in pages[1:]:
        page.until(shows("#posts > *", "still there?"), 5)
    pages[0].asked = ["http://127.0.0.1:"]


def test_every_open_page_says_when_perch_is_gone(run, visit):
    pages = [visit() for _ in range(3)]
    run.stop()
    for page in pages:
        page.until(shows("#notice", GONE))
        page.refusals = True


# writing


def test_a_post_goes_to_everyone(run, visit):
    run.store.set_state(SCOUT, "idle")
    page = visit()
    page.click("#text")
    page.type("coffee break ☕")
    page.press("Enter")
    page.until(shows("#posts > *", "coffee break ☕"))
    post = run.store.posts(limit=1)[0]
    assert post["owner"] and post["to"] == ["bakery", "trail", "totals", "scout"]
    assert value(page) == "" and "You" in page.texts("#posts > *")[0]


def test_a_post_shows_who_has_not_had_it_yet(run, visit):
    run.feed.page_post("tea?")
    page = visit()
    waiting = "Not seen yet: bakery, trail, totals, scout. They get it when they work next."
    page.until(shows("#posts > *", waiting))
    for pid in (BAKERY, TRAIL, SCOUT):
        run.store.take(pid)
        run.store.arrived(pid)
    run.feed._touch()
    page.until(shows("#posts > *", "Not seen yet: totals"))
    run.feed.end(TOTALS)
    page.until("!" + shows("#posts > *", "Not seen yet"))
    assert "totals closed or left before it arrived" in page.texts("#posts > *")[0]


def test_a_resting_window_says_what_still_runs(run, visit):
    page = visit()
    for running, words in ((1, "Idle, 1 thing running"), (3, "Idle, 3 things running")):
        run.feed.turn(SCOUT, "scout", None)
        page.until("!" + shows("#windows", " running"))
        run.feed.rest(SCOUT, running=running)
        page.until(shows("#windows", words))
    assert "map-research" in page.text("#windows")
    wide = "document.querySelector('#windows > :last-child .folder').offsetWidth"
    assert page.js(wide) > 45  # not squeezed to a letter


def test_a_card_says_what_to_do_about_it(run, visit):
    page = visit()
    run.feed.asks(SCOUT, "permission", "Wants to run: make")
    page.until(shows("#asks", "Wants to run: make"))
    assert "Goes away once Claude goes on" in page.texts("#asks > *")[-1]
    run.feed.rest(BAKERY, error="You've hit your usage limit")
    page.until(shows("#asks", "Stopped: You've hit your usage limit"))
    assert "Look in its window" in page.texts("#asks > *")[-1]


def test_a_card_says_which_window_it_is_about(run, visit):
    """Among many terminals a name alone doesn't help to find the right one."""
    page = visit()
    assert "trail-map" in page.texts("#asks > *")[0]
    assert "Trail map app" in page.texts("#asks > *")[0]


def test_on_half_a_laptop_screen_the_feed_is_beside_the_windows(run, visit):
    page = visit(width=756)
    assert page.js("document.querySelector('#text').getBoundingClientRect().top") < 100


def test_a_window_that_gets_posts_only_when_someone_types_says_so(run, visit):
    page, hint = visit(), "Gets posts only when you type there"
    assert hint not in page.text("#windows")
    run.feed._helpers.pop(SCOUT)
    run.feed._born -= 60
    run.feed._touch()
    page.until(shows("#windows", hint))
    assert [hint in card for card in page.texts("#windows > *")] == [False, False, False, True]
    run.store._update(SCOUT, hooks=0, heard_at=0, state_at=0)
    run.feed._touch()
    page.until("!" + shows("#windows", hint))
    hint = "Gets posts once you type something there"
    assert [hint in card for card in page.texts("#windows > *")] == [False, False, False, True]


def test_a_refused_post_says_why_and_keeps_the_text(run, visit):
    page = visit()
    page.click("#text")
    page.type("@nobody hello")
    page.press("Enter")
    page.until(shows("#compose", "No window here is called @nobody."))
    assert value(page) == "@nobody hello"
    page.type("!")
    assert "No window" not in page.text("#compose")  # it was about what stood there before
    page.js("document.querySelector('#text').select()")
    page.type("x" * 501)
    assert "501 of 500" in page.text("#compose")
    page.press("Enter")
    page.until(shows("#compose", "That is 501 characters."))
    page.js("document.querySelector('#text').select()")
    page.type("short")
    page.press("Enter")
    page.until(shows("#posts > *", "short"))
    assert "characters" not in page.text("#compose")
    assert len(run.store.posts()) == 8
    page.refusals = True


def test_a_huge_paste_is_refused_in_words(run, visit):
    page = visit()
    page.click("#text")
    page.type("x" * 200_000)
    page.press("Enter")
    page.until(shows("#compose", "That is too much at once."))
    assert len(value(page)) == 200_000
    assert not page.js("document.querySelector('#notice').innerText")
    page.refusals = True


def test_a_post_without_an_answer_can_be_sent_again(run, visit, monkeypatch):
    post, fields = server.PAGE["post"]
    slow = []

    def answers_late(feed, **given):
        got = post(feed, **given)
        if not slow:
            slow.append(True)
            time.sleep(1)
        return got

    monkeypatch.setitem(server.PAGE, "post", (answers_late, fields))
    page = visit(before=FASTER)
    page.click("#text")
    page.type("only once")
    page.press("Enter")
    page.until(shows("#compose", "No answer from Perch. You can send it again."))
    assert value(page) == "only once"
    page.press("Enter")
    page.until("!document.querySelector('#text').value")
    assert "No answer" not in page.text("#compose")
    assert [p["text"] for p in run.store.posts()].count("only once") == 1
    page.type("only once")  # meant this time
    page.press("Enter")
    page.until("!document.querySelector('#text').value")
    assert [p["text"] for p in run.store.posts()].count("only once") == 2
    page.refusals = True


def test_two_quick_enters_post_once(run, visit):
    page = visit()
    page.click("#text")
    page.type("only once")
    page.js("""{ const enter = () => document.querySelector('#text').dispatchEvent(
      new KeyboardEvent('keydown', { key: 'Enter', bubbles: true, cancelable: true }));
      enter(); enter(); }""")
    page.until(shows("#posts > *", "only once"))
    time.sleep(0.3)
    assert [p["text"] for p in run.store.posts()].count("only once") == 1


def test_typing_on_while_a_post_is_sent_loses_nothing(run, visit):
    page = visit()
    page.click("#text")
    page.type("first")
    page.js("""document.querySelector('#compose').requestSubmit();
      document.querySelector('#text').value += ' and more'""")
    page.until(shows("#posts > *", "first"))
    time.sleep(0.2)
    assert value(page) == "first and more"


def test_enter_that_only_ends_a_word_does_not_post(run, visit):
    """Japanese, Chinese and Korean are typed in steps, and Enter ends a step."""
    page = visit()
    page.click("#text")
    page.type("こんにちは")
    page.js("""document.querySelector('#text').dispatchEvent(new KeyboardEvent('keydown',
      { key: 'Enter', isComposing: true, bubbles: true, cancelable: true }))""")
    time.sleep(0.3)
    assert value(page) == "こんにちは" and len(run.store.posts()) == 7


def test_an_at_sign_offers_the_windows_names(run, visit):
    page = visit()
    page.click("#text")
    page.type("please, @t")
    page.until("document.querySelectorAll('#names [role=option]').length === 2")
    assert [t.split()[-1] for t in page.texts("#names [role=option]")] == ["trail", "totals"]
    page.press("ArrowDown")
    assert "totals" in page.text("#names [aria-selected=true]")
    marked = "document.querySelector('#text').getAttribute('aria-activedescendant')"
    assert "totals" in page.js(f"document.getElementById({marked}).innerText")
    page.press("Enter")
    assert value(page) == "please, @totals "
    page.type("and @tr")
    page.press("Escape")
    assert page.js("document.querySelector('#names').hidden")
    page.press("Enter")  # the list is closed, so this posts, and the server knows no @tr
    page.until(shows("#compose", "called @tr."))
    page.type("a")
    page.click("#names [role=option]", "trail")
    assert value(page) == "please, @totals and @trail "
    assert page.js("document.activeElement.id") == "text"
    page.type("look here")
    page.press("Enter")
    page.until(shows("#posts > *", "look here"))
    assert run.store.posts(limit=1)[0]["to"] == ["trail", "totals"]
    page.refusals = True


def test_the_chosen_name_can_be_seen_in_a_long_list(run, visit):
    for n in range(8):
        run.store.start(900_010 + n, f"tern-{n}", "/work/x", f"tern-{n}")
    page = visit()
    page.click("#text")
    page.type("@")
    page.until("document.querySelectorAll('#names [role=option]').length === 12")
    look = "getComputedStyle(document.querySelector('#names [aria-selected=%s]')).backgroundColor"
    chosen, others = page.js(look % "true"), page.js(look % "false")
    assert chosen != others
    seen = """(() => {
      const [name, list] = ['#names [aria-selected=true]', '#names'].map((s) =>
        document.querySelector(s).getBoundingClientRect());
      return name.top >= list.top && name.bottom <= list.bottom;
    })()"""
    for _ in range(12):
        page.press("ArrowDown")
        assert page.js(seen), page.text("#names [aria-selected=true]")
    middle = page.js("""(() => {
      const box = document.querySelector('#names [aria-selected=true]').getBoundingClientRect();
      return [box.x + box.width / 2, box.y + box.height / 2];
    })()""")
    page.tell("Input.dispatchMouseEvent", type="mouseMoved", x=middle[0], y=middle[1])
    assert page.js(look % "true") == chosen


def test_a_long_paste_leaves_the_rest_of_the_page_in_sight(run, visit):
    page = visit()
    page.click("#text")
    page.type("Traceback: something went wrong here\n" * 48)
    page.press("Enter")
    page.until(shows("#compose", "A post can have 500."))
    for part in ("#compose .problem", "#query"):
        assert page.js(f"document.querySelector('{part}').getBoundingClientRect().bottom") < 900
    page.refusals = True


def test_a_long_post_grows_the_box(run, visit):
    page = visit()
    height = "document.querySelector('#text').offsetHeight"
    small = page.js(height)
    page.click("#text")
    page.type("word " * 60)
    assert page.js(height) > small * 2
    page.press("Enter")
    page.until("!document.querySelector('#text').value")
    assert page.js(height) == small


# reactions, cards and switches


def test_a_reaction_goes_on_and_off(run, visit):
    page = visit()
    page.click("#posts > :nth-child(2) button", "🎉 3")
    page.until(shows("#posts > :nth-child(2)", "🎉 4"))
    assert page.js("document.querySelector('#posts > :nth-child(2) [aria-pressed=true]') !== null")
    page.click("#posts > :nth-child(2) button", "🎉 4")
    page.until(shows("#posts > :nth-child(2)", "🎉 3"))


def test_a_new_reaction_can_be_picked(run, visit):
    page = visit()
    page.click("#posts > :first-child [aria-label^='Add a reaction']")
    page.click("#posts > :first-child button", "👀")
    page.until(shows("#posts > :first-child", "👀 1"))
    assert run.store.posts(limit=1)[0]["reactions"][-1] == {"emoji": "👀", "count": 1, "mine": True}


def test_a_reaction_from_the_keyboard_keeps_the_place(run, visit):
    page = visit()
    page.js("document.querySelector('#posts > :nth-child(2) .pick summary').focus()")
    for key in ("Enter", "Tab", "Enter"):
        page.press(key)
    page.until(shows("#posts > :nth-child(2)", "👍 1"))
    spot = "document.querySelector('#posts > :nth-child(2) [aria-label^=\"Add a reaction\"]')"
    assert page.js(f"document.activeElement === {spot}")


def test_when_a_card_goes_the_cursor_is_on_the_next_one_and_can_be_seen(run, visit):
    page = visit()
    page.js("document.querySelector('#windows > :nth-child(2) summary').focus()")
    page.press("Tab")
    page.press("Tab", shift=True)
    run.feed.end(TRAIL)
    page.until("document.querySelectorAll('#windows > *').length === 3")
    assert page.js("document.activeElement.matches('#windows > :nth-child(2)')")
    assert page.js("getComputedStyle(document.activeElement).outlineStyle") == "solid"


def test_only_one_picker_is_open_and_escape_closes_it(run, visit):
    page = visit()
    for n in (1, 2):
        page.click(f"#posts > :nth-child({n}) [aria-label^='Add a reaction']")
    is_open = "document.querySelectorAll('.pick[open]').length"
    assert page.js(is_open) == 1
    page.press("Escape")
    assert page.js(is_open) == 0
    assert page.js("document.activeElement.matches('#posts > :nth-child(2) .pick summary')")


def test_a_reaction_on_an_old_post_shows_too(run, visit):
    for n in range(130):
        run.store.post(SCOUT, f"number {n}.")
    page = visit()
    page.click("#older")
    page.until("document.querySelectorAll('#posts > *').length > 130")
    old = "document.querySelector('#posts > :last-child')"
    page.js(f"{old}.scrollIntoView({{ behavior: 'instant' }})")
    page.click("#posts > :last-child [aria-label^='Add a reaction']")
    page.click("#posts > :last-child .pick button", "🔥")
    page.until(shows("#posts > :last-child", "🔥 1"))


def test_every_offered_reaction_is_one_perch_accepts(run, visit):
    page = visit()
    page.click("#posts > :first-child [aria-label^='Add a reaction']")
    offered = page.texts("#posts > :first-child .pick button")
    assert len(offered) >= 6
    for emoji in offered:
        run.feed.react(BAKERY, 7, emoji)


def test_a_question_can_be_cleared(run, visit):
    page = visit()
    page.click("#asks > :first-child button", "Clear")
    page.until("document.querySelectorAll('#asks > *').length === 1")
    assert "totals" in page.text("#asks") and page.js("document.title") == "(1) Perch"
    page.until(shows("#windows > :nth-child(2)", "Waiting on you"))  # it does, until it goes on
    run.feed.moved(TRAIL)
    page.until(shows("#windows > :nth-child(2)", "Working"))


def test_a_click_that_fails_says_so_where_it_can_be_seen(run, visit, monkeypatch):
    def refuse(feed, **given):
        raise Refused("Not now.")

    _, fields = server.PAGE["clear"]
    with monkeypatch.context() as patch:
        patch.setitem(server.PAGE, "clear", (refuse, fields))
        page = visit(width=420)
        page.click("#asks button", "Clear")
        page.until(shows("#notice", "Not now."))
    page.click("#asks button", "Clear")
    page.until("!document.querySelector('#notice').innerText")
    page.refusals = True


def test_a_paused_chat_can_go_on(run, visit):
    for n in range(4):
        run.feed.post(BAKERY if n % 2 else TRAIL, f"@{'trail' if n % 2 else 'bakery'} ping {n}")
    page = visit()
    run.feed.post(TRAIL, "@bakery one too many")
    page.until("document.querySelectorAll('#asks > *').length === 3")
    card = page.texts("#asks > *")[2]
    assert "bakery" in card and "trail" in card and "Answer in its window" not in card
    assert "On hold for bakery" in page.texts("#posts > *")[0]
    page.click("#asks button", "Let them continue")
    page.until("document.querySelectorAll('#asks > *').length === 2")
    assert not run.store.posts(limit=1)[0]["held"]


def test_a_window_can_be_made_private_and_back(run, visit):
    page = visit()
    page.click("#windows summary", "scout")
    page.click("#windows > :nth-child(4) [data-does=private]")
    page.until("!" + shows("#windows > :nth-child(4)", "Compare three map services"))
    card = page.texts("#windows > *")[3]
    assert "scout" in card and "Private" in card and "map-research" not in card
    assert run.store.window(SCOUT)["private"]
    assert "PER TILE" not in page.text("#posts")
    page.click("#windows > :nth-child(4) [data-does=private]")
    page.until(shows("#windows > :nth-child(4)", "Compare three map services"))
    assert "PER TILE" in page.text("#posts")


def test_a_window_can_work_alone_and_stop_that_again(run, visit):
    page, scout = visit(), "#windows > :nth-child(4)"
    switch = f"document.querySelector('{scout} [data-does=alone]')"
    assert "Works alone" not in page.text(f"{scout} summary")
    page.click("#windows summary", "scout")
    said = page.text(f"{scout} .more")
    assert "push, merge and delete" in said and "home folder" in said and "goes live" in said
    assert page.js(f"{switch}.getAttribute('aria-checked')") == "false"
    page.click(f"{scout} [data-does=alone]")
    page.until(shows(f"{scout} summary", "Works alone · Working"))
    assert page.js(f"{switch}.getAttribute('aria-checked')") == "true"
    assert page.js(f"{switch}.getAttribute('aria-label')") == "Works alone, scout"
    assert catch.works_alone(SCOUT) and not catch.works_alone(TRAIL)
    page.click(f"{scout} [data-does=alone]")
    page.until("!" + shows(f"{scout} summary", "Works alone"))
    assert not catch.works_alone(SCOUT)


def test_a_card_says_that_its_window_works_alone_whatever_else_it_says(run, visit):
    run.feed.page_alone(run.store.window(BAKERY)["id"], True)
    run.feed.page_alone(run.store.window(TRAIL)["id"], True)
    run.feed.private(TRAIL, True)
    with run.minutes_ago(-20):  # nothing was heard for that long
        page = visit()
        bakery, trail, *others = page.texts("#windows summary")
        assert "Works alone · No update for" in bakery
        assert "Private · Works alone · Waiting on you" in trail
        assert not any("Works alone" in other for other in others)


def test_older_posts_of_a_window_go_too_when_it_becomes_private(run, visit):
    for n in range(130):
        run.store.post(BAKERY, f"number {n}.")
    page = visit()
    page.click("#older")
    page.until(shows("#posts > :last-child", "three websites and a dream"))
    run.feed.private(SCOUT, True)
    page.until("!" + shows("#posts", "three websites and a dream"))
    page.click("#older")
    page.until("document.querySelector('#older').hidden")
    assert "Hit a snag" in page.texts("#posts > *")[-1]


def test_a_private_windows_question_shows_only_that_it_waits(run, visit):
    run.feed.private(TRAIL, True)
    page = visit()
    card = page.texts("#asks > *")[0]
    assert "trail" in card and "logos" not in card and "Answer in its window" in card


# old posts


def test_search_finds_old_posts(run, visit):
    with run.minutes_ago(3000):
        run.store.post(SCOUT, "the needle is here")
        for n in range(120):
            run.store.post(SCOUT, f"hay {n}")
    page = visit()
    assert "needle" not in page.text("#posts")
    page.click("#query")
    page.type("needle")
    page.until("document.querySelectorAll('#posts > *').length === 1")
    assert "the needle is here" in page.text("#posts")
    run.feed.post(BAKERY, "nothing to do with it")
    run.feed.post(BAKERY, "another needle")
    page.until("document.querySelectorAll('#posts > *').length === 2")
    assert "another needle" in page.texts("#posts > *")[0]
    run.feed.post(BAKERY, "don't lose it: 50% & more?")
    page.js("document.querySelector('#query').select()")
    page.type("don't lose it: 50% & m")
    page.until(shows("#posts > :only-child", "don't lose it"))
    page.js("document.querySelector('#query').select()")
    page.type("no such words")
    page.until(shows("#posts", "No post has “no such words”"))
    page.js("document.querySelector('#query').select()")
    page.type(" ")
    page.until("document.querySelectorAll('#posts > *').length === 100")


def test_older_posts_come_on_request_until_there_are_none(run, visit):
    run.store._db.execute("DELETE FROM posts")
    for n in range(170):
        run.store.post(SCOUT, f"number {n}.")
    page = visit()
    count = "document.querySelectorAll('#posts > *').length"
    assert page.js(count) == 100
    page.click("#older")
    page.until(f"{count} === 150")
    run.feed.post(BAKERY, "a new one meanwhile")
    page.until(f"{count} === 151")
    page.js("document.querySelector('#older').focus()")
    page.press("Enter")
    page.until(f"{count} === 171")
    page.until("document.querySelector('#older').hidden")
    first = "document.activeElement.matches('.post') && document.activeElement.innerText"
    assert "number 19." in page.js(first)  # of those that came now
    posts = page.texts("#posts > *")
    numbers = [int(p.split("number ")[1].split(".")[0]) for p in posts[1:]]
    assert numbers == list(range(169, -1, -1))


@pytest.mark.parametrize("browser_does", ["", LIKE_SAFARI], ids=["it", "nothing"])
def test_reading_old_posts_is_not_interrupted_by_new_ones(run, visit, browser_does):
    for n in range(30):
        run.store.post(SCOUT, f"number {n}.")
    page = visit(before=browser_does)
    page.js(
        "[...document.querySelectorAll('#posts > *')].find((n) => "
        "n.innerText.includes('number 5.')).scrollIntoView({ behavior: 'instant' })"
    )
    where = (
        "0 + Math.round([...document.querySelectorAll('#posts > *')].find((n) => "
        "n.innerText.includes('number 5.')).getBoundingClientRect().top)"
    )
    before = page.js(where)
    run.feed.post(BAKERY, "news " * 40)
    page.until(shows("#posts > *", "news news"))
    time.sleep(0.2)
    assert abs(page.js(where) - before) <= 1


@pytest.mark.parametrize("width", [1360, 600])
@pytest.mark.parametrize("browser_does", ["", LIKE_SAFARI], ids=["it", "nothing"])
def test_a_new_card_does_not_push_away_the_window_you_look_at(run, visit, width, browser_does):
    page = visit(width=width, height=420, before=browser_does)
    page.js(f"document.querySelector('#windows > :nth-child({LAST})').scrollIntoView()")
    top = f"document.querySelector('#windows > :nth-child({LAST})').getBoundingClientRect().top"
    before = page.js(top)
    run.feed.asks(BAKERY, "box", "Round or square?")
    page.until(shows("#asks", "Round or square?"))
    time.sleep(0.2)
    assert abs(page.js(top) - before) <= 1
    page.click("#asks > :last-child button")
    page.until("!document.querySelector('#asks').innerText.includes('Round')")


def test_at_the_top_new_posts_come_into_sight(run, visit):
    page = visit()
    run.feed.post(BAKERY, "fresh bread")
    page.until(shows("#posts > *", "fresh bread"))
    assert page.js("document.querySelector('.feed').scrollTop") == 0


# the owner's name, and alerts


def test_the_first_visit_asks_for_a_name(run, visit):
    run.store._db.execute("DELETE FROM meta WHERE key = 'owner'")
    page = visit()
    assert "What should your windows call you?" in page.text()
    page.click("#owner")
    page.type("Al")
    run.feed.post(BAKERY, "meanwhile")
    page.until(shows("#posts > *", "meanwhile"))
    assert value(page, "#owner") == "Al"
    page.type("ex")
    page.press("Enter")
    page.until("!" + shows("body", "What should your windows call you?"))
    assert run.store.owner == "Alex" and "Alex" in run.feed._rules(run.store.window(SCOUT))
    page.js("location.reload()")
    page.until("document.querySelector('#windows > *') !== null")
    assert "What should your windows call you?" not in page.text()


def test_the_name_can_be_changed(run, visit):
    page = visit()
    assert "Sam" in page.text("#settings")
    page.click("#settings button", "Change")
    page.js("document.querySelector('#owner').select()")
    page.type("password=hunter2abc")
    page.press("Enter")
    page.until(shows("#hello", "looks like it contains"))
    page.js("document.querySelector('#owner').select()")
    page.type("Captain")
    page.press("Enter")
    page.until(shows("#settings", "Captain"))
    assert run.store.owner == "Captain"
    page.refusals = True


# Stands in for the system's alerts, which a headless browser can't show. Like a browser it keeps
# the permission for each address.
ALERTS = """window.shown = []; window.closed_ = 0; window.asked = 0; window.answer = 'granted';
window.alerts = []; window.looking = false; document.hasFocus = () => looking;
window.came = 0; window.focus = () => { came++; };
window.patience = 100; // instead of ten seconds
{ const wait = setTimeout;
  window.setTimeout = (run, ms) => wait(run, ms === 10_000 ? patience : ms); }
window.Notification = class { static permission = localStorage.allowed ?? 'default';
  static async requestPermission() { asked++;
    return Notification.permission = localStorage.allowed = answer; }
  constructor(title, more = {}) { shown.push([title, more]); alerts.push(this); }
  close() { closed_++; } };"""


def test_alerts_name_the_window_and_never_the_question(run, visit):
    page = visit(before=ALERTS)
    run.feed.asks(SCOUT, "box", "Is the secret plan ready?")
    page.until("document.querySelectorAll('#asks > *').length === 3")
    time.sleep(0.2)
    assert page.js("shown.length + asked") == 0  # nobody asked for alerts
    page.click("#alerts")
    page.until("shown.length === 1")  # it says that they are on
    run.feed.moved(SCOUT)
    page.until("document.querySelectorAll('#asks > *').length === 2")
    run.feed.asks(SCOUT, "box", "Is the secret plan ready?")
    page.until("shown.length === 2")
    alert = page.js("JSON.stringify(shown[1])")
    assert "scout" in alert and "secret" not in alert and "ready" not in alert
    page.js("alerts[1].onclick()")
    assert page.js("came") == 1
    run.feed.post(SCOUT, "unrelated")
    page.until(shows("#posts > *", "unrelated"))
    assert page.js("shown.length") == 2 and page.js("closed_") == 0  # once for each question
    run.feed.moved(SCOUT)
    page.until("closed_ === 1")  # an answered question leaves no alert behind
    page.js("location.reload()")
    page.until("document.querySelector('#asks > *') !== null")
    time.sleep(0.2)
    assert page.js("shown.length") == 0  # the two that were there before are not new
    page.click("#alerts")
    run.feed.asks(BAKERY, "plan", "Another one")
    page.until(shows("#asks", "Another one"))
    assert page.js("shown.length") == 0


def test_no_alert_for_what_the_person_sees_anyway(run, visit):
    """Most prompts are answered at once, by someone who sits in front of that window."""
    page, count = visit(before=ALERTS), "document.querySelectorAll('#asks > *').length"
    off = "getComputedStyle(document.querySelector('#alerts'), '::before').backgroundImage"
    before = page.js(off)
    page.click("#alerts")
    page.until("shown.length === 1")
    page.until(f"{off} !== {json.dumps(before)}")  # the switch looks different now
    page.js("window.patience = 700")
    run.feed.asks(SCOUT, "permission", "Wants to run: ls")
    page.until(f"{count} === 3")
    run.feed.moved(SCOUT)
    page.until(f"{count} === 2")
    time.sleep(0.9)
    assert page.js("shown.length") == 1  # answered before anyone had to be called
    page.js("window.looking = true")
    run.feed.asks(BAKERY, "box", "Rye or wheat?")
    page.until(f"{count} === 3")
    time.sleep(0.9)
    assert page.js("shown.length") == 1


def test_two_open_pages_give_one_alert(run, visit):
    """The browser shows one for each mark."""
    pages = [visit(before=ALERTS) for _ in range(2)]
    pages[0].click("#alerts")
    pages[0].until("shown.length === 1")
    pages[1].js("window.before = true, location.reload()")
    pages[1].until("!window.before && document.querySelector('#asks > *') !== null")
    run.feed.asks(SCOUT, "box", "Which one?")
    pages[0].until("shown.length === 2")
    pages[1].until("shown.length === 1")
    tags = [page.js("shown.at(-1)[1].tag") for page in pages]
    assert tags[0] and tags[0] == tags[1]


def test_a_window_that_stopped_raises_an_alert_too(run, visit):
    page = visit(before=ALERTS)
    page.click("#alerts")
    page.until("shown.length === 1")
    run.feed.rest(SCOUT, error="the secret plan is too long")
    page.until("shown.length === 2")
    assert page.js("shown[1][0]") == "scout stopped"
    assert "secret" not in page.js("JSON.stringify(shown)")


@pytest.mark.parametrize("answer", ["granted", "denied"])
def test_alerts_come_back_with_one_click_after_a_restart(run, visit, answer):
    page = visit(before=ALERTS)
    assert page.js("document.querySelector('#again').hidden")
    page.click("#alerts")
    page.until("shown.length === 1")
    run.stop()
    run.start()
    page.refusals = True
    new = visit(before=ALERTS + f"window.answer = '{answer}';")
    assert "Allow alerts again" in new.text("#again") and new.js("asked") == 0
    new.click("#again button")
    new.until("document.querySelector('#again').hidden")
    on = new.js("document.querySelector('#alerts').getAttribute('aria-checked')")
    assert (on, new.js("shown.length")) == (("true", 1) if answer == "granted" else ("false", 0))


def test_alerts_that_the_browser_blocks_are_not_shown_as_on(run, visit):
    page = visit(before=ALERTS + "window.answer = 'denied';")
    page.click("#alerts")
    page.until(shows("#alerts", "blocked"))
    assert page.js("document.querySelector('#alerts').getAttribute('aria-checked')") == "false"


# for everyone


def test_it_works_with_the_keyboard_alone(run, visit):
    page = visit()
    seen = []
    for _ in range(60):
        page.press("Tab")
        spot = page.js("""(() => {
          const n = document.activeElement, look = getComputedStyle(n);
          const box = n.getBoundingClientRect();
          if (n === document.body) return null;
          return { what: n.id || n.innerText || n.getAttribute('aria-label') || n.outerHTML,
            ring: look.outlineStyle !== 'none' && parseFloat(look.outlineWidth) >= 2,
            seen: box.width > 0 && parseFloat(look.opacity) > 0.9 };
        })()""")
        if spot is None:
            break
        seen.append(spot)
    names = " | ".join(s["what"] for s in seen)
    for wanted in ("Clear", "bakery", "alerts", "text", "Post", "query", "😂 2"):
        assert wanted in names, names
    assert [s for s in seen if not (s["ring"] and s["seen"])] == []
    page.js("document.querySelector('#asks button').focus()")
    page.press("Enter")
    page.until("document.querySelectorAll('#asks > *').length === 1")
    page.js("document.querySelector('#windows summary').focus()")
    page.press(" ")
    page.until(shows("#windows > *", "Menu, cart, tests"))


def test_every_control_has_a_name(run, visit):
    page = visit()
    page.click("#windows summary", "bakery")
    page.click("#posts [aria-label^='Add a reaction']")
    tree = page.tell("Accessibility.getFullAXTree")["nodes"]
    controls = {"button", "textbox", "searchbox", "switch", "option"}
    controls |= {"DisclosureTriangle", "DisclosureTriangleGrouped"}
    named = [
        (node["role"]["value"], node.get("name", {}).get("value", ""))
        for node in tree
        if not node.get("ignored") and node.get("role", {}).get("value") in controls
    ]
    assert len(named) > 15 and not [n for n in named if not n[1].strip()]
    same = [name for kind, name in named if name.startswith(("Private", "Add a", "Clear"))]
    assert len(same) == len(set(same)) == 1 + 7 + 2  # each says what it is for
    read_aloud = [
        spoken["value"]["value"]
        for node in tree
        for spoken in node.get("properties", [])
        if spoken["name"] == "live"
    ]
    assert "polite" in read_aloud and "assertive" in read_aloud


def test_switches_and_steps_can_be_seen_with_the_systems_own_colors(run, visit):
    page = visit()
    if not page.js("CSS.supports('forced-color-adjust', 'none')"):
        pytest.skip("this browser has no such colors")
    page.click("#windows summary", "bakery")
    for thing, part in (("#alerts", "::before"), (".bar .past", None)):
        look = f"getComputedStyle(document.querySelector('{thing}'), {json.dumps(part)})"
        assert page.js(f"{look}.forcedColorAdjust") == "none", thing


def test_nothing_moves_for_people_who_asked_for_that(run, visit):
    moving = "document.getAnimations().length"
    page = visit()
    run.feed.post(BAKERY, "hop")
    page.until(f"{shows('#posts > *', 'hop')} && {moving}", 2)
    page.tell(
        "Emulation.setEmulatedMedia",
        features=[
            {"name": "prefers-reduced-motion", "value": "reduce"},
            {"name": "prefers-color-scheme", "value": "light"},
        ],
    )
    page.until(f"!{moving}")
    page.js("window.moved = 0; setInterval(() => { moved += document.getAnimations().length }, 5)")
    run.feed.post(BAKERY, "no hop please")
    page.until(shows("#posts > *", "no hop please"))
    time.sleep(0.3)
    assert page.js("moved") == 0


@pytest.mark.skipif("PERCH_SHOTS" not in os.environ, reason="set PERCH_SHOTS to a folder")
@pytest.mark.parametrize(("width", "height"), [(1360, 900), (420, 900)])
@BOTH
def test_take_pictures(run, visit, width, height, dark):
    page = visit(width=width, height=height, dark=dark)
    page.shot(f"{os.environ['PERCH_SHOTS']}/page-{width}{'-dark' if dark else ''}.png")
