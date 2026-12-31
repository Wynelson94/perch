"""Small rules for text: cleaning, names, mentions, and lines a window can receive."""

from __future__ import annotations

import re
import unicodedata

POST_MAX = 500
NAME_MAX = 24
LINE_MAX = 480  # Claude Code cuts a delivered line at 500, counting an emoji as two
JOINERS = "\u200c\u200d"  # needed inside emoji and some scripts
_BLANKS = "\u034f\u115f\u1160\u17b4\u17b5\u2800\u3164\uffa0"  # look like nothing, count as letters

_CODE = re.compile(r"`[^`]+`")  # `@media` is nobody's name
_MENTION = re.compile(r"(?<![\w@./+-])@([A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?)(?![\w/])")


def clean(text: str) -> str:
    """One line of visible text. Hidden characters could carry words a person can't see."""
    kept: list[str] = []
    for i, ch in enumerate(text):
        kind = unicodedata.category(ch)
        last, after = kept[-1] if kept else " ", text[i + 1 : i + 2]
        if ch.isspace() or kind in ("Zl", "Zp", "Zs"):
            kept.append(" ")
        elif ch in JOINERS:  # one at a time, and only where a script or an emoji uses it
            if last > "\x7f" and last not in JOINERS and after > "\x7f" and after not in JOINERS:
                kept.append(ch)
        elif ch in "\ufe0e\ufe0f":  # picks the look of the symbol before it
            if unicodedata.category(last)[0] == "S" or last in "‼⁉" or after == "\u20e3":
                kept.append(ch)
        elif kind not in ("Cc", "Cf", "Cs") and not _unseen(ch):
            kept.append(ch)
    return " ".join("".join(kept).split())


def _unseen(ch: str) -> bool:
    """Characters that show nothing although their category doesn't say so."""
    return (
        "\ufe00" <= ch <= "\ufe0f"
        or "\U000e0000" <= ch <= "\U000e0fff"
        or "\u180b" <= ch <= "\u180f"
        or "\ufff0" <= ch <= "\ufff8"
        or ch == "\u2065"
        or ch in _BLANKS
    )


def slug(title: str) -> str:
    plain = unicodedata.normalize("NFKD", title).encode("ascii", "ignore").decode().lower()
    name = re.sub(r"[^a-z0-9]+", "-", plain).strip("-")
    if len(name) <= NAME_MAX:
        return name
    cut = name[:NAME_MAX]
    if name[NAME_MAX] != "-" and "-" in cut:
        cut = cut.rsplit("-", 1)[0]
    return cut.strip("-")


def mentions(text: str) -> list[str]:
    return list(dict.fromkeys(m.lower() for m in _MENTION.findall(_CODE.sub(" ", text))))


def units(text: str) -> int:
    """The length as Claude Code counts it: most emoji are two."""
    return len(text.encode("utf-16-le")) // 2


def _fit(word: str, room: int) -> int:
    """How many characters of `word` fit in `room`."""
    used = 0
    for i, ch in enumerate(word):
        used += units(ch)
        if used > room:
            return i
    return len(word)


def ago(seconds: float) -> str:
    minutes = max(0, int(seconds // 60))
    if minutes < 60:
        return f"{minutes} min ago" if minutes else "just now"
    hours, days = minutes // 60, minutes // 1440
    return f"{days} day{'s' if days > 1 else ''} ago" if days else f"{hours} h ago"


def lines(label: str, text: str) -> list[str]:
    """Split a post so nothing is cut off. Later lines start with a mark, so text inside a post
    can never look like a new label."""
    out, line = [], label
    for word in text.split(" "):
        while units(line) + 1 + units(word) > LINE_MAX:
            if units(word) > LINE_MAX - 2:  # too long for any line: fill this one
                n = _fit(word, LINE_MAX - units(line) - 1)
                if n:
                    line, word = f"{line} {word[:n]}", word[n:]
            out.append(line)
            line = "…"
        line = f"{line} {word}"
    return [*out, line]
