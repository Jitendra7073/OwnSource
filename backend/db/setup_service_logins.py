"""One-time setup for a migrated database, before starting the Compose services."""

from pathlib import Path
from urllib.parse import urlsplit

import psycopg
from psycopg import sql


def provision(owner, services):
    grants = Path(__file__).with_name("provision_runtime_roles.sql").read_text(encoding="utf-8")
    if not grants.rstrip().endswith("COMMIT;"):
        raise ValueError("Expected a transactional role provisioning script")
    with psycopg.connect(owner, autocommit=True) as conn:
        # Keep role creation and logins in the same transaction.
        conn.execute(grants.rstrip().removesuffix("COMMIT;"))
        for role, url in services.items():
            user = urlsplit(url)
            login = role + "_login"
            if user.username.split(".")[0] != login or not user.password:
                raise ValueError(f"Expected a dedicated login for {role}")
            conn.execute(
                sql.SQL("CREATE ROLE {} LOGIN PASSWORD {} IN ROLE {}").format(
                    sql.Identifier(login), sql.Literal(user.password), sql.Identifier(role)
                )
            )
        conn.execute("COMMIT")


if __name__ == "__main__":
    env = Path(__file__).resolve().parents[1] / ".env"
    values = dict(line.split("=", 1) for line in env.read_text(encoding="utf-8").splitlines()
                  if "=" in line and not line.startswith("#"))
    urls = {f"rag_{name}": values[f"{name.upper()}_DATABASE_URL"]
            for name in ("api", "worker", "dispatcher", "enricher")}
    try:
        provision(values["MIGRATION_DATABASE_URL"], urls)
    except psycopg.Error as exc:
        raise SystemExit(f"Provisioning failed ({exc.sqlstate or 'connection error'}). Check migrations and role privileges.") from None
    print("Created four service logins.")
