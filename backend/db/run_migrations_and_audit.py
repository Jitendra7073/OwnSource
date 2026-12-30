"""Apply ordered SQL migrations and run verify_security_grants.sql without requiring psql.

Usage (from backend/):
    python -m db.run_migrations_and_audit
    python -m db.run_migrations_and_audit --audit-only
"""

from __future__ import annotations

import argparse
from pathlib import Path
import sys

import psycopg
from psycopg.rows import dict_row

from core.config import get_settings
from db import migrate as migrate_mod

VERIFY_SQL_PATH = Path(__file__).with_name("verify_security_grants.sql")


def _split_sql_statements(sql_text: str) -> list[str]:
    """Split simple read-only SQL file statements cleanly while skipping comment-only blocks."""
    statements: list[str] = []
    for raw in sql_text.split(";"):
        lines = [
            line for line in raw.splitlines()
            if line.strip() and not line.strip().startswith("--")
        ]
        stmt = "\n".join(lines).strip()
        if stmt:
            statements.append(stmt)
    return statements


def _print_rows(title: str, rows: list[dict]) -> None:
    print(f"\n=== {title} ({len(rows)} row(s)) ===")
    if not rows:
        print("  (none)")
        return
    cols = list(rows[0].keys())
    print("  " + " | ".join(cols))
    print("  " + "-+-".join("-" * len(c) for c in cols))
    for r in rows:
        print("  " + " | ".join(str(r.get(c)) for c in cols))


def run_audit(database_url: str) -> int:
    sql_text = VERIFY_SQL_PATH.read_text(encoding="utf-8")
    statements = _split_sql_statements(sql_text)
    titles = [
        "1. Runtime & Supabase Role Privileges",
        "2. RLS and client grants",
        "3. Tenant integrity violations",
        "4. Active RLS Policies",
        "5. Cross-Owner widget_documents Check (MUST BE 0 ROWS)",
        "6. Installed Extensions (pgvector etc.)",
        "7. Key Postgres Settings",
    ]
    failures = 0
    with psycopg.connect(database_url, autocommit=True, row_factory=dict_row) as conn:
        for idx, stmt in enumerate(statements):
            title = titles[idx] if idx < len(titles) else f"Query {idx + 1}"
            rows = conn.execute(stmt).fetchall()
            _print_rows(title, rows)
            if idx == 0:
                runtime = {"rag_api", "rag_worker", "rag_enricher", "rag_dispatcher"}
                missing = runtime.difference(r["rolname"] for r in rows)
                if missing:
                    print(f"Missing runtime roles: {sorted(missing)}", file=sys.stderr)
                    failures += len(missing)
                failures += sum(
                    1 for r in rows if r["rolname"] in runtime and
                    (r["rolsuper"] or r["rolbypassrls"] or r["rolcreaterole"] or r["rolcreatedb"])
                )
            elif idx == 1:
                failures += sum(1 for r in rows if not r["rls_enabled"] or not r["rls_forced"] or r["client_grants"])
            elif idx in (2, 4):
                failures += len(rows)
            elif idx == 3:
                if not any(r["tablename"] == "revoked_sessions" and
                           r["policyname"] == "dispatcher_expired_revocations" and
                           r["permissive"] == "RESTRICTIVE" and r["cmd"] == "ALL" and
                           "rag_dispatcher" in r["roles"] and r["qual"] == "(expires_at <= now())"
                           for r in rows):
                    print("Missing restrictive dispatcher expiry policy", file=sys.stderr)
                    failures += 1
            elif idx == 5:
                versions = {r["extname"]: r["extversion"] for r in rows}
                if "pg_trgm" not in versions or tuple(map(int, versions.get("vector", "0").split(".")[:2])) < (0, 8):
                    print("ERROR: pg_trgm and pgvector >= 0.8 are required", file=sys.stderr)
                    failures += 1
    return failures


def main() -> int:
    parser = argparse.ArgumentParser(description="Apply DB migrations and run security grant audit.")
    parser.add_argument("--audit-only", action="store_true", help="Skip applying migrations; run read-only audit only.")
    args = parser.parse_args()

    settings = get_settings()
    if not settings.database_url:
        print("ERROR: DATABASE_URL is not configured in backend/.env or environment.", file=sys.stderr)
        return 2

    if not args.audit_only:
        print("=== Applying ordered migrations ===")
        migrate_mod.main()
        print("Migrations finished successfully.")

    failures = run_audit(settings.database_url)
    if failures:
        print(f"\nAUDIT FAILED with {failures} blocking issue(s).", file=sys.stderr)
        return 1
    print("\nAUDIT PASSED (no blocking grant or cross-owner integrity issues detected).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
