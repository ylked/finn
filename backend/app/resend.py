"""Resend, the service that receives e-mails for Finn: its API and the signature of its webhooks.

A webhook only announces an e-mail (metadata); its text is fetched with the API key. The same key gives
the webhook's signing secret, so there is one setting: RESEND_API_KEY.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import threading
import time

import httpx

from .config import get_settings

API = "https://api.resend.com"
WEBHOOK_PATH = "/api/webhooks/resend"
TOLERANCE = 300  # seconds between signature and reception (a captured request cannot be replayed later)
LOOKUP_EVERY = 60  # seconds: requests with a wrong signature must not turn into calls to Resend


class ResendError(RuntimeError):
    pass


def webhook_url() -> str:
    return get_settings().app_base_url.rstrip("/") + WEBHOOK_PATH


def _get(path: str) -> dict:
    key = get_settings().resend_api_key
    if not key:
        raise ResendError("RESEND_API_KEY is not set")
    try:
        r = httpx.get(API + path, headers={"Authorization": f"Bearer {key}"}, timeout=20)
        r.raise_for_status()
        return r.json()
    except httpx.HTTPStatusError as e:
        raise ResendError(f"Resend answered {e.response.status_code}") from e
    except (httpx.HTTPError, ValueError) as e:
        raise ResendError(f"Resend cannot be reached: {e}") from e


def received_email(email_id: str) -> dict:
    return _get(f"/emails/receiving/{email_id}")


def find_webhook() -> dict | None:
    """The webhook that calls this Finn, with its signing secret; None when there is none yet."""
    for w in _get("/webhooks").get("data") or []:
        if (w.get("endpoint") or "").rstrip("/") == webhook_url():
            return _get(f"/webhooks/{w['id']}")
    return None


class _Secret:
    """The signing secret, looked up when first needed and again when a signature does not match it
    (webhook created anew), at most once a minute."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.value: str | None = None
        self.looked_up = float("-inf")

    def refresh(self) -> str | None:
        with self._lock:
            if time.monotonic() - self.looked_up >= LOOKUP_EVERY:
                self.looked_up = time.monotonic()
                self.value = (find_webhook() or {}).get("signing_secret")
            return self.value


secret = _Secret()


def signature(key: str, msg_id: str, timestamp: str, body: bytes) -> str:
    """Svix scheme: HMAC-SHA256 of "id.timestamp.body" with the base64 key after "whsec_"."""
    raw = base64.b64decode(key.removeprefix("whsec_"))
    return base64.b64encode(hmac.new(raw, f"{msg_id}.{timestamp}.".encode() + body, hashlib.sha256).digest()).decode()


def verify(headers, body: bytes) -> bool:
    """Whether Resend signed this request, recently."""
    msg_id, timestamp = headers.get("svix-id", ""), headers.get("svix-timestamp", "")
    sent = [s[3:].encode() for s in headers.get("svix-signature", "").split() if s.startswith("v1,")]
    if not (msg_id and sent and timestamp.isascii() and timestamp.isdigit()
            and abs(time.time() - int(timestamp)) <= TOLERANCE):
        return False

    def matches(key: str | None) -> bool:
        return bool(key) and any(hmac.compare_digest(signature(key, msg_id, timestamp, body).encode(), s) for s in sent)

    return matches(secret.value) or matches(secret.refresh())
