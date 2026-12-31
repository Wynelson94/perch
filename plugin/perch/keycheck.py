"""Spot text that looks like a key or password, so it never reaches the feed.

This misses some things. Windows are also told not to post secrets.
"""

from __future__ import annotations

import re

from .words import clean

# Nothing over 500 characters is ever kept. The rest is looked at only to recognise a key that
# starts before that. Every repeat below has a limit, so that no text makes the check slow.
LOOKED_AT = 2_500

_START = r"(?<![A-Za-z0-9])"
_NAME = r"[a-z0-9_-]{0,40}"  # DB_PASSWORD, PGPASSWORD
_WORD = (
    r"(?:pass(?:word|wd|phrase|code)|secret|token|credentials?"
    r"|(?:api|access|secret|account|private|auth|service|signing)[ _-]?key)"
)
_VALUE = r"(?=\S{0,100}\d)(?=\S{0,100}[A-Za-z])\S{8,}"  # long, with letters and digits
_PATTERNS = [
    ("a private key", r"-----BEGIN (?:[A-Z]+ ){0,4}PRIVATE KEY-----"),
    ("a private key", r"AGE-SECRET-KEY-1[A-Z0-9]{20}"),
    ("an API key", _START + r"sk-(?=[A-Za-z_-]{0,40}\d)[A-Za-z0-9_-]{20}"),
    ("an API key", _START + r"(?:[rs]k_live|sk_test|whsec|sb_secret)_[A-Za-z0-9_]{20}"),
    # but re_export_all_public_symbols and npm_config_legacy_peer_deps are ordinary names
    ("an API key", _START + r"re_(?=[A-Za-z0-9_]{0,40}\d)[A-Za-z0-9_]{20}"),
    ("an API key", _START + r"(?:npm|sbp)_[A-Za-z0-9]{20}"),
    ("an API key", _START + r"AIza[A-Za-z0-9_-]{35}"),
    ("an API key", _START + r"(?:hf_|gsk_|ntn_|figd_|GOCSPX-|SG\.|hvs\.|ya29\.)[\w.-]{20}"),
    ("an API key", _START + r"(?:xai-|dop_v1_|shpat_|lin_api_|dckr_pat_)[\w-]{20}"),
    ("an API key", _START + r"pypi-[A-Za-z0-9_-]{40}"),
    ("a GitLab token", _START + r"glpat-[A-Za-z0-9_-]{16}"),
    ("a GitHub token", _START + r"(?:gh[opsur]_[A-Za-z0-9]{30}|github_pat_[A-Za-z0-9_]{30})"),
    ("an AWS key", _START + r"A(?:KI|SI)A[A-Z0-9]{16}"),
    ("a Slack token", _START + r"(?:xox[a-z]|xapp)-[A-Za-z0-9-]{10}"),
    ("a private web address", r"//hooks\.slack\.com/|//discord(?:app)?\.com/api/webhooks/"),
    ("a sign-in token", _START + r"eyJ[\w-]{8,500}\.eyJ[\w-]{8}"),
    ("a sign-in token", r"(?i:\bbearer) (?=\S{0,100}\d)[A-Za-z0-9._~+/=-]{20}"),
    ("a sign-in token", r"(?i:\bbasic) (?=\S{0,100}\d)[A-Za-z0-9+/]{20,500}={0,2}(?![\w.-])"),
    (
        "a password in a web address",
        r"(?i:\b[a-z][a-z0-9+.-]{0,20})://[^\s/:@]{1,99}:[^\s/@]{1,99}@",
    ),
    ("a password", r"(?i:\bcurl\b)[^|;&]{0,200}\s(?:-u|--user)\s+[^\s:]{1,99}:" + _VALUE),
    ("a password or key", r"(?i:--(?:[a-z]+-){0,4}(?:pass|" + _WORD + r"))\s+[\"']?" + _VALUE),
    ("a password or key", _START + r"[A-Z0-9_]{1,40}_KEY\s*=\s*[\"']?" + _VALUE),
    # "pass" alone needs "=", because "tests pass: test_1.py" is an ordinary post
    ("a password or key", _START + r"(?i:" + _NAME + r"pass)\s*=\s*[\"']?" + _VALUE),
    (
        "a password or key",
        _START + r"(?i:" + _NAME + _WORD + r")[\"']?\s*(?:=|:|\bis\b)\s*[\"']?" + _VALUE,
    ),
]
_COMPILED = [(kind, re.compile(pattern)) for kind, pattern in _PATTERNS]


def find_secret(text: str) -> str | None:
    """The kind of secret found, never the secret itself."""
    text = clean(text)[:LOOKED_AT]  # a hidden character inside a key must not hide it
    return next((kind for kind, pattern in _COMPILED if pattern.search(text)), None)
