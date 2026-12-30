"""Online services Finn reads bank transactions from, between two statements.

To add one: a module here with a subclass of ``Integration``, and its line in ``INTEGRATIONS``. It only
reads and translates; what becomes of the transactions is the same for all (books/feeds.py).
"""

from .base import Integration, IntegrationError, RemoteAccount, RemoteConnection, RemoteTransaction
from .magicheidi import MagicHeidi

INTEGRATIONS: dict[str, Integration] = {i.kind: i for i in (MagicHeidi(),)}

__all__ = ["INTEGRATIONS", "Integration", "IntegrationError", "RemoteAccount", "RemoteConnection", "RemoteTransaction"]
