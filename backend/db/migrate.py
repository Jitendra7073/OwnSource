"""Apply ordered SQL migrations on a direct or session-pooled connection."""

from contextlib import nullcontext
from hashlib import sha256
import os
from pathlib import Path
import re

import psycopg
from psycopg.conninfo import conninfo_to_dict

from core.config import get_settings


def _apply_indexes(conn, sql):
    # One retryable index per line. Never split arbitrary SQL on semicolons.
    for line in sql.splitlines():
        if not line.strip() or line.startswith("--"):
            continue
        match = re.fullmatch(r"CREATE INDEX CONCURRENTLY IF NOT EXISTS (\w+) ON [^;]+;", line)
        if not match:
            raise ValueError(f"Unsupported nontransactional SQL: {line}")
        conn.execute(line)
        valid = conn.execute(
            "SELECT indisvalid FROM pg_index WHERE indexrelid=to_regclass(%s)", (match[1],)
        ).fetchone()
        if not valid or not valid[0]:
            raise RuntimeError(f"Invalid index {match[1]}: inspect and rebuild before retry")


def _apply(conn, directory):
    conn.execute("SET lock_timeout='3s'")
    conn.execute("SET statement_timeout='10min'")
    conn.execute("SELECT pg_advisory_lock(7342851)")
    conn.execute("CREATE TABLE IF NOT EXISTS schema_migrations (name text PRIMARY KEY)")
    conn.execute(
        "ALTER TABLE schema_migrations ADD COLUMN IF NOT EXISTS checksum_sha256 text, "
        "ADD COLUMN IF NOT EXISTS applied_at timestamptz DEFAULT now(), "
        "ADD COLUMN IF NOT EXISTS transactional boolean NOT NULL DEFAULT true"
    )
    applied = dict(conn.execute("SELECT name, checksum_sha256 FROM schema_migrations").fetchall())
    files = {p.name: p.read_text(encoding="utf-8") for p in sorted(directory.glob("*.sql"))}
    digests = {name: sha256(sql.encode()).hexdigest() for name, sql in files.items()}
    for name, checksum in applied.items():
        if name not in files or (checksum is not None and checksum != digests[name]):
            raise RuntimeError(f"Missing or modified migration: {name}")
    for name, sql in files.items():
        if name in applied:
            if applied[name] is None:
                conn.execute("UPDATE schema_migrations SET checksum_sha256=%s WHERE name=%s", (digests[name], name))
            continue
        transactional = not sql.startswith("-- transactional: false\n")
        with conn.transaction() if transactional else nullcontext():
            if transactional:
                conn.execute("SET LOCAL statement_timeout='120s'")
                conn.execute(sql)
            else:
                _apply_indexes(conn, sql)
            conn.execute(
                "INSERT INTO schema_migrations (name, checksum_sha256, transactional) VALUES (%s,%s,%s)",
                (name, digests[name], transactional),
            )
        print(f"Applied {name}", flush=True)


def _check_service_logins(conn, names):
    if not names:
        return
    rows = conn.execute(
        "SELECT rolname FROM pg_roles WHERE rolcanlogin AND rolname = ANY(%s) "
        "AND (rolvaliduntil IS NULL OR rolvaliduntil > now())",
        (names,),
    ).fetchall()
    missing = sorted(set(names) - {row[0] for row in rows})
    if missing:
        raise RuntimeError(
            "Migrations complete. Missing, disabled or expired PostgreSQL logins: "
            + ", ".join(missing)
            + ". Provision service logins before starting Compose (see backend/README.md)."
        )


def main():
    url = get_settings().database_url
    if conninfo_to_dict(url).get("port") == "6543":
        raise RuntimeError("Migrations require a session connection")
    with psycopg.connect(url, autocommit=True) as conn:
        _apply(conn, Path(__file__).with_name("migrations"))
        _check_service_logins(conn, os.getenv("REQUIRED_DB_LOGINS", "").split())


if __name__ == "__main__":
    main()
