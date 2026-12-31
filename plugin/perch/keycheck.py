"""Spot text that looks like a key or password, so it never reaches the feed.

This misses some things. Windows are also told not to post secrets.
"""

from __future__ import annotations

import re

from .words import clean

_START = r"(?<![A-Za-z0-9])"
_WORD = (
    r"(?:pass(?:word|wd|phrase|code)?|secret|token"
    r"|(?:api|access|secret|account|private|auth|service|signing)[ _-]?key)"
)
_VALUE = r"(?=\S*\d)(?=\S*[A-Za-z])\S{8,}"  # long, with letters and digits
_PATTERNS = [
    ("a private key", r"-----BEGIN (?:[A-Z]+ )*PRIVATE KEY-----"),
    ("an API key", _START + r"sk-(?=[A-Za-z_-]*\d)[A-Za-z0-9_-]{20,}"),
    ("an API key", _START + r"(?:[rs]k_live|sk_test|whsec|sb_secret|sbp|re|npm)_[A-Za-z0-9_]{20,}"),
    ("an API key", _START + r"AIza[A-Za-z0-9_-]{35}"),
    ("an API key", _START + r"(?:hf_|GOCSPX-|SG\.)[A-Za-z0-9._-]{20,}"),
    ("a GitLab token", _START + r"glpat-[A-Za-z0-9_-]{16,}"),
    ("an API key", _START + r"pypi-[A-Za-z0-9_-]{40,}"),
    ("a GitHub token", _START + r"(?:gh[opsur]_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{30,})"),
    ("an AWS key", _START + r"A(?:KI|SI)A[A-Z0-9]{16}"),
    ("a Slack token", _START + r"(?:xox[a-z]|xapp)-[A-Za-z0-9-]{10,}"),
    ("a sign-in token", _START + r"eyJ[\w-]{8,}\.[\w-]{8,}\.[\w-]{8,}"),
    ("a sign-in token", r"(?i:\b(?:bearer|basic)) (?=\S*\d)[A-Za-z0-9._~+/=-]{20,}"),
    ("a password in a web address", r"(?i:\b[a-z][a-z0-9+.-]*)://[^\s/:@]+:[^\s/@]+@"),
    ("a password", r"(?<!\S)-u\s+[^\s:]+:" + _VALUE),
    ("a password or key", r"(?i:--(?:[a-z]+-)*" + _WORD + r")\s+[\"']?" + _VALUE),
    (
        "a password or key",
        _START + r"(?i:(?:[a-z0-9]+[_-])*" + _WORD + r")[\"']?\s*(?:=|:|\bis\b)\s*[\"']?" + _VALUE,
    ),
]
_COMPILED = [(kind, re.compile(pattern)) for kind, pattern in _PATTERNS]


def find_secret(text: str) -> str | None:
    """The kind of secret found, never the secret itself."""
    text = clean(text)  # a hidden character inside a key must not hide it
    return next((kind for kind, pattern in _COMPILED if pattern.search(text)), None)
