"""Keys of other services kept in the database: encrypted, so a database dump alone does not give them.

The encryption key derives from SECRET_KEY; when that changes, the keys have to be entered again."""

from __future__ import annotations

import base64
import hashlib

from cryptography.fernet import Fernet, InvalidToken

from .config import get_settings


class VaultError(ValueError):
    pass


def _fernet() -> Fernet:
    digest = hashlib.sha256(b"finn vault\0" + get_settings().secret_key.encode()).digest()
    return Fernet(base64.urlsafe_b64encode(digest))


def seal(value: str) -> str:
    return _fernet().encrypt(value.encode()).decode()


def unseal(value: str) -> str:
    try:
        return _fernet().decrypt(value.encode()).decode()
    except InvalidToken as e:
        raise VaultError("Clé illisible (SECRET_KEY a changé) : saisissez-la à nouveau / "
                         "key unreadable (SECRET_KEY changed): enter it again") from e
