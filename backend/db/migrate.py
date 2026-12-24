"""Apply ordered SQL migrations once; invoke before API/worker startup."""

from pathlib import Path

import psycopg

from core.config import get_settings


def main():
    with psycopg.connect(get_settings().database_url) as connection:
        connection.execute("SELECT pg_advisory_xact_lock(7342851)")
        connection.execute("CREATE TABLE IF NOT EXISTS schema_migrations (name text PRIMARY KEY)")
        for path in sorted(Path(__file__).with_name("migrations").glob("*.sql")):
            exists = connection.execute(
                "SELECT 1 FROM schema_migrations WHERE name=%s", (path.name,)
            ).fetchone()
            if not exists:
                connection.execute(path.read_text(encoding="utf-8"))
                connection.execute("INSERT INTO schema_migrations VALUES (%s)", (path.name,))
                print(f"Applied {path.name}", flush=True)


if __name__ == "__main__":
    main()
