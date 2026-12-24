"""One connection pool per process, opened lazily after worker processes fork."""

from functools import lru_cache

from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

from core.config import get_settings


@lru_cache(maxsize=1)
def pool():
    settings = get_settings()
    return ConnectionPool(
        settings.database_url,
        min_size=settings.db_pool_min_size,
        max_size=settings.db_pool_max_size,
        timeout=10,
        kwargs={"row_factory": dict_row, "connect_timeout": 10},
    )
