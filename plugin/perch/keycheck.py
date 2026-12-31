"""Spot text that looks like a key or password, so it never reaches the feed.

This misses some things. Windows are also told not to post secrets.
"""

from __future__ import annotations

import re

_START = r"(?<![A-Za-z0-9])"
_PATTERNS = [
    ("a private key", r"-----BEGIN (?:[A-Z]+ )*PRIVATE KEY-----"),
    ("an API key", _START + r"sk-(?=[A-Za-z_-]*\d)[A-Za-z0-9_-]{20,}"),
    ("an API key", _START + r"(?:[rs]k_live|sk_test|whsec|sb_secret|sbp|re|npm)_[A-Za-z0-9_]{20,}"),
    ("an API key", _START + r"AIza[A-Za-z0-9_-]{35}"),
    ("an API key", _START + r"pypi-[A-Za-z0-9_-]{40,}"),
    ("a GitHub token", _START + r"(?:gh[opsur]_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{30,})"),
    ("an AWS key", _START + r"A(?:KI|SI)A[A-Z0-9]{16}"),
    ("a Slack token", _START + r"xox[a-z]-[A-Za-z0-9-]{10,}"),
    ("a sign-in token", _START + r"eyJ[\w-]{8,}\.[\w-]{8,}\.[\w-]{8,}"),
    ("a sign-in token", r"(?i:\bbearer) [A-Za-z0-9._~+/-]{20,}"),
    ("a password in a web address", r"(?i:\b[a-z][a-z0-9+.-]*)://[^\s/:@]+:[^\s/@]+@"),
    (
        "a password or key",
        r"(?i:\b(?:pass(?:word|wd|phrase|code)?|secret|token|(?:api|access|secret)[ _-]?key))"
        r"[\"']?\s*(?:=|:|\bis\b)\s*[\"']?(?=\S*\d)(?=\S*[A-Za-z])\S{8,}",
    ),
]
_COMPILED = [(kind, re.compile(pattern)) for kind, pattern in _PATTERNS]


def find_secret(text: str) -> str | None:
    """The kind of secret found, never the secret itself."""
    return next((kind for kind, pattern in _COMPILED if pattern.search(text)), None)
