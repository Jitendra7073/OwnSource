"""One connection pool per process, opened lazily after worker processes fork."""

from functools import lru_cache
import os

from psycopg.conninfo import conninfo_to_dict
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
    "options": "-c statement_timeout=15000 -c lock_timeout=5000 -c idle_in_transaction_session_timeout=60000",
}


def _configure_connection(conn) -> None:
    conn.execute("SET hnsw.ef_search = 100")
    conn.execute("SET hnsw.iterative_scan = relaxed_order")
    conn.execute("SET pg_trgm.word_similarity_threshold = 0.5")
    conn.commit()


@lru_cache(maxsize=1)
def pool():
    settings = get_settings()
    if settings.embedding_dim != 384:
        raise ValueError("EMBEDDING_DIM must match chunks.embedding vector(384)")
    transaction_pool = conninfo_to_dict(settings.database_url).get("port") == "6543"
    if transaction_pool and os.getenv("SERVICE_ROLE") != "api":
        raise ValueError("Transaction pooling requires SERVICE_ROLE=api. Workers need session locks.")
    return ConnectionPool(
        settings.database_url,
        open=True,
        min_size=settings.db_pool_min_size,
        max_size=settings.db_pool_max_size,
        timeout=10,
        check=ConnectionPool.check_connection,
        max_idle=300,
        max_lifetime=1800,
        configure=None if transaction_pool else _configure_connection,
        kwargs={**CONNECTION_KWARGS, "prepare_threshold": None} if transaction_pool else CONNECTION_KWARGS,
    )
