"""Ordered ingestion stages; separate worker processes handle documents in parallel."""

import logging
from pathlib import Path
from threading import Event, Thread
from uuid import UUID

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from core.config import get_settings
from db.pool import pool
from services.models import embeddings
from services.storage import restore_original_to_local, store_original
from workers.celery_app import celery_app

logger = logging.getLogger(__name__)


def progress(job_id, stage, percent, attempt):
    with pool().connection() as connection:
        connection.execute(
            "UPDATE jobs SET stage=%s,progress=%s,heartbeat_at=now(),updated_at=now() "
            "WHERE id=%s AND attempts=%s AND state='running'",
            (stage, percent, job_id, attempt),
        )


def heartbeat(job_id, attempt, stop):
    while not stop.wait(20):
        try:
            with pool().connection() as connection:
                connection.execute(
                    "UPDATE jobs SET heartbeat_at=now() WHERE id=%s AND attempts=%s AND state='running'",
                    (job_id, attempt),
                )
        except Exception:
            logger.exception("Heartbeat failed for job %s", job_id)


@celery_app.task(name="rag.ingest")
def ingest(job_id):
    job_id = UUID(job_id)
    # Hold a session advisory lock for the whole run, without a long transaction.
    # Duplicate broker deliveries cannot process this job concurrently.
    with psycopg.connect(get_settings().database_url, autocommit=True, row_factory=dict_row) as guard:
        locked = guard.execute(
            "SELECT pg_try_advisory_lock(hashtextextended(%s,0)) AS acquired", (str(job_id),)
        ).fetchone()["acquired"]
        if not locked:
            return
        with pool().connection() as connection:
            job = connection.execute(
                "UPDATE jobs SET state='running', attempts=attempts+1,heartbeat_at=now(),"
                "updated_at=now(),error=NULL WHERE id=%s AND state='queued' AND available_at<=now() "
                "RETURNING *",
                (job_id,),
            ).fetchone()
            if not job:
                return
            document = connection.execute(
                "SELECT * FROM documents WHERE id=%s", (job["document_id"],)
            ).fetchone()

        stop = Event()
        monitor = Thread(target=heartbeat, args=(job_id, job["attempts"], stop), daemon=True)
        monitor.start()
        try:
            run_ingestion(job, document)
        except Exception as exc:
            logger.exception("Ingestion failed for job %s", job_id)
            with pool().connection() as connection:
                state = "failed" if job["attempts"] >= 3 else "queued"
                connection.execute(
                    "UPDATE jobs SET state=%s,error=%s,available_at=now()+interval '30 seconds',"
                    "dispatched_at=NULL,updated_at=now() WHERE id=%s AND attempts=%s AND state='running'",
                    (state, f"{type(exc).__name__}: ingestion failed; see worker logs", job_id, job["attempts"]),
                )
                if state == "failed":
                    connection.execute("UPDATE documents SET state='failed' WHERE id=%s", (document["id"],))
        finally:
            stop.set()
            monitor.join(timeout=15)


