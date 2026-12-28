"""Encrypt integration credentials at rest with Fernet (§5, §11)."""

from __future__ import annotations

import json
from typing import Any

from cryptography.fernet import Fernet, InvalidToken


class SecretKeyMissing(RuntimeError):
    pass


def _fernet(key: str | None) -> Fernet:
    if not key:
        raise SecretKeyMissing(
            "SECRET_KEY is not set. Generate one with: "
            'python -c "from cryptography.fernet import Fernet; '
            'print(Fernet.generate_key().decode())"'
        )
    return Fernet(key.encode() if isinstance(key, str) else key)


def encrypt_config(config: dict[str, Any], key: str | None) -> str:
    """Serialise an integration config dict and encrypt it."""
    return _fernet(key).encrypt(json.dumps(config, sort_keys=True).encode()).decode()


def decrypt_config(token: str, key: str | None) -> dict[str, Any]:
    try:
        return json.loads(_fernet(key).decrypt(token.encode()))
    except InvalidToken as exc:  # wrong key or tampered value
        raise ValueError("integration config could not be decrypted") from exc
