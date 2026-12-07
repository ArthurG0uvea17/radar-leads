"""Migrações SQL numeradas (migrations/NNNN_nome.sql), aplicadas em ordem e uma única vez."""

from __future__ import annotations

import logging
import re
import sqlite3
from pathlib import Path

from radar_leads.config import PROJECT_ROOT
from radar_leads.db.connection import utcnow

log = logging.getLogger(__name__)
_NAME = re.compile(r"^(\d{4})_[\w\-]+\.sql$")


def list_migrations(folder: Path) -> list[tuple[int, Path]]:
    found = []
    for p in folder.iterdir():
        m = _NAME.match(p.name)
        if m:
            found.append((int(m.group(1)), p))
    found.sort()
    versions = [v for v, _ in found]
    if len(versions) != len(set(versions)):
        raise RuntimeError(f"Migrações com número repetido em {folder}")
    return found


def apply_migrations(con: sqlite3.Connection, folder: Path | None = None) -> list[int]:
    folder = folder or PROJECT_ROOT / "migrations"
    con.execute(
        "CREATE TABLE IF NOT EXISTS schema_migrations (versao INTEGER PRIMARY KEY, aplicada_em TEXT NOT NULL)"
    )
    done = {r[0] for r in con.execute("SELECT versao FROM schema_migrations")}
    applied = []
    for version, path in list_migrations(folder):
        if version in done:
            continue
        sql = path.read_text(encoding="utf-8")
        try:
            con.execute("BEGIN")
            for stmt in _split_sql(sql):
                con.execute(stmt)
            con.execute(
                "INSERT INTO schema_migrations (versao, aplicada_em) VALUES (?, ?)",
                (version, utcnow()),
            )
            con.execute("COMMIT")
        except Exception:
            con.execute("ROLLBACK")
            raise
        log.info("migração aplicada", extra={"versao": version, "arquivo": path.name})
        applied.append(version)
    return applied


def _split_sql(sql: str) -> list[str]:
    """Divide um script em comandos.

    Remove comentários `--` (inclusive no fim da linha). Regra das migrações: não usar `--` nem `;`
    dentro de literais de string e não usar triggers.
    """
    lines = [re.sub(r"--.*$", "", ln) for ln in sql.splitlines()]
    return [s.strip() for s in "\n".join(lines).split(";") if s.strip()]
