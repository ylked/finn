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
    quick.py       quick entries: "12.50 Migros" → default account, category from rules / history / AI
    feeds.py       bank feeds: transactions read online → provisional entries the statement takes over
    card_mail.py   card payments announced by e-mail (Resend webhook) → quick entries
    invoices.py    bills to pay and invoices sent: booking · payments · numbering · QR-bill data
    openitems.py   who owes what: match lines that settle each other · open items · suggestions
    qrbill.py      Swiss QR-bill: references (QRR / SCOR), payload, QR code (pure, no database)

app/budgets/     plans per account and how the books compare (reads the books, never changes them)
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

A CSV import read with a wrong mapping (the purchase date as the booking date) is read again from its lines'
raw rows with the corrected profile (`statement.reread`): only the dates and duplicate keys change, and only
when every line keeps its amount and text. The database allows those dates to change only in a transaction
that declares the re-read (migration 0016); account and amount never change.

Statement balances (camt, or a CSV's balance column) are stored per file in the account's natural
sign (a card's: what is owed). A CSV balance column also shows where a row is missing: each balance
must follow from the previous one plus the rows between.

## Quick entries

`books/quick.py`: an expense or income from an amount and a few words, from the app's quick form or
dictated to Siri (`POST /api/inbox/expense` with a personal access token; dictation forms such as
"12 francs 50", "8.-", "hier" are parsed). Paid from the ledger's default account (`quick_account_id`)
unless another is given. Classified as imports are, so a category is never required: the one chosen
(confirmed), else a rule, else where the merchant's last entries went (to review), else the AI (on
suspense meanwhile). When the statement arrives, its line links to the entry like any manual one.

## Bank feeds

`app/integrations/` holds one module per online service: a subclass of `Integration` that lists the connections
a key opens and their booked transactions, and nothing else (read-only). `books/feeds.py` does the rest, the same
for all. A `Feed` links a connection to an account; the worker reads it when `next_sync_at` is due (every 12 or 24
hours, an hour after a failure). Its key is stored encrypted (`vault.py`, from SECRET_KEY).

A feed never replaces a statement. A transaction no statement has yet becomes an entry of source `feed`,
classified like a quick entry, or is linked to one already typed. On import, the line of the same account, booking
date and amount takes that entry over (`take_over`): source, date and text become the statement's, the
classification stays. Where statements already reach, nothing is entered.

Services may give no transaction ids, so equal ones (day, amount, currency) are counted against the stored
`feed_items`; one row per transaction also keeps deleted entries from coming back.

To add a service: a module in `app/integrations/` and its line in `INTEGRATIONS`. Settings shows it by itself.

## Card payments by e-mail

`books/card_mail.py`: Resend receives the bank's notification and calls `POST /api/webhooks/resend`, trusted by
its signature (`resend.py`; the signing secret is looked up with the API key). The webhook only stores the
e-mail as pending in `inbound_emails`, once per Resend id; the worker fetches its text, the text model reads it
(`ai/card_mail.py`) and it is booked as a quick entry on the ledger's card (setting `card_mail`).

The address is what routes and authorises an e-mail, as an alias service rewrites the bank's sender; so an
e-mail can do no more than add an entry to review. An amount that is not written in the e-mail is refused, a
foreign amount is not converted, and a payment already entered by hand or imported is linked, not repeated.

## Open items and invoices

People, clients and suppliers have an account of kind `receivable` (a person, a client) or `payable`
(bills to pay). Each line on such an account is an item:

- **an invoice line** (`invoice_id`): what an invoice bills, or one of its payments. The invoice is
  the item; it is open until its payments cover it. A bill to pay (`direction = in`) is booked
  expense / 2000. An invoice sent (`out`) books nothing: it asks a person for entries already on
  their account (advances: their share of a purchase, a cost paid for them — an asset, not an
  income); those lines carry its id and its amount is their sum;
- **a loose line**: something owed (the share of a purchase someone owes me, a cost to be invoiced
  later) or something that pays. Lines that settle each other share a `match_id`; a match holding
  both sides and adding up to zero is closed, otherwise its remainder is still open (partial).

Matching changes no amount and no account. The database keeps a match on one receivable / payable
account and never on an invoice line (migration 0010). `set_lines` keeps a line's match and invoice
while the line stays on its account; undo puts back the exact links of the snapshot. Suggestions
(one payment = one item, or the sum of up to four items close in date, when exactly one combination
fits) are only proposed, never applied.

An invoice sent is made from a person's open entries (what they owe, not invoiced or matched yet).
It gets the year's next number (`2026-001`) and its payment reference: a QR reference
(27 digits, mod 10) with a QR-IBAN, an ISO 11649 creditor reference (`RF…`) with a plain IBAN. The
creditor (name, address, IBAN, payment terms) is the ledger setting `invoicing`, validated on save. On import, money in carrying the reference (or the exact amount from the client,
one invoice fitting) is linked to the invoice; a partial payment leaves the rest open, and the QR-bill
then asks for the rest. Deleting it puts its entries back among the open items. The PDF (WeasyPrint) lists the entries and carries the standard payment part (receipt + payment
part, 105 mm, Swiss cross on an error-correction-M code).

A bill can have a **planned payment** (`planned_date`, `planned_account_id`): an order entered in
e-banking, not executed yet. It books nothing, since the money is still owed and the order can still
change; the bill only leaves the to-do list (not overdue). On import, a line on the planned account for
exactly what is left, within `match_tolerance_days` of the planned date, is its payment even when the
text names neither the payee nor the reference; planning a bill whose payment is already imported
links it at once. Once paid, the plan is cleared. When the account's statements pass the planned date
plus the window without the payment, the plan is *late* (the order failed or changed). A card's bill left unpaid is
*carried* once a newer bill of the same card exists: the bank moved what it left into that one ("amount of
the last bill"), the one to pay now. "Mark as paid"
stays for a payment already made: it books it at once, and the statement line reconciles with it.

## People

Each person has **one running account** (kind `receivable`, under 1100): what they owe me is positive,
what I owe them negative, so their whole history (advances, refunds, offsets) is on one account and a
match can settle both ways. The balance sheet never nets people against each other: a person's account
whose balance is in their favour is shown among the debts, under the people group on the liability side
(2100) (`reports.service._presented`); the books are untouched.

The `contacts` table (migration 0012) holds what the books do not, one row per person's account (created on
first use; the name stays the account's): person or organisation, structured address (the QR-bill's
debtor, printed under "Payable by"), e-mail, phone, their IBAN (to pay them back), language, and the token
of the page shared with them. Suppliers stay on 2000 (bills to pay) and shops are merchants.

**Shared page** `/s/<token>` (`routers/share.py`, server-rendered, no login, outside `/api` and the PWA's
navigation fallback): the balance; what is still open, with the receipts of what they owe (served at
`/s/<token>/documents/<id>`, only for those entries, never my proofs of payment); each settlement with the
items it cleared and what paid them, as in the app; their invoices with QR-bill, PDF and what each covers;
how to pay without an invoice (TWINT, plain IBAN); and every entry on their account with its status. The token is 32 random URL-safe
characters; renewing or disabling it closes the old link at once. `no-store`, `noindex`, no referrer, a
CSP allowing nothing but inline styles.

**E-mail** (`mailer.py`, SMTP settings `SMTP_*`, disabled while `SMTP_HOST` is empty): the server drafts the
text (an invoice with its payment details, or the balance between us, plus the link when shared), the
user edits and sends it; an invoice goes with its PDF and gets `sent_at`. Replies go to the invoicing
setting's e-mail (`Reply-To`).

## Budgets

`app/budgets/` plans spending and income and compares with the books; it never changes the books.

- `plan.py` (pure): a **line** plans an amount per frequency (`once`, `week`, `month`, `quarter`, `year`)
  on one expense or income account, over its own date range inside the budget's period. Each calendar
  period gets the amount pro rata of its days in the range, spread evenly over its days; `once` spreads
  the amount over the line's range. An account has as many lines as needed (a monthly amount, plus a
  yearly bill in March…). Suggestions from the last 12 complete months: the median month as a monthly
  line, and each clearly higher month's excess as a one-off line in the same month.
