# Finn architecture

Finn is a double-entry ledger fed by bank and card statements. Correctness of the books comes first;
every other feature (AI classification, receipts, invoices, insights) sits on top and goes through the
same few operations.

## Layers

```
routers/  mcp_server  worker  ai/  invoices      ← callers: HTTP, MCP tools, background jobs
              │
              ▼
app/books/                                        ← the ONLY code that changes the books
    entries.py     create · edit · classify · confirm · delete · off-statement · absorb
    statement.py   book a statement line · link · unlink · merge transfer halves · delete an import
    documents.py   attach · detach · delete a document (and the entry it alone created)
              │
              ▼
accounting.py   line validation and storage (private to books/), balances, opening balances
history.py      unit of work: who changed what (actor is mandatory), closed periods, undo
models.py + database constraints                  ← last line of defence
```

Read-only code (reports, checks, insights, reconciliation views) reads the models directly.

## Invariants

Enforced by the database (migration 0009), so no code path can break them:

1. Every entry has at least two lines, no zero line, and its lines sum to zero
   (deferred constraint trigger, checked at commit).
2. A line linked to a statement line is on that statement's account, for exactly its amount.
3. A statement line backs at most one journal line (unique).

Enforced by `app/books` (and verified by `app/integrity.py` after every test):

4. Every statement line is booked: in its own entry or linked to an existing one. Removing a link
   always gives the line back an entry (`statement.unlink`), never leaves it unbooked.
5. An entry backed by a statement line cannot be deleted; the link must be removed first, or the
   whole import deleted.
6. Statement-backed lines are immutable: same account, same amount.
7. One way to delete an entry (`entries.delete`): it releases its documents, turns an invoice it
   books back into a draft, and refreshes the invoices it pays. Every caller uses it: deleting an
   entry, a document, an import, an invoice, merging duplicates, undo.
8. One way to fold an entry into another (`entries.absorb`): documents, merchant and notes move,
   then the absorbed entry is deleted with `entries.delete`. Used by manual linking, transfer
   merging and "keep the other one" duplicates.
9. No hidden side effects: saving an entry only merges transfer halves when its accounts changed
   (classifying is what reveals a transfer). Renaming, re-dating or adding notes never merges.
10. Automatic actors (AI, rules, receipts) never change a confirmed entry. Nothing changes in a
    closed (reconciled) period of an account until it is reopened.
11. Imports lose nothing: every uploaded file is stored as received, and every row of it is
    accounted for — imported, already known, zero, or reported. Never silently skipped.

## History and actors

Every change to an entry is recorded (`transaction_events`) with the entry before and after. The
capture is central (SQLAlchemy unit of work), so nothing can change an entry without a trace.

The actor is never guessed. Each entry point declares it:

| Entry point | Actor |
|---|---|
| browser (session login) | `user` |
| MCP tools (personal access token) | `assistant` |
| background AI classification | `ai` |
| receipt reading | `receipt` |
| scripts / maintenance | must call `history.act(db, actor, note)` |

Operations can refine it per entry (`rule`, `import`, `merge`, `invoice`). A commit that changes
entries without a declared actor is refused.

## Statement import

`importers/` only parse (pure functions: bytes → rows). `books/statement.py` turns rows into
statement lines and entries:

1. store the file (`UPLOAD_DIR/<ledger>/imports/<sha256>`), downloadable from the file view;
2. parse; every row ends up imported, duplicate, zero or reported (`rows` = sum of those);
3. a row already stored on the account (same raw row, or same key) is a duplicate; re-importing a
   file adds only the rows that were missed before;
4. each new line is linked to an existing unreconciled line of the same account and amount close
   in date (a manual entry, or the other half of a transfer), else gets its own entry to classify.

## Tests

- `tests/conftest.py` runs `app/integrity.py` after every test: any broken rule fails the test.
- Unit tests per operation of `app/books`, API tests per workflow, a full life-cycle test, and
  regression tests from real statement files (`data/`, never committed).
