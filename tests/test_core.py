from __future__ import annotations

from datetime import date

import pytest
from cryptography.fernet import Fernet

from core.crypto import SecretKeyMissing, decrypt_config, encrypt_config
from core.idempotency import job_key, normalise_domain


@pytest.mark.parametrize(
    "raw, expected",
    [
        ("Acme.com", "acme.com"),
        ("https://www.acme.com/pricing?x=1", "acme.com"),
        ("http://acme.io:8080/", "acme.io"),
        ("  sales@acme.co.uk ", "acme.co.uk"),
        ("acme.com.", "acme.com"),
    ],
)
def test_normalise_domain(raw, expected):
    assert normalise_domain(raw) == expected


def test_job_key_is_deterministic():
    k1 = job_key("detect", "org1", "acme.com", day=date(2026, 1, 5))
    k2 = job_key("detect", "org1", "acme.com", day=date(2026, 1, 5))
    assert k1 == k2 == "detect:org1:acme.com:2026-01-05"
    assert job_key("crm_sync", "org1", "hubspot", "acme.com") == "crm_sync:org1:hubspot:acme.com"


def test_job_key_rejects_bad_stage():
    with pytest.raises(ValueError):
        job_key("de:tect", "org1")


def test_config_encryption_roundtrip():
    key = Fernet.generate_key().decode()
    token = encrypt_config({"api_key": "sk-test", "region": "eu"}, key)
    assert "sk-test" not in token
    assert decrypt_config(token, key) == {"api_key": "sk-test", "region": "eu"}


def test_config_decryption_with_wrong_key_fails():
    token = encrypt_config({"a": 1}, Fernet.generate_key().decode())
    with pytest.raises(ValueError):
        decrypt_config(token, Fernet.generate_key().decode())


def test_missing_secret_key_is_explicit():
    with pytest.raises(SecretKeyMissing):
        encrypt_config({"a": 1}, None)