- `service.py`: the only code that changes budgets. Lines stay in the period; an account and one of its
  sub-accounts are never both planned in a budget (a group's actuals include its children: totals
  would count them twice); an account used in a budget cannot be deleted.
- `analysis.py`: actuals are the books' figures (as in the income statement) up to today. Per account
  and in total: planned for the period and to date, variance, last year's same days, month by month, and
  the forecast of the end: actual + mean × months left, with an 80 % range and the probability of an
  unfavourable end (overspending, or income short) from the monthly standard deviation of the last 12
  months (normal approximation), beside the run rate. Spending on accounts not planned is listed and
  counts in the total.

## Reconciliation

`checks.py` compares books and statements per account. An entry on the account that no statement
line backs is *in transit* (`checks.in_transit`) when it is dated after the last statement, or
within the matching window (`match_tolerance_days`) before its end and is not a probable duplicate
of a booked statement line: a card payment reaches the bank days later. As in any bank
reconciliation, books − in transit = statement; the difference shown is what is left. Once a later
statement covers its date, an entry still missing is a problem. Closing a period still requires
every entry up to that date to be on a statement.

## Tests

- `tests/conftest.py` runs `app/integrity.py` after every test: any broken rule fails the test.
- Unit tests per operation of `app/books`, API tests per workflow, a full life-cycle test, and
  regression tests on invented statements (`backend/tests/statements`), never real ones.
