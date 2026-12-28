"""Ordered ingestion stages; separate worker processes handle documents in parallel."""

import logging
from pathlib import Path
from threading import Event, Thread
from time import monotonic
from uuid import UUID

import psycopg
from psycopg.types.json import Jsonb

from core.config import get_settings
from core.ingestion_guard import (
    IngestionPolicyError,
    compute_sha256,
    enforce_chunk_ceiling,
    screen_extracted_text,
    strip_untrusted_security_metadata,
    validate_file_before_parse,
)
from core.policy import Classification
from db.pool import CONNECTION_KWARGS, pool
from services.models import embeddings
from services.embedding_batches import embed_batches
from services.storage import delete_original, restore_original_to_local, store_original
from workers.celery_app import celery_app

logger = logging.getLogger(__name__)


def _clean_chunk_metadata(metadata: dict | None) -> dict:
    """Drop None, blank strings, internal temp filename, and 'undefined'/'null' placeholders."""
    cleaned: dict = {}
    for k, v in (metadata or {}).items():
        if k in {"filename", "unstructured_element", "orig_elements", "coordinates"}:
            # Avoid storing internal server UUID filenames or bulky staging payloads in JSONB.
            continue
        if v is None:
            continue
        if isinstance(v, str):
            s = v.strip()
            if not s or s.lower() in {"null", "undefined", "none"}:
                continue
            cleaned[k] = s
        else:
            cleaned[k] = v
    return cleaned


def progress(job_id, stage, percent, attempt, **detail):
    with pool().connection() as connection:
        connection.execute(
            "UPDATE jobs SET stage_started_at=CASE WHEN stage IS DISTINCT FROM %s "
            "THEN now() ELSE COALESCE(stage_started_at,now()) END, "
            "stage=%s,progress=%s,progress_detail=%s,heartbeat_at=now(),updated_at=now() "
            "WHERE id=%s AND attempts=%s AND state='running'",
            (stage, stage, percent, Jsonb(detail), job_id, attempt),
        )


def heartbeat(job_id, attempt, stop, guard):
    # Keep the session owning the advisory lock active throughout slow parsing.
    # Never reconnect here: a new session would not own that lock.
    while not stop.wait(20):
        try:
            updated = guard.execute(
                "UPDATE jobs SET heartbeat_at=now() WHERE id=%s AND attempts=%s AND state='running'",
                (job_id, attempt),
            )
            if updated.rowcount == 0:
                return
        except Exception:
            logger.exception("Heartbeat failed for job %s; releasing worker lock for recovery", job_id)
            guard.close()
            return