def run_ingestion(job, document):
    from langchain_core.documents import Document
    from rag_pipeline.DataLoading import load_local_file
    from rag_pipeline.Indexing import EMBEDDING_MODEL_NAME, chunk_documents, load_transcript_documents

    job_id = job["id"]
    options = document["options"]

    def report(stage, percent):
        progress(job_id, stage, percent, job["attempts"])

    if not document or document.get("deleted_at") is not None:
        logger.info("Skipping missing/trashed document for job %s", job_id)
        with pool().connection() as connection:
            connection.execute(
                "UPDATE jobs SET state='failed', error='Document moved to trash', updated_at=now() "
                "WHERE id=%s AND state='running'",
                (job_id,),
            )
        return

    report("storing", 5)
    local_staged_to_cleanup: Path | None = None
    if document["source_type"] == "file":
        path = Path(document["source_ref"])
        if not document["cloud_public_id"]:
            public_id = store_original(path, document["id"], owner_id=document.get("owner_id"))
            with pool().connection() as connection:
                connection.execute(
                    "UPDATE documents SET cloud_public_id=%s WHERE id=%s",
                    (public_id, document["id"]),
                )
            if public_id and get_settings().storage_backend == "cloudinary":
                local_staged_to_cleanup = path
        elif not path.is_file():
            # Resume directly from Cloudinary without asking the user to re-upload.
            logger.info("Restoring original %s from Cloudinary for job %s", document["cloud_public_id"], job_id)
            restore_original_to_local(document["cloud_public_id"], path)
            local_staged_to_cleanup = path
        elif get_settings().storage_backend == "cloudinary":
            local_staged_to_cleanup = path
        report("parsing", 10)
        try:
            docs = load_local_file(path, process_images=options["process_images"])
        finally:
            if local_staged_to_cleanup is not None:
                local_staged_to_cleanup.unlink(missing_ok=True)
    else:
        report("transcript", 10)
        docs = load_transcript_documents(document["source_ref"])
    if not docs:
        raise ValueError("No readable content; image files require process_images=true")
    # Remove container paths from API-visible metadata and provide source identity.
    for doc in docs:
        doc.metadata.update(source=document["name"], document_id=str(document["id"]))
    report("chunking", 35)
    chunks = chunk_documents(docs, options["chunk_size"], options["chunk_overlap"])
    if not chunks:
        raise ValueError("No chunks extracted")
    model = embeddings()
    rows = []
    for offset in range(0, len(chunks), 32):
        batch = chunks[offset:offset + 32]
        # Lightweight contextual embedding prefix (keeps stored `content` clean for citations).
        embed_inputs = []
        for chunk in batch:
            meta = chunk.metadata or {}
            ctx_parts = [str(meta.get("source") or "").strip()]
            for key in ("section", "subsection", "topic"):
                val = str(meta.get(key) or "").strip()
                if val:
                    ctx_parts.append(val)
            prefix = " | ".join(p for p in ctx_parts if p)
            embed_inputs.append(f"[{prefix}]\n{chunk.page_content}" if prefix else chunk.page_content)
        vectors = model.embed_documents(embed_inputs)
        for ordinal, chunk, vector in zip(range(offset, offset + len(batch)), batch, vectors, strict=True):
            if len(vector) != 384:
                raise ValueError("Embedding dimension differs from database schema")
            rows.append((
                document["id"],
                ordinal,
                chunk.page_content,
                Jsonb(chunk.metadata),
                str(vector),
                EMBEDDING_MODEL_NAME,
            ))
        report("embedding", 40 + int(50 * (offset + len(batch)) / len(chunks)))
    # Publish all chunks and readiness together; queries never see half an index.
    with pool().connection() as connection:
        current = connection.execute(
            "SELECT j.state, j.attempts, d.deleted_at FROM jobs j JOIN documents d ON d.id=j.document_id "
            "WHERE j.id=%s FOR UPDATE OF j",
            (job_id,),
        ).fetchone()
        if current["state"] != "running" or current["attempts"] != job["attempts"]:
            raise RuntimeError("Job ownership changed; discarding stale result")
        if current["deleted_at"] is not None:
            logger.info("Document %s trashed mid-run; discarding chunks", document["id"])
            connection.execute("UPDATE jobs SET state='failed', error='Document moved to trash', updated_at=now() WHERE id=%s", (job_id,))
            return
        connection.execute("DELETE FROM chunks WHERE document_id=%s", (document["id"],))
        with connection.cursor() as cursor:
            cursor.executemany(
                "INSERT INTO chunks(document_id,ordinal,content,metadata,embedding,embedding_model) "
                "VALUES (%s,%s,%s,%s,%s::vector,%s)",
                rows,
            )
        connection.execute("UPDATE documents SET state='ready',chunk_count=%s WHERE id=%s", (len(chunks), document["id"]))
        connection.execute("UPDATE jobs SET state='succeeded',stage='complete',progress=100,updated_at=now() WHERE id=%s", (job_id,))
