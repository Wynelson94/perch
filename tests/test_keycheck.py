from __future__ import annotations

import pytest
from perch.keycheck import find_secret

BODY = "a1B2c3D4" * 6  # looks random, belongs to nobody

SECRETS = {
    "private key": "-----BEGIN " + "RSA PRIVATE KEY-----",
    "sk": "sk-" + BODY,
    "sk-ant": "use sk-" + "ant-api03-" + BODY + " for it",
    "stripe": "sk_" + "live_" + BODY,
    "github": "ghp_" + BODY[:36],
    "github fine": "github_" + "pat_" + BODY,
    "aws": "AKIA" + "ABCDEFGH12345678",
    "slack": "xox" + "b-123456789012-" + BODY,
    "google": "AIza" + BODY[:35],
    "jwt": ".".join(["eyJ" + BODY[:20], "eyJ" + BODY[:30], BODY[:40]]),
    "bearer": "Authorization: Bearer " + BODY,
    "password equals": "password=" + "hunter2hunter2",
    "password is": "the password is " + "tr0ub4dor-and-3",
    "api key colon": "API_KEY: '" + BODY[:16] + "'",
    "url": "postgres://" + "app:" + "s3cretpw@db.example.com/main",
    "npm": "npm_" + BODY[:36],
    "supabase": "sbp_" + "0123456789abcdef" * 2 + "01234567",
    "resend": "re_" + BODY[:8] + "_" + BODY[:24],
}

ORDINARY = [
    "the password is wrong again",
    "the token count is down 40%, secret sauce: fewer retries",
    "merged 755c583, tests at 970",
    "commit 4729eafdeffda02afeae3115f89016334a1b7b9a is on the branch",
    "id 1b9d6bcd-bbfd-4b2d-9b5d-ab8dfbbd4bed",
    "see http://127.0.0.1:47717/ and ask @wren",
    "password: ask me in the window",
    "the desk-lamp-and-chair-and-table-set arrived",
    "npm_config_legacy_peer_deps=true makes npm ci work",
    "npm_config_node_gyp_version_10 is set",
    "re_calculate_invoice_totals is slow, re_export_all_public_symbols isn't",
]


@pytest.mark.parametrize("name", SECRETS)
def test_finds(name):
    kind = find_secret(SECRETS[name])
    assert kind
    assert kind not in SECRETS[name] and BODY[:8] not in kind


@pytest.mark.parametrize("text", ORDINARY)
def test_leaves_ordinary_text_alone(text):
    assert find_secret(text) is None
