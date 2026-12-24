"""Recover stale jobs and repeatedly deliver durable jobs to the broker."""

import logging
import time

from db.pool import pool
from workers.celery_app import celery_app

logger = logging.getLogger(__name__)


def dispatch_once():
    with pool().connection() as connection:
        connection.execute(
            "UPDATE jobs SET state=CASE WHEN attempts>=3 THEN 'failed' ELSE 'queued' END, "
            "error='Worker heartbeat expired', available_at=now(), dispatched_at=NULL, updated_at=now() "
            "WHERE state='running' AND heartbeat_at < now()-interval '5 minutes'"
        )
        connection.execute(
            "UPDATE documents d SET state='failed' FROM jobs j "
            "WHERE j.document_id=d.id AND j.state='failed' AND d.state='pending'"
        )
        jobs = connection.execute(
            "SELECT j.id FROM jobs j JOIN documents d ON d.id = j.document_id "
            "WHERE j.state='queued' AND j.available_at<=now() AND d.deleted_at IS NULL "
            "AND (j.dispatched_at IS NULL OR j.dispatched_at<now()-interval '60 seconds') "
            "ORDER BY j.created_at LIMIT 20 FOR UPDATE OF j SKIP LOCKED"
        ).fetchall()
        for job in jobs:
            # If publishing or the commit fails, a later pass can safely redeliver.
            celery_app.send_task("rag.ingest", args=[str(job["id"])], retry=False)
            connection.execute("UPDATE jobs SET dispatched_at=now() WHERE id=%s", (job["id"],))


def main():
    logging.basicConfig(level=logging.INFO)
    while True:
        try:
            dispatch_once()
        except Exception:
            logger.exception("Dispatch failed; durable jobs will be retried")
        time.sleep(5)


if __name__ == "__main__":
    main()
