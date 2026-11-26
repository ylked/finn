"""The books: the only code that changes entries, statement lines and their links.

See docs/ARCHITECTURE.md. Callers (routers, MCP tools, the worker, AI) use these modules:

- ``entries``: create, edit, classify, confirm, delete, absorb
- ``statement``: import a file, book a statement line, link, unlink, merge transfer halves, delete an import
- ``documents``: attach, detach, create an entry from a receipt, delete a document
- ``invoices``: book an invoice, link and unlink payments
"""
