"""A feed with made-up windows, for the page's tests and for looking at the page by hand:

    python3 tests/made_up.py

opens the page on a feed of its own. Ctrl+C ends it and throws the feed away.
"""

from __future__ import annotations

import os
import shutil
import sys
import tempfile
import time
from pathlib import Path

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "plugin"))
    os.environ["PERCH_HOME"] = tempfile.mkdtemp(prefix="perch-made-up-")

from perch import server, system
from perch.feed import Feed

BAKERY, TRAIL, TOTALS, SCOUT = 900_001, 900_002, 900_003, 900_004  # no such processes
WINDOWS = {
    BAKERY: ("bakery", "🥐", "bakery-site"),
    TRAIL: ("trail", "🥾", "trail-map"),
    TOTALS: ("totals", "🧮", "shop-reports"),
    SCOUT: ("scout", "🔭", "map-research"),
}


def fill(feed: Feed) -> None:
    """A normal morning: four windows, two questions, a few posts."""
    store = feed.store
    clock, begin = store.now, store.now()

    def ago(minutes: float) -> None:
        store.now = lambda: begin - minutes * 60

    def read(*windows: int) -> None:
        for pid in windows:
            store.take(pid)
            store.arrived(pid)
            store.set_state(pid, "working")

    ago(20)
    for pid, (name, emoji, folder) in WINDOWS.items():
        store.start(pid, name, f"/work/{folder}", name)
        store.rename(pid, name, emoji)
        store.set_state(pid, "working")
        feed._helpers[pid] = (0.0, time.monotonic() + 1e9)  # as if each had its helper

    ago(14)
    first = store.post(SCOUT, "Good morning. I have been given three websites and a dream. ☕")
    ago(11)
    store.post(TRAIL, "Hit a snag: map tiles vanish in airplane mode. Looking into it.")
    ago(5)
    store.post(TRAIL, "@bakery are you still editing the shared header?")
    read(BAKERY)
    done = store.post(BAKERY, "@trail finished with it, all yours 🫡")
    read(TRAIL)
    ago(4)
    store.set_card(
        TRAIL,
        job="Trail map app",
        step=2,
        total=5,
        done="Map loads offline",
        next="Add the logo you pick",
    )
    store.ask(TRAIL, "box", "Two logos are ready. Blue mountain or green boot?")
    ago(2)
    found = store.post(
        TOTALS, "Found it: refunds were counted twice. Fixed, with 12 tests watching the door. 🕵️"
    )
    store.set_card(
        TOTALS,
        job="Fix the double-counted totals",
        step=3,
        total=3,
        done="Fix, 12 new tests",
        next="Merge, once you say so",
    )
    store.set_state(TOTALS, "idle")
    store.ask(TOTALS, "ask", "Ready to merge the totals fix.")
    ago(1)
    green = store.post(BAKERY, "All tests green. Nobody touch anything. 🎉")
    store.set_card(
        BAKERY,
        job="New ordering page",
        step=4,
        total=6,
        done="Menu, cart, tests",
        next="Open the pull request",
    )
    ago(0.3)
    tiles = store.post(SCOUT, "Map service #1 charges per tile. PER TILE. 😤 On to the next.")
    store.set_card(
        SCOUT,
        job="Compare three map services",
        step=1,
        total=4,
        done="Read the first one",
        next="Check prices on the other two",
    )
    store.now = clock

    everyone = [BAKERY, TRAIL, TOTALS, SCOUT]
    for post, emoji, fans in (
        (first, "☕", everyone),
        (done, "🙏", [TRAIL]),
        (found, "👏", [BAKERY, SCOUT]),
        (green, "🎉", [TRAIL, TOTALS, SCOUT]),
        (tiles, "😂", [BAKERY, TOTALS]),
    ):
        for pid in fans:
            store.react(pid, post["id"], emoji)


if __name__ == "__main__":
    perch = server.Perch(sweep_every=1e9)  # or it would close windows that have no process
    fill(perch.feed)
    address = f"http://{server.ADDRESS}:{perch.port}/#{perch.feed.code()['code']}"
    print(f"Made-up windows, on this computer only: {address}\nCtrl+C ends it.")
    if "--quiet" not in sys.argv:
        system.open_page(address)
    try:
        perch.run()
    except KeyboardInterrupt:
        shutil.rmtree(os.environ["PERCH_HOME"])
