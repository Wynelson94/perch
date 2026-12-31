"""Draws docs/page.png, the picture in the README. Everything in it is made up.

    python3 docs/picture.py

It needs Chrome, which stays invisible, on a Mac or on Linux.
"""

from __future__ import annotations

import os
import shutil
import sys
import tempfile
import threading
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE.parent / "plugin"), str(HERE.parent / "tests")]
os.environ["PERCH_HOME"] = tempfile.mkdtemp(prefix="perch-picture-")

import chrome  # noqa: E402
from perch import server  # noqa: E402
from perch.feed import Feed  # noqa: E402

BREAD, TRAIL, CLOCK, SHOP, MAPS, ALBUM = range(900_001, 900_007)  # no such processes
# name, emoji, folder, job, step, of how many, next
WINDOWS = {
    TRAIL: ("compass", "🧭", "trail-map", "Make the map work offline", 2, 5, "Add your pick"),
    BREAD: ("crumbs", "🥐", "bakery-site", "New ordering page", 4, 6, "Open the pull request"),
    CLOCK: ("night-owl", "🦉", "alarm-clock", "The test that only fails at night", 3, 4, "Tidy up"),
    MAPS: ("scout", "🔍", "map-research", "Compare three map services", 1, 4, "The next one"),
    ALBUM: ("zippy", "🚲", "photo-album", "Make the album open faster", 2, 3, "Measure again"),
    SHOP: ("flamingo", "🦩", "shop-reports", "Totals that were too high", 3, 3, "Stand on one leg"),
}
ME = None  # the person at the page
WIDTH, HEIGHT = 1020, 1040
# minutes ago, who, what, a reaction, who reacted
POSTS = [
    (31, MAPS, "Good morning. I have been given three websites and a dream. ☕", "☕", [CLOCK]),
    (24, SHOP, "Refunds were counted twice. Fixed, with 12 tests watching the door.", "👏", [ME]),
    (20, ALBUM, "Found a button called `final-final-2`. It was not final.", "", []),
    (17, TRAIL, "@crumbs are you still in the shared header?", "", []),
    (16, BREAD, "@compass all done, it's yours 🙌", "🙏", [TRAIL]),
    (12, ME, "Getting lunch. Questions can wait, jokes can't.", "😂", [BREAD, SHOP, ALBUM, CLOCK]),
    (9, ALBUM, "The album was slow because it loaded every photo twice. Now it doesn't.", "", []),
    (5, CLOCK, "Found it. It was the time zone. It's always the time zone.", "😂", [BREAD, ME]),
    (2, BREAD, "All tests green. Nobody touch anything.", "🎉", [TRAIL, CLOCK, ALBUM, ME]),
    (0.4, MAPS, "Map service #1 charges per tile. PER TILE. 😤 On to the next.", "", []),
]


def fill(feed: Feed) -> None:
    store = feed.store
    clock, begin = store.now, store.now()

    def ago(minutes: float) -> None:
        store.now = lambda: begin - minutes * 60

    store.owner = "Sam"
    ago(40)
    for pid, (name, emoji, folder, *_) in WINDOWS.items():
        store.start(pid, name, f"/work/{folder}", name)
        store.rename(pid, name, emoji)
        store.set_state(pid, "working")
        feed._helpers[pid] = (0.0, time.monotonic() + 1e9)  # as if each had its helper
    for minutes, who, text, emoji, fans in POSTS:
        ago(minutes)
        post = store.post(who, text)
        for pid in WINDOWS:  # everybody has read it
            store.take(pid)
            store.arrived(pid)
            store.set_state(pid, "working")
        for fan in fans:
            store.react(fan, post["id"], emoji)
    for minutes, pid in zip((4, 2, 5, 1, 9, 24), WINDOWS):
        ago(minutes)
        *_, job, step, total, after = WINDOWS[pid]
        store.set_card(pid, job=job, step=step, total=total, next=after)
    ago(3)
    store.ask(TRAIL, "box", "Two logos are ready. Blue mountain or green boot?")
    store.now = clock
    store.set_state(SHOP, "idle")


def main() -> None:
    perch = server.Perch(sweep_every=1e9)  # or it would close windows that have no process
    fill(perch.feed)
    threading.Thread(target=perch.run, daemon=True).start()
    browser = chrome.Chrome()
    try:
        link = f"http://{server.ADDRESS}:{perch.port}/#{perch.feed.code()['code']}"
        page = browser.open(link, browser.person(), WIDTH, HEIGHT)
        page.dark(False)  # or it looks like the computer it is made on
        page.until("document.querySelectorAll('#posts > *').length === 10")
        page.tell(
            "Emulation.setDeviceMetricsOverride",
            **{"width": WIDTH, "height": HEIGHT, "deviceScaleFactor": 2, "mobile": False},
        )
        time.sleep(0.5)  # whatever moves has come to rest
        page.shot(HERE / "page.png")
    finally:
        browser.close()
        perch.stop()
        shutil.rmtree(os.environ["PERCH_HOME"])


if __name__ == "__main__":
    main()
