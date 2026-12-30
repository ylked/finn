"""Magic Heidi (magicheidi.ch): reads Swiss bank accounts through SIX bLink or EBICS.

API: https://api.magicheidi.ch/v1/docs. Its key gives full access to the Magic Heidi account, so only the
two GET requests below exist here: nothing is written there. Magic Heidi reads the bank itself once a day.
Its transactions have no id, and those of all the accounts of a connection come in one list.
"""

from __future__ import annotations

import datetime as dt
import json
from decimal import Decimal
from urllib.parse import quote

import httpx

from .base import Integration, IntegrationError, RemoteAccount, RemoteConnection, RemoteTransaction

API = "https://api.magicheidi.ch/v1"


def _get(secret: str, path: str):
    try:
        r = httpx.get(API + path, headers={"Authorization": f"Bearer {secret}"}, timeout=60)
    except (httpx.HTTPError, ValueError) as e:  # ValueError: a key that cannot be a header
        raise IntegrationError(f"Magic Heidi : {type(e).__name__}") from e
    if r.status_code == 401:
        raise IntegrationError("Magic Heidi : clé API refusée / API key refused")
    try:
        body = json.loads(r.text, parse_float=Decimal)
        if body["success"]:
            return body["data"]
        message = body.get("error")
    except (ValueError, KeyError, TypeError, AttributeError):
        message = None
    raise IntegrationError(f"Magic Heidi : {message or r.status_code}")


class MagicHeidi(Integration):
    kind = "magicheidi"
    name = "Magic Heidi"
    secret_help = {
        "fr": "Dans l’app Magic Heidi : Réglages → Informations sur l’app → clé API.",
        "en": "In the Magic Heidi app: Settings → App information → API key.",
    }

    def connections(self, secret: str) -> list[RemoteConnection]:
        out = []
        for c in _get(secret, "/bank/connections"):
            error = c.get("lastSyncError")
            if c["status"] != "active":
                error = error or ("Accès à la banque perdu : reconnectez-la dans Magic Heidi / "
                                  "access to the bank lost: connect it again in Magic Heidi")
            as_of = c.get("lastSyncedAt")
            out.append(RemoteConnection(
                id=c["id"], name=c.get("providerName") or "Magic Heidi",
                accounts=[RemoteAccount(a.get("iban"), a.get("designation") or a.get("currency") or "")
                          for a in c.get("accounts") or []],
                as_of=dt.datetime.fromisoformat(as_of) if as_of else None, error=error))
        return out

    def transactions(self, secret: str, connection_id: str) -> list[RemoteTransaction]:
        data = _get(secret, f"/bank/connections/{quote(connection_id, safe='')}/entries")
        if data.get("truncated"):
            raise IntegrationError("Magic Heidi : liste incomplète / incomplete list")
        return [RemoteTransaction(dt.date.fromisoformat(e["date"]),
                                  Decimal(e["amount"]) if e["isCredit"] else -Decimal(e["amount"]),
                                  e["currency"], " ".join((e.get("label") or "").split()))
                for e in data["items"]]