@celery_app.task(name="rag.ingest")
def ingest(job_id):
    job_id = UUID(job_id)
    # Hold a session advisory lock for the whole run, without a long transaction.
    # Duplicate broker deliveries cannot process this job concurrently.
    with psycopg.connect(get_settings().database_url, autocommit=True, **CONNECTION_KWARGS) as guard:
        locked = guard.execute(
            "SELECT pg_try_advisory_lock(hashtextextended(%s,0)) AS acquired", (str(job_id),)
        ).fetchone()["acquired"]
        if not locked:
            return
        with pool().connection() as connection:
            job = connection.execute(
                "UPDATE jobs SET state='running', attempts=attempts+1,heartbeat_at=now(),"
                "updated_at=now(),error=NULL,stage='starting',progress=1,progress_detail='{}'::jsonb,"
                "stage_started_at=now() WHERE id=%s AND state='queued' AND available_at<=now() "
                "RETURNING *",
                (job_id,),
            ).fetchone()
            if not job:
                return
            document = connection.execute(
                "SELECT * FROM documents WHERE id=%s", (job["document_id"],)
            ).fetchone()

        stop = Event()
        monitor = Thread(target=heartbeat, args=(job_id, job["attempts"], stop, guard), daemon=True)
        monitor.start()
        try:
            run_ingestion(job, document)
        except Exception as exc:
            logger.exception("Ingestion failed for job %s", job_id)
            exc_name = type(exc).__name__
            exc_msg = str(exc)
            low_msg = exc_msg.lower()
            is_policy_err = isinstance(exc, IngestionPolicyError)
            is_permanent_upload_err = exc_name == "BadRequest" and "cloudinary" in type(exc).__module__.lower()
            if is_policy_err or is_permanent_upload_err or "file size too large" in low_msg:
                if is_policy_err:
                    friendly_error = f"File rejected by security policy: {exc_msg}"[:400]
                elif "file size too large" in low_msg:
                    limit_mb = get_settings().max_upload_bytes / (1024 * 1024)
                    limit_label = f"{int(limit_mb)}" if abs(limit_mb - round(limit_mb)) < 0.05 else f"{limit_mb:.1f}"
                    friendly_error = (
                        f"File is too large for cloud storage (max {limit_label} MB on the current plan). "
                        "Processing stopped — please upload a smaller file."
                    )
                else:
                    friendly_error = (
                        "Cloud storage rejected this file. Processing stopped — please check the file and try again."
                    )
                if document and document.get("source_type") == "file" and document.get("source_ref"):
                    Path(document["source_ref"]).unlink(missing_ok=True)
                with pool().connection() as connection:
                    connection.execute(
                        "UPDATE jobs SET state='failed',error=%s,dispatched_at=NULL,updated_at=now() "
                        "WHERE id=%s AND attempts=%s AND state='running'",
                        (friendly_error, job_id, job["attempts"]),
                    )
                    if document:
                        connection.execute("UPDATE documents SET state='failed' WHERE id=%s", (document["id"],))
            else:
                is_terminal = job["attempts"] >= 3
                if is_terminal and document and document.get("source_type") == "file" and document.get("source_ref"):
                    if (document.get("storage_mode") or "single") == "rag_only":
                        Path(document["source_ref"]).unlink(missing_ok=True)
                with pool().connection() as connection:
                    state = "failed" if is_terminal else "queued"
                    connection.execute(
                        "UPDATE jobs SET state=%s,error=%s,available_at=now()+interval '30 seconds',"
                        "dispatched_at=NULL,updated_at=now() WHERE id=%s AND attempts=%s AND state='running'",
                        (state, f"{exc_name}: ingestion failed; see worker logs", job_id, job["attempts"]),
                    )
                    if state == "failed" and document:
                        connection.execute("UPDATE documents SET state='failed' WHERE id=%s", (document["id"],))
        finally:
            stop.set()
            monitor.join(timeout=15)


