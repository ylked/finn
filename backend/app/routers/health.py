"""Health check for monitors (Uptime Kuma, Docker's HEALTHCHECK): no login, nothing private.

200 with every check "ok" when Finn can serve; 503 naming the failing checks otherwise, so a monitor can
alert on the status code alone (or on the keyword "ok" / the JSON field "status").
"""

from __future__ import annotations

import os
from functools import lru_cache
from pathlib import Path

from alembic.config import Config
from alembic.script import ScriptDirectory
from fastapi import APIRouter
from fastapi.responses import JSONResponse
from sqlalchemy import text

from ..config import get_settings
from ..db import engine

router = APIRouter()

BACKEND = Path(__file__).resolve().parents[2]


@lru_cache
def _schema_heads() -> set[str]:
    cfg = Config(str(BACKEND / "alembic.ini"))
    cfg.set_main_option("script_location", str(BACKEND / "alembic"))
    return set(ScriptDirectory.from_config(cfg).get_heads())


def _checks() -> dict[str, str]:
    checks: dict[str, str] = {}
    try:
        with engine.connect() as conn:
            applied = set(conn.execute(text("SELECT version_num FROM alembic_version")).scalars())
        checks["database"] = "ok"
        # the code expects a schema the database does not have yet (or no longer)
        checks["schema"] = "ok" if applied == _schema_heads() else "outdated"
    except Exception:
        checks["database"] = "unreachable"
    uploads = get_settings().upload_dir
    checks["uploads"] = "ok" if os.path.isdir(uploads) and os.access(uploads, os.W_OK) else "not writable"
    return checks


@router.api_route("/api/health", methods=["GET", "HEAD"])
def health():
    checks = _checks()
    ok = all(v == "ok" for v in checks.values())
    return JSONResponse({"status": "ok" if ok else "error", "checks": checks}, status_code=200 if ok else 503)
