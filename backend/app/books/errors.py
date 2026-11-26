"""Errors of the books operations, mapped to HTTP statuses in main.py.

- ``AccountingError`` (accounting.py, 422): the request breaks a rule (unbalanced, wrong account...).
- ``NotFound`` (404): no such object in this ledger.
- ``Conflict`` (409): allowed in general, not in the current state (statement-backed entry...).
- ``history.PeriodClosed`` / ``history.ConfirmedEntry`` (409).
"""


class NotFound(LookupError):
    pass


class Conflict(ValueError):
    pass
