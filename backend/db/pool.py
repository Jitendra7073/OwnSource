"""One connection pool per process, opened lazily after worker processes fork."""

from functools import lru_cache

from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

from core.config import get_settings


# Server statement timeouts do not bound a broken TCP connection. Detect lost
# peers well inside the five-minute job lease, including during large parses.
CONNECTION_KWARGS = {
    "row_factory": dict_row,
    "connect_timeout": 10,
    "keepalives": 1,
    "keepalives_idle": 30,
    "keepalives_interval": 10,
    "keepalives_count": 3,
    "tcp_user_timeout": 60000,
    "options": "-c statement_timeout=15000 -c lock_timeout=5000",
}


def _configure_connection(conn) -> None:
    """Tune pgvector HNSW recall once per pooled connection without breaking pre-migration DBs."""
    for stmt in (
        "SET hnsw.ef_search = 100",
        "SET hnsw.iterative_scan = relaxed_order",
        "SET pg_trgm.word_similarity_threshold = 0.5",
    ):
        try:
            conn.execute(stmt)
            conn.commit()
        except Exception:
            try:
                conn.rollback()
            except Exception:
                pass


@lru_cache(maxsize=1)
def pool():
    settings = get_settings()
    return ConnectionPool(
        settings.database_url,
        min_size=settings.db_pool_min_size,
        max_size=settings.db_pool_max_size,
        timeout=10,
        check=ConnectionPool.check_connection,
        configure=_configure_connection,
        kwargs=CONNECTION_KWARGS,
    )
