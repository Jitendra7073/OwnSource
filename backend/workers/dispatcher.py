"""Recover stale jobs and repeatedly deliver durable jobs to the broker."""

import logging
import time

from db.pool import pool
from workers.celery_app import celery_app

logger = logging.getLogger(__name__)


def dispatch_once():
    with pool().connection() as connection:
        stale_jobs = connection.execute(
            "SELECT id FROM jobs "
            "WHERE state='running' AND heartbeat_at < now()-interval '5 minutes'"
            " ORDER BY heartbeat_at FOR UPDATE SKIP LOCKED"
        ).fetchall()
        for job in stale_jobs:
            # Parsing can delay heartbeats. Only recover a job after its worker's
            # session lock is gone. A transaction lock is released on commit or
            # rollback, so pooled dispatcher connections cannot leak job locks.
            acquired = connection.execute(
                "SELECT pg_try_advisory_xact_lock(hashtextextended(%s,0)) AS acquired",
                (str(job["id"]),),
            ).fetchone()["acquired"]
            if not acquired:
                continue
            connection.execute(
                "UPDATE jobs SET state=CASE WHEN attempts>=3 THEN 'failed' ELSE 'queued' END, "
                "error='Worker heartbeat expired', available_at=now(), dispatched_at=NULL, updated_at=now() "
                "WHERE id=%s AND state='running' AND heartbeat_at < now()-interval '5 minutes'",
                (job["id"],),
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
            connection.execute("UPDATE jobs SET dispatched_at=now() WHERE id=%s", (job["id"],))

    # Unconsumed claims become eligible again after 60 seconds.
    for job in jobs:
        celery_app.send_task("rag.ingest", args=[str(job["id"])], retry=False, expires=120)


def dispatch_enrichment_once():
    """Recover stale enrichment leases and deliver pending documents to the isolated `enrich` queue."""
    with pool().connection() as connection:
        stale_docs = connection.execute(
            "SELECT id FROM documents "
            "WHERE asset_enrichment_state='running' AND asset_enrichment_heartbeat_at < now()-interval '5 minutes' "
            "ORDER BY asset_enrichment_heartbeat_at FOR UPDATE SKIP LOCKED"
        ).fetchall()
        for row in stale_docs:
            acquired = connection.execute(
                "SELECT pg_try_advisory_xact_lock(hashtextextended(%s, 0)) AS acquired",
                (f"enrich:{row['id']}",),
            ).fetchone()["acquired"]
            if not acquired:
                continue
            connection.execute(
                "UPDATE documents SET "
                "asset_enrichment_state=CASE WHEN asset_enrichment_attempts>=3 THEN 'failed' ELSE 'pending' END, "
                "asset_enrichment_error='Enrichment worker heartbeat expired', "
                "asset_enrichment_available_at=now(), asset_enrichment_dispatched_at=NULL "
                "WHERE id=%s AND asset_enrichment_state='running' AND asset_enrichment_heartbeat_at < now()-interval '5 minutes'",
                (row["id"],),
            )

        due_docs = connection.execute(
            "SELECT id FROM documents "
            "WHERE asset_enrichment_state='pending' AND deleted_at IS NULL AND lifecycle_state='active' "
            "AND asset_enrichment_available_at<=now() "
            "AND (asset_enrichment_dispatched_at IS NULL OR asset_enrichment_dispatched_at<now()-interval '60 seconds') "
            "ORDER BY created_at LIMIT 20 FOR UPDATE SKIP LOCKED"
        ).fetchall()
        for row in due_docs:
            connection.execute(
                "UPDATE documents SET asset_enrichment_dispatched_at=now() WHERE id=%s",
                (row["id"],),
            )


    for row in due_docs:
        celery_app.send_task("rag.enrich_assets", args=[str(row["id"])], queue="enrich", retry=False, expires=120)


def main():
    from pathlib import Path
    from workers.celery_app import configure_worker_cache
    configure_worker_cache()
    from workers.bulk_deletion_worker import has_active_bulk_work, run_bulk_worker_tick
    from workers.deletion_worker import process_due_deletion_jobs

    logging.basicConfig(level=logging.INFO)
    tick = 0
    while True:
        try:
            dispatch_once()
        except Exception:
            logger.exception("Dispatch failed; durable jobs will be retried")

        try:
            dispatch_enrichment_once()
        except Exception:
            logger.exception("Asset enrichment dispatch failed; pending documents will be retried")

        bulk_busy = False
        try:
            bulk_res = run_bulk_worker_tick(max_batches=3)
            bulk_busy = bulk_res.get("batches_run", 0) > 0 or has_active_bulk_work()
        except Exception:
            logger.exception("Bulk deletion worker tick failed; operations remain durable")

        # Periodically retry durable storage cleanup manifests (F07) even when no bulk op is active.
        if tick % 6 == 0:
            try:
                process_due_deletion_jobs(limit=10)
            except Exception:
                logger.exception("Deletion cleanup pass failed; manifests remain pending")
        if tick % 100 == 0:
            try:
                with pool().connection() as connection:
                    connection.execute(
                        "DELETE FROM revoked_sessions WHERE expires_at <= now() AND digest IN "
                        "(SELECT digest FROM revoked_sessions WHERE expires_at <= now() "
                        "ORDER BY expires_at LIMIT 1000)"
                    )
            except Exception:
                logger.exception("Expired session cleanup failed")
        Path("/tmp/dispatcher.heartbeat").touch()
        tick += 1
        time.sleep(0.5 if bulk_busy else 3.0)


if __name__ == "__main__":
    main()
