#!/usr/bin/env python3
"""Refuse to publish private data: secrets, and what this machine's own books contain.

    scripts/check_private.py            commits not on the remote yet (what the pre-push hook runs)
    scripts/check_private.py --all      the whole history

Added lines, file names and commit messages are searched for the values of .env, for the IBANs, e-mail
addresses and people of the running Finn's database, and for anything shaped like a key or a card number.
Findings are masked. When the database cannot be read the check fails: an unchecked push is not a safe one.
Enable once per clone: git config core.hooksPath .githooks
"""

from __future__ import annotations

import re
import subprocess
import sys
import unicodedata
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PATTERNS = {
    "webhook secret": r"whsec_[A-Za-z0-9+/=]{16,}",
    "API key": r"\b(?:re|sk|pk|rk)[-_](?=[A-Za-z0-9_-]*\d)(?=[A-Za-z0-9_-]*[A-Z])[A-Za-z0-9_-]{16,}",
    "GitHub token": r"\bgh[pousr]_[A-Za-z0-9]{20,}|github_pat_\w{20,}",
    "Finn token": r"\bfinn_(?=\w*\d)(?=\w*[A-Z])[A-Za-z0-9_-]{24,}",
    "private key": r"BEGIN [A-Z ]*PRIVATE KEY",
    "card number": r"\b[2-6]\d{3}[ \d]{0,3}X{2,}[X ]*\d{4}\b",
}
PRIVATE_FILES = re.compile(r"(^|/)(data/|\.env(?!\.example$))|\.(sql|dump|gz|bundle|pem|key|swp)$")
SQL = """
SELECT 'IBAN', iban FROM accounts WHERE iban IS NOT NULL
UNION SELECT 'IBAN', counterparty_iban FROM bank_entries WHERE counterparty_iban IS NOT NULL
UNION SELECT 'e-mail address', email FROM users WHERE email IS NOT NULL
UNION SELECT 'e-mail address', email FROM contacts WHERE email IS NOT NULL
UNION SELECT 'e-mail address', settings->'card_mail'->>'address' FROM ledgers WHERE settings->'card_mail'->>'address' IS NOT NULL
UNION SELECT 'person', name FROM accounts WHERE kind = 'receivable' AND NOT is_group
UNION SELECT 'person', counterparty FROM bank_entries WHERE counterparty ~ '^[^,0-9]+, [^,0-9]+$'
"""


def run(*cmd: str) -> str:
    return subprocess.run(cmd, cwd=ROOT, check=True, capture_output=True, text=True, errors="replace").stdout


def fold(s: str) -> str:
    s = s.lower().translate(str.maketrans({"ä": "ae", "ö": "oe", "ü": "ue"}))
    return "".join(c for c in unicodedata.normalize("NFKD", s) if not unicodedata.combining(c))


def words(s: str) -> list[str]:
    return re.findall(r"[^\W_]+", fold(s))


def private_values() -> list[tuple[str, re.Pattern]]:
    out = []
    example = (ROOT / ".env.example").read_text()
    env = ROOT / ".env"
    for line in env.read_text().splitlines() if env.exists() else []:
        name, _, value = line.partition("=")
        value = value.strip().strip("\"'")
        if not line.startswith("#") and len(value) >= 8 and value not in example and not name.endswith("_URL"):
            out.append((name, re.compile(re.escape(fold(value)))))
    user = subprocess.run(["docker", "compose", "exec", "-T", "db", "sh", "-c", 'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -AtF "\t"'],
                          cwd=ROOT, check=True, capture_output=True, text=True, input=SQL)
    if user.stderr.strip():
        raise RuntimeError(user.stderr.strip())
    owner = set(words(run("git", "config", "user.name")))  # signs the commits and the license
    for row in user.stdout.splitlines():
        kind, _, value = row.partition("\t")
        if kind == "IBAN":
            out.append((kind, re.compile(r"\s?".join(re.sub(r"\s", "", fold(value))))))
        elif kind == "person":
            w = words(value)
            if len(w) >= 2 and set(w) != owner:
                for order in (w, w[1:] + w[:1], w[-1:] + w[:-1]):
                    out.append((kind, re.compile(r"\b" + r"[\W_]+".join(order) + r"\b")))
        else:
            out.append((kind, re.compile(re.escape(fold(value)))))
    return out


def added(revs: list[str]):
    """(commit, where, text) of everything the commits add."""
    commit = where = ""
    for line in run("git", "log", "-p", "--no-color", "--no-ext-diff", "--format=commit %h%n%B", *revs).splitlines():
        if m := re.fullmatch(r"commit ([0-9a-f]{7,})", line):
            commit, where = m[1], "message"
        elif line.startswith("diff --git "):
            where = ""
        elif line.startswith("+++ "):
            where = line[6:]
        elif where == "message":
            yield commit, where, line
        elif line.startswith("+") and where:
            yield commit, where, line[1:]


def main() -> int:
    revs = ["--all"] if "--all" in sys.argv else ["HEAD", "--branches", "--tags", "--not", "--remotes"]
    try:
        private = private_values()
    except (subprocess.CalledProcessError, RuntimeError, OSError) as e:
        print(f"check_private: Finn's database cannot be read, start it first ({e})", file=sys.stderr)
        return 1
    patterns = [(k, re.compile(p)) for k, p in PATTERNS.items()]
    found = set()
    for commit, where, text in added(revs):
        folded = fold(text)
        hits = [(k, m[0]) for k, p in patterns if (m := p.search(text))]
        hits += [(k, m[0]) for k, p in private if (m := p.search(folded))]
        found |= {(where, k, v[:2] + "…" + v[-1:], commit) for k, v in hits}
    for name in {f for f in run("git", "log", "--name-only", "--format=", *revs).splitlines() if PRIVATE_FILES.search(f)}:
        found.add((name, "private file", "", ""))
    for where, kind, value, commit in sorted(found):
        print(f"{where}: {kind} {value} {commit}", file=sys.stderr)
    if found:
        print("check_private: private data found, nothing may be pushed", file=sys.stderr)
        return 1
    print("check_private: nothing private")
    return 0


if __name__ == "__main__":
    sys.exit(main())