def run_ingestion(job, document):
    from langchain_core.documents import Document
    from rag_pipeline.DataLoading import load_local_file
    from rag_pipeline.Indexing import EMBEDDING_MODEL_NAME, chunk_documents, load_transcript_documents

    job_id = job["id"]
    def report(stage, percent, **detail):
        progress(job_id, stage, percent, job["attempts"], **detail)

    if not document or document.get("deleted_at") is not None or document.get("lifecycle_state") in {"tombstoned", "quarantined"}:
        logger.info("Skipping missing/trashed/quarantined document for job %s", job_id)
        if document and document.get("source_type") == "file" and document.get("source_ref"):
            if (document.get("storage_mode") or "single") == "rag_only":
                Path(document["source_ref"]).unlink(missing_ok=True)
        with pool().connection() as connection:
            connection.execute(
                "UPDATE jobs SET state='failed', error='Document moved to trash or quarantined', updated_at=now() "
                "WHERE id=%s AND state='running'",
                (job_id,),
            )
        return

    options = document["options"]
    def load_tracked_file(path, start=10, end=32):
        last_report = 0.0
        def parsing_progress(message, fraction, **counts):
            nonlocal last_report
            now = monotonic()
            if 0 < fraction < 1 and now - last_report < 2:
                return
            report("parsing", start + int((end - start) * fraction), message=message, **counts)
            last_report = now
        return load_local_file(path, process_images=options["process_images"], on_progress=parsing_progress)

    report("storing", 5, message="Validating and storing the original document")
    local_staged_to_cleanup: Path | None = None
    rag_only_cleanup_after_publish: Path | None = None
    temp_part_paths: list[Path] = []
    settings = get_settings()
    storage_mode = document.get("storage_mode") or "single"
    existing_parts = list(document.get("storage_parts") or [])

    if document["source_type"] == "file":
        path = Path(document["source_ref"])
        if path.is_file():
            # F06: Validate file magic bytes, expansion-bomb, PDF/image ceilings BEFORE parsing or uploading.
            validate_file_before_parse(path)
            content_sha256 = compute_sha256(path)
            with pool().connection() as connection:
                connection.execute(
                    "UPDATE documents SET content_sha256=%s WHERE id=%s",
                    (content_sha256, document["id"]),
                )

        if storage_mode == "rag_only":
            # F08: Keep staged input until atomic DB publication succeeds (or terminal failure)
            # so retries after embedding/DB errors never lose the source file.
            if not path.is_file():
                raise FileNotFoundError("Staged input file is no longer available for rag_only retry")
            report("parsing", 10)
            docs = load_tracked_file(path)
            rag_only_cleanup_after_publish = path

        elif storage_mode == "split" and settings.storage_backend == "cloudinary":
            from services.pdf_split import DEFAULT_PART_TARGET_BYTES, UnsplittablePdfError, split_pdf_by_size

            parts_meta: list[dict] = []
            try:
                if existing_parts:
                    # Retry path: re-download saved parts from Cloudinary if absent locally.
                    for p in sorted(existing_parts, key=lambda x: int(x.get("part") or 0)):
                        part_num = int(p["part"])
                        part_path = path.parent / f"{document['id']}_p{part_num}.pdf"
                        if not part_path.is_file() and p.get("cloud_public_id"):
                            restore_original_to_local(p["cloud_public_id"], part_path)
                        temp_part_paths.append(part_path)
                        parts_meta.append({**p, "path": part_path})
                else:
                    # First run: split oversized PDF on page boundaries into <= 9 MiB parts.
                    target_bytes = min(DEFAULT_PART_TARGET_BYTES, max(1024 * 1024, settings.max_upload_bytes - 512 * 1024))
                    try:
                        raw_parts = split_pdf_by_size(
                            path,
                            path.parent,
                            document["id"],
                            max_part_bytes=target_bytes,
                            single_page_limit_bytes=min(int(9.5 * 1024 * 1024), settings.max_upload_bytes - 256 * 1024),
                        )
                    except UnsplittablePdfError as exc:
                        # Automatic Option B fallback when a single page > 9.5 MiB or PDF is encrypted.
                        logger.warning(
                            "Could not split PDF %s (%s); falling back to rag_only indexing",
                            document["id"],
                            exc,
                        )
                        with pool().connection() as connection:
                            connection.execute(
                                "UPDATE documents SET storage_mode='rag_only', storage_parts='[]'::jsonb, "
                                "cloud_public_id=NULL WHERE id=%s",
                                (document["id"],),
                            )
                        document["storage_mode"] = "rag_only"
                        report("parsing", 10)
                        docs = load_tracked_file(path)
                        rag_only_cleanup_after_publish = path
                    else:
                        temp_part_paths.extend(p["path"] for p in raw_parts)
                        uploaded_parts: list[dict] = []
                        try:
                            for p in raw_parts:
                                part_num = int(p["part"])
                                pid = store_original(
                                    p["path"],
                                    document["id"],
                                    owner_id=document.get("owner_id"),
                                    public_id_suffix=f"_p{part_num}",
                                )
                                uploaded_parts.append({
                                    "part": part_num,
                                    "cloud_public_id": pid,
                                    "page_start": int(p["page_start"]),
                                    "page_end": int(p["page_end"]),
                                    "bytes": int(p["bytes"]),
                                })
                        except Exception:
                            # Roll back any parts uploaded before the failure so zero orphans stay in Cloudinary.
                            if uploaded_parts:
                                delete_original(None, None, storage_parts=uploaded_parts)
                            raise

                        with pool().connection() as connection:
                            connection.execute(
                                "UPDATE documents SET storage_mode='split', storage_parts=%s, cloud_public_id=%s "
                                "WHERE id=%s",
                                (
                                    Jsonb(uploaded_parts),
                                    uploaded_parts[0]["cloud_public_id"] if uploaded_parts else None,
                                    document["id"],
                                ),
                            )
                        # Remove original oversized temp file right after parts are safely stored in Cloudinary.
                        path.unlink(missing_ok=True)
                        parts_meta = [
                            {**meta, "path": raw["path"]}
                            for meta, raw in zip(uploaded_parts, raw_parts, strict=True)
                        ]

                if parts_meta:
                    report("parsing", 10)
                    docs = []
                    total_parts = len(parts_meta)
                    for idx, part in enumerate(parts_meta):
                        part_docs = load_tracked_file(part["path"], 10 + int(22 * idx / total_parts),
                                                      10 + int(22 * (idx + 1) / total_parts))
                        p_start = int(part.get("page_start") or 1)
                        p_end = int(part.get("page_end") or p_start)
                        for d in part_docs:
                            d.metadata["part"] = int(part["part"])
                            d.metadata["page_range"] = f"{p_start}-{p_end}"
                            if d.metadata.get("page") is not None:
                                try:
                                    d.metadata["page"] = p_start - 1 + int(d.metadata["page"])
                                except (TypeError, ValueError):
                                    pass
                        docs.extend(part_docs)
                        report("parsing", 10 + int(22 * (idx + 1) / max(1, total_parts)))
            finally:
                for tp in temp_part_paths:
                    tp.unlink(missing_ok=True)

        else:
            if not document["cloud_public_id"]:
                public_id = store_original(path, document["id"], owner_id=document.get("owner_id"))
                with pool().connection() as connection:
                    connection.execute(
                        "UPDATE documents SET cloud_public_id=%s WHERE id=%s",
                        (public_id, document["id"]),
                    )
                if public_id and settings.storage_backend == "cloudinary":
                    local_staged_to_cleanup = path
            elif not path.is_file():
                # Resume directly from Cloudinary without asking the user to re-upload.
                logger.info("Restoring original %s from Cloudinary for job %s", document["cloud_public_id"], job_id)
                restore_original_to_local(document["cloud_public_id"], path)
                local_staged_to_cleanup = path
            elif settings.storage_backend == "cloudinary":
                local_staged_to_cleanup = path
            report("parsing", 10)
            try:
                docs = load_tracked_file(path)
            finally:
                if local_staged_to_cleanup is not None:
                    local_staged_to_cleanup.unlink(missing_ok=True)
    else:
        report("transcript", 10)
        docs = load_transcript_documents(document["source_ref"])
    if not docs:
        raise ValueError("No readable content; image files require process_images=true")
    # Remove container paths and any untrusted security/ACL keys from extracted metadata (F06).
    for doc in docs:
        doc.metadata = strip_untrusted_security_metadata(doc.metadata)
        doc.metadata.update(source=document["name"], document_id=str(document["id"]))

    # F06: Screen extracted text for secrets and unsupported L3/L4 regulated identifiers BEFORE embedding.
    report("screening", 33, message="Checking extracted text before indexing")
    assigned_class = Classification.parse(document.get("classification") or "L1_INTERNAL")
    screening = screen_extracted_text(
        [d.page_content for d in docs],
        assigned_classification=assigned_class,
    )
    if screening.verdict == "quarantined":
        logger.warning(
            "Quarantined document %s prior to embedding findings=%s",
            document["id"],
            ",".join(screening.findings),
        )
        with pool().connection() as connection:
            connection.execute(
                "UPDATE documents SET state='failed', lifecycle_state='quarantined', "
                "screening_status='quarantined', screening_findings=%s, quarantine_reason=%s, "
                "retrieval_enabled=false, public_approved=false, classification=%s WHERE id=%s",
                (
                    Jsonb(list(screening.findings)),
                    screening.quarantine_reason,
                    screening.suggested_classification.db_value(),
                    document["id"],
                ),
            )
            connection.execute(
                "UPDATE jobs SET state='failed', error=%s, updated_at=now() WHERE id=%s AND state='running'",
                (screening.quarantine_reason, job_id),
            )
        if rag_only_cleanup_after_publish is not None:
            rag_only_cleanup_after_publish.unlink(missing_ok=True)
        return

    report("chunking", 35, message="Loading tokenizer and splitting text into searchable chunks")
    chunks = chunk_documents(docs, options["chunk_size"], options["chunk_overlap"])
    if not chunks:
        raise ValueError("No chunks extracted")
    enforce_chunk_ceiling(chunks)
    tenant_id = document.get("tenant_id") or document.get("owner_id")
    content_version = int(document.get("content_version") or 1)
    policy_version = int(document.get("policy_version") or 1)
    doc_classification = assigned_class.db_value()
    report("embedding", 40, message="Loading embedding model (first use may download model weights)", completed=0, total=len(chunks), unit="chunks")
    model = embeddings()
    rows = []
    report("embedding", 40, message="Creating searchable vectors", completed=0, total=len(chunks), unit="chunks")
    for offset, batch, vectors in embed_batches(chunks, model):
        for ordinal, chunk, vector in zip(range(offset, offset + len(batch)), batch, vectors, strict=True):
            if len(vector) != 384:
                raise ValueError("Embedding dimension differs from database schema")
            rows.append((
                document["id"],
                ordinal,
                chunk.page_content,
                Jsonb(_clean_chunk_metadata(chunk.metadata)),
                str(vector),
                EMBEDDING_MODEL_NAME,
                tenant_id,
                doc_classification,
                content_version,
                policy_version,
            ))
        report("embedding", 40 + int(50 * (offset + len(batch)) / len(chunks)),
               message="Creating searchable vectors", completed=offset + len(batch), total=len(chunks), unit="chunks")
    # Publish all chunks and readiness together; queries never see half an index.
    report("publishing", 95, message="Saving vectors and making the document searchable", completed=len(chunks), total=len(chunks), unit="chunks")
    with pool().connection() as connection:
        current = connection.execute(
            "SELECT j.state, j.attempts, d.deleted_at, d.lifecycle_state FROM jobs j JOIN documents d ON d.id=j.document_id "
            "WHERE j.id=%s FOR UPDATE OF j",
            (job_id,),
        ).fetchone()
        if current["state"] != "running" or current["attempts"] != job["attempts"]:
            raise RuntimeError("Job ownership changed; discarding stale result")
        if current["deleted_at"] is not None or current.get("lifecycle_state") in {"tombstoned", "quarantined"}:
            logger.info("Document %s trashed/quarantined mid-run; discarding chunks", document["id"])
            connection.execute("UPDATE jobs SET state='failed', error='Document moved to trash or quarantined', updated_at=now() WHERE id=%s", (job_id,))
            if rag_only_cleanup_after_publish is not None:
                rag_only_cleanup_after_publish.unlink(missing_ok=True)
            return
        connection.execute("DELETE FROM chunks WHERE document_id=%s", (document["id"],))
        with connection.cursor() as cursor:
            cursor.executemany(
                "INSERT INTO chunks("
                "document_id,ordinal,content,metadata,embedding,embedding_model,"
                "tenant_id,classification,content_version,policy_version"
                ") VALUES (%s,%s,%s,%s,%s::vector,%s,%s,%s,%s,%s)",
                rows,
            )
        connection.execute(
            "UPDATE documents SET state='ready',chunk_count=%s,screening_status='passed',screening_findings='[]'::jsonb "
            "WHERE id=%s",
            (len(chunks), document["id"]),
        )
        connection.execute("UPDATE jobs SET state='succeeded',stage='complete',progress=100,progress_detail='{}'::jsonb,stage_started_at=now(),updated_at=now() WHERE id=%s", (job_id,))
    if rag_only_cleanup_after_publish is not None:
        rag_only_cleanup_after_publish.unlink(missing_ok=True)
