"""Ordered ingestion stages; separate worker processes handle documents in parallel."""

import logging
from pathlib import Path
from threading import Event, Thread
from time import monotonic
from uuid import UUID, uuid4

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
from services.storage import delete_asset_storage, delete_original, restore_original_to_local, store_asset_bytes, store_original
from workers.celery_app import celery_app

logger = logging.getLogger(__name__)


def _safe_unlink(path: Path | str | None) -> None:
    """Remove a temp file without aborting ingestion if Windows still holds a handle."""
    if not path:
        return
    try:
        target = Path(path).resolve()
        if target.is_relative_to(get_settings().storage_dir.resolve()):
            Path(path).unlink(missing_ok=True)
    except OSError as exc:
        logger.warning("Could not delete temp file %s (%s); will remain for later cleanup", path, type(exc).__name__)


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
                    _safe_unlink(document["source_ref"])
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
                        _safe_unlink(document["source_ref"])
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
            if document:
                from services.fetch_cache import fetch_cache
                owner = document["owner_id"]
                fetch_cache.invalidate_many([("documents", owner), ("jobs", owner)])


def run_ingestion(job, document):
    from langchain_core.documents import Document
    from rag_pipeline.DataLoading import load_local_file, load_pdf_single_pass
    from rag_pipeline.Indexing import (
        EMBEDDING_MODEL_NAME,
        chunk_documents,
        load_transcript_documents,
        split_document_for_embedding,
    )

    job_id = job["id"]
    def report(stage, percent, **detail):
        progress(job_id, stage, percent, job["attempts"], **detail)

    if not document or document.get("deleted_at") is not None or document.get("lifecycle_state") in {"tombstoned", "quarantined"}:
        logger.info("Skipping missing/trashed/quarantined document for job %s", job_id)
        if document and document.get("source_type") == "file" and document.get("source_ref"):
            if (document.get("storage_mode") or "single") == "rag_only":
                _safe_unlink(document["source_ref"])
        with pool().connection() as connection:
            connection.execute(
                "UPDATE jobs SET state='failed', error='Document moved to trash or quarantined', updated_at=now() "
                "WHERE id=%s AND state='running'",
                (job_id,),
            )
        return

    options = document["options"]
    extract_assets_enabled = bool(options.get("process_images", False)) and document["source_type"] == "file"
    extracted_assets = []
    seen_asset_shas: set[str] = set()

    def _safe_extract_assets(file_path: Path, *, page_offset: int = 0) -> None:
        if not extract_assets_enabled or len(extracted_assets) >= settings.max_assets_per_document:
            return
        try:
            from services.asset_extractor import extract_document_assets

            remaining = max(0, settings.max_assets_per_document - len(extracted_assets))
            if remaining <= 0:
                return
            found = extract_document_assets(
                file_path,
                min_dimension_px=settings.min_asset_dimension_px,
                max_assets=remaining,
                max_asset_bytes=settings.max_asset_bytes,
                page_offset=page_offset,
            )
            for item in found:
                if item.sha256 in seen_asset_shas:
                    continue
                seen_asset_shas.add(item.sha256)
                item.asset_index = len(extracted_assets)
                extracted_assets.append(item)
                if len(extracted_assets) >= settings.max_assets_per_document:
                    break
        except Exception as exc:
            logger.warning(
                "Asset extraction degraded gracefully for document %s (%s): %s",
                document["id"],
                file_path.name,
                type(exc).__name__,
            )

    def load_tracked_file(path, start=10, end=32, *, page_offset: int = 0):
        last_report = 0.0
        def parsing_progress(message, fraction, **counts):
            nonlocal last_report
            now = monotonic()
            if 0 < fraction < 1 and now - last_report < 2:
                return
            report("parsing", start + int((end - start) * fraction), message=message, **counts)
            last_report = now

        # PDFs run single-pass Docling (text + tables + headings + visual crops) to avoid
        # running two heavy CPU layout stacks back-to-back.
        if Path(path).suffix.lower() == ".pdf":
            remaining_assets = max(0, settings.max_assets_per_document - len(extracted_assets))
            parsed_docs, found_assets = load_pdf_single_pass(
                path,
                extract_assets=(extract_assets_enabled and remaining_assets > 0),
                min_dimension_px=settings.min_asset_dimension_px,
                max_assets=remaining_assets,
                max_asset_bytes=settings.max_asset_bytes,
                page_offset=page_offset,
                on_progress=parsing_progress,
            )
            for item in found_assets:
                if item.sha256 in seen_asset_shas:
                    continue
                seen_asset_shas.add(item.sha256)
                item.asset_index = len(extracted_assets)
                extracted_assets.append(item)
                if len(extracted_assets) >= settings.max_assets_per_document:
                    break
            return parsed_docs

        # Text parsing uses existing flow; skip duplicate SmolVLM description pass because
        # `services.asset_describer` handles all extracted visuals uniformly with fallbacks.
        parsed_docs = load_local_file(path, process_images=False, on_progress=parsing_progress)
        _safe_extract_assets(path, page_offset=page_offset)
        return parsed_docs

    report("storing", 5, message="Validating and storing the original document")
    local_staged_to_cleanup: Path | None = None
    rag_only_cleanup_after_publish: Path | None = None
    temp_part_paths: list[Path] = []
    settings = get_settings()
    storage_mode = document.get("storage_mode") or "single"
    existing_parts = list(document.get("storage_parts") or [])

    if document["source_type"] == "file":
        path = Path(document["source_ref"]).resolve()
        if not path.is_relative_to(settings.storage_dir.resolve()):
            raise IngestionPolicyError("Invalid staged document path")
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
                        validate_file_before_parse(part_path)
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
                        _safe_unlink(path)
                        parts_meta = [
                            {**meta, "path": raw["path"]}
                            for meta, raw in zip(uploaded_parts, raw_parts, strict=True)
                        ]

                if parts_meta:
                    report("parsing", 10)
                    docs = []
                    total_parts = len(parts_meta)
                    for idx, part in enumerate(parts_meta):
                        p_start = int(part.get("page_start") or 1)
                        p_end = int(part.get("page_end") or p_start)
                        part_docs = load_tracked_file(
                            part["path"],
                            10 + int(22 * idx / total_parts),
                            10 + int(22 * (idx + 1) / total_parts),
                            page_offset=max(0, p_start - 1),
                        )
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
                    _safe_unlink(tp)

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
                validate_file_before_parse(path)
                local_staged_to_cleanup = path
            elif settings.storage_backend == "cloudinary":
                local_staged_to_cleanup = path
            report("parsing", 10)
            try:
                docs = load_tracked_file(path)
            finally:
                if local_staged_to_cleanup is not None:
                    _safe_unlink(local_staged_to_cleanup)
    else:
        report("transcript", 10)
        docs = load_transcript_documents(document["source_ref"])
    if not docs and not extracted_assets:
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
            _safe_unlink(rag_only_cleanup_after_publish)
        return

    # Describe & store extracted visual assets independently so asset errors never break text indexing.
    asset_rows: list[tuple] = []
    uploaded_asset_keys: list[dict] = []
    asset_docs: list[Document] = []
    tenant_id = document.get("tenant_id") or document.get("owner_id")
    content_version = int(document.get("content_version") or 1)
    policy_version = int(document.get("policy_version") or 1)
    doc_classification = assigned_class.db_value()

    if extracted_assets:
        try:
            from services.asset_describer import describe_assets, format_asset_chunk_text

            report(
                "describing_assets",
                34,
                message=f"Analyzing {len(extracted_assets)} extracted visual(s)",
                completed=0,
                total=len(extracted_assets),
                unit="images",
            )
            descriptions = describe_assets(
                extracted_assets,
                document_name=document["name"],
                backend=settings.asset_vision_backend,
                enable_local_vlm_fallback=settings.asset_enable_local_vlm_fallback,
                on_progress=lambda done, tot: report(
                    "describing_assets",
                    34,
                    message=f"Analyzing {tot} extracted visual(s)",
                    completed=done,
                    total=tot,
                    unit="images",
                ),
            )

            # Screen OCR/description text BEFORE embedding or storing assets (F06).
            asset_screening_texts = [
                f"{d.title}\n{d.description}\n{d.visible_text}"
                for d in descriptions
                if d.title or d.description or d.visible_text
            ]
            if asset_screening_texts:
                asset_screen = screen_extracted_text(
                    asset_screening_texts,
                    assigned_classification=assigned_class,
                )
                if asset_screen.verdict == "quarantined":
                    logger.warning(
                        "Quarantined document %s due to extracted image content findings=%s",
                        document["id"],
                        ",".join(asset_screen.findings),
                    )
                    with pool().connection() as connection:
                        connection.execute(
                            "UPDATE documents SET state='failed', lifecycle_state='quarantined', "
                            "screening_status='quarantined', screening_findings=%s, quarantine_reason=%s, "
                            "retrieval_enabled=false, public_approved=false, classification=%s WHERE id=%s",
                            (
                                Jsonb(list(asset_screen.findings)),
                                asset_screen.quarantine_reason,
                                asset_screen.suggested_classification.db_value(),
                                document["id"],
                            ),
                        )
                        connection.execute(
                            "UPDATE jobs SET state='failed', error=%s, updated_at=now() WHERE id=%s AND state='running'",
                            (asset_screen.quarantine_reason, job_id),
                        )
                    if rag_only_cleanup_after_publish is not None:
                        _safe_unlink(rag_only_cleanup_after_publish)
                    return

            for asset, desc in zip(extracted_assets, descriptions, strict=True):
                asset_id = uuid4()
                storage_backend = settings.storage_backend
                storage_key = ""
                storage_status = "stored"
                try:
                    storage_backend, storage_key = store_asset_bytes(
                        asset.data,
                        document["id"],
                        asset_id,
                        owner_id=document.get("owner_id"),
                        mime_type=asset.mime_type,
                    )
                    if storage_key:
                        uploaded_asset_keys.append(
                            {"storage_backend": storage_backend, "storage_key": storage_key}
                        )
                except Exception as exc:
                    storage_status = "failed"
                    logger.warning(
                        "Asset upload failed for %s/%s: %s",
                        document["id"],
                        asset_id,
                        type(exc).__name__,
                    )

                is_retrievable = (not desc.is_decorative) and storage_status == "stored"
                asset_rows.append((
                    asset_id,
                    document["id"],
                    tenant_id,
                    document.get("owner_id"),
                    asset.asset_index,
                    desc.asset_type,
                    desc.title,
                    desc.description,
                    desc.visible_text,
                    Jsonb(list(desc.search_tags)),
                    asset.mime_type,
                    asset.width,
                    asset.height,
                    asset.byte_size,
                    asset.sha256,
                    asset.dhash,
                    asset.page,
                    Jsonb(list(asset.occurrences or [])),
                    asset.section,
                    asset.source_extractor,
                    storage_backend,
                    storage_key,
                    desc.description_status,
                    storage_status,
                    is_retrievable,
                    doc_classification,
                    policy_version,
                ))

                if is_retrievable:
                    pages = sorted({
                        int(o["page"])
                        for o in (asset.occurrences or [])
                        if isinstance(o, dict) and o.get("page") is not None
                    })
                    meta = {
                        "source": document["name"],
                        "document_id": str(document["id"]),
                        "content_type": "image_asset",
                        "asset_id": str(asset_id),
                        "asset_type": desc.asset_type,
                        "title": desc.title,
                        "format": Path(document["name"]).suffix.lower(),
                    }
                    if asset.page is not None:
                        meta["page"] = asset.page
                    if pages:
                        meta["pages"] = pages
                    if asset.section:
                        meta["section"] = asset.section
                    asset_docs.append(Document(page_content=format_asset_chunk_text(asset, desc), metadata=meta))
        except Exception as exc:
            logger.exception("Asset pipeline degraded for document %s: %s", document["id"], type(exc).__name__)

    report("chunking", 35, message="Loading tokenizer and splitting text into searchable chunks")
    chunks = chunk_documents(docs, options["chunk_size"], options["chunk_overlap"]) if docs else []

    # Layer 1: Auto-extract per-document acronyms, aliases, and implicit definitions (zero word lists).
    if settings.auto_glossary_enabled and chunks:
        try:
            from services.glossary_extractor import build_glossary_documents

            glossary_docs = build_glossary_documents(
                chunks,
                document_name=document["name"],
                document_id=str(document["id"]),
                max_entries=settings.auto_glossary_max_entries,
                use_llm=settings.auto_glossary_use_llm,
            )
            for gd in glossary_docs:
                chunks.extend(
                    split_document_for_embedding(
                        gd,
                        chunk_size=options["chunk_size"],
                        chunk_overlap=options["chunk_overlap"],
                    )
                )
        except Exception as exc:
            logger.warning(
                "Auto-glossary step degraded gracefully for document %s (%s)",
                document["id"],
                type(exc).__name__,
            )

    # Backfill page -> (section, subsection) onto visual assets and split oversized descriptions
    # so image chunks receive weight-A search_tsv hits and never truncate past the embedder limit.
    if asset_docs and chunks:
        page_sections: dict[int, tuple[str, str]] = {}
        for ch in chunks:
            ch_meta = ch.metadata or {}
            pg = ch_meta.get("page")
            sec = str(ch_meta.get("section") or "").strip()
            sub = str(ch_meta.get("subsection") or "").strip()
            if pg is not None and sec:
                try:
                    page_sections.setdefault(int(pg), (sec, sub))
                except (TypeError, ValueError):
                    pass

        def _nearest_section(page_val) -> tuple[str, str]:
            if page_val is None or not page_sections:
                return "", ""
            try:
                p = int(page_val)
            except (TypeError, ValueError):
                return "", ""
            if p in page_sections:
                return page_sections[p]
            prior = [k for k in page_sections if k <= p]
            return page_sections[max(prior)] if prior else ("", "")

        for ad in asset_docs:
            if not ad.metadata.get("section"):
                sec, sub = _nearest_section(ad.metadata.get("page"))
                if sec:
                    ad.metadata["section"] = sec
                if sub:
                    ad.metadata["subsection"] = sub

        # Also update `document_assets.section` tuples (index 18 in `asset_rows`).
        updated_asset_rows = []
        for row_t in asset_rows:
            if not row_t[18]:
                sec, sub = _nearest_section(row_t[16])
                label = f"{sec} > {sub}" if (sec and sub) else sec
                if label:
                    row_t = row_t[:18] + (label[:160],) + row_t[19:]
            updated_asset_rows.append(row_t)
        asset_rows = updated_asset_rows

    for ad in asset_docs:
        chunks.extend(split_document_for_embedding(ad, chunk_size=options["chunk_size"], chunk_overlap=options["chunk_overlap"]))
    if not chunks:
        raise ValueError("No chunks extracted")
    enforce_chunk_ceiling(chunks)
    report("embedding", 40, message="Loading embedding model (first use may download model weights)", completed=0, total=len(chunks), unit="chunks")
    model = embeddings()
    rows = []
    expected_dim = settings.embedding_dim
    report("embedding", 40, message="Creating searchable vectors", completed=0, total=len(chunks), unit="chunks")
    for offset, batch, vectors in embed_batches(chunks, model):
        for ordinal, chunk, vector in zip(range(offset, offset + len(batch)), batch, vectors, strict=True):
            if len(vector) != expected_dim:
                raise ValueError(f"Embedding dimension {len(vector)} differs from configured schema ({expected_dim})")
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
        # Lock document BEFORE job to match soft-delete / bulk-delete lock order and avoid deadlocks.
        doc_row = connection.execute(
            "SELECT deleted_at, lifecycle_state FROM documents WHERE id=%s FOR UPDATE",
            (document["id"],),
        ).fetchone()
        current = connection.execute(
            "SELECT state, attempts FROM jobs WHERE id=%s FOR UPDATE",
            (job_id,),
        ).fetchone()
        if not current or current["state"] != "running" or current["attempts"] != job["attempts"]:
            raise RuntimeError("Job ownership changed; discarding stale result")
        if not doc_row or doc_row["deleted_at"] is not None or doc_row.get("lifecycle_state") in {"tombstoned", "quarantined"}:
            logger.info("Document %s trashed/quarantined mid-run; discarding chunks and assets", document["id"])
            connection.execute("UPDATE jobs SET state='failed', error='Document moved to trash or quarantined', updated_at=now() WHERE id=%s", (job_id,))
            if uploaded_asset_keys:
                delete_asset_storage(uploaded_asset_keys, document_id=document["id"])
            if rag_only_cleanup_after_publish is not None:
                _safe_unlink(rag_only_cleanup_after_publish)
            return
        connection.execute("DELETE FROM chunks WHERE document_id=%s", (document["id"],))
        connection.execute("DELETE FROM document_assets WHERE document_id=%s", (document["id"],))
        with connection.cursor() as cursor:
            if asset_rows:
                cursor.executemany(
                    "INSERT INTO document_assets("
                    "id,document_id,tenant_id,owner_id,asset_index,asset_type,title,description,visible_text,"
                    "search_tags,mime_type,width,height,byte_size,sha256,dhash,page,occurrences,section,"
                    "source_extractor,storage_backend,storage_key,description_status,storage_status,"
                    "is_retrievable,classification,policy_version"
                    ") VALUES ("
                    "%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s"
                    ")",
                    asset_rows,
                )
            cursor.executemany(
                "INSERT INTO chunks("
                "document_id,ordinal,content,metadata,embedding,embedding_model,"
                "tenant_id,classification,content_version,policy_version"
                ") VALUES (%s,%s,%s,%s,%s::vector,%s,%s,%s,%s,%s)",
                rows,
            )
        needs_enrichment = (
            settings.asset_vision_backend == "gemini"
            and any(r[23] == "stored" and r[22] in {"metadata_only", "ocr_only"} for r in asset_rows)
        )
        enrichment_state = (
            "pending" if needs_enrichment else ("ready" if asset_rows else "none")
        )
        connection.execute(
            "UPDATE documents SET state='ready',chunk_count=%s,screening_status='passed',screening_findings='[]'::jsonb,"
            "asset_enrichment_state=%s,asset_enrichment_attempts=0,asset_enrichment_error=NULL,"
            "asset_enrichment_dispatched_at=NULL,asset_enrichment_available_at=now() "
            "WHERE id=%s",
            (len(chunks), enrichment_state, document["id"]),
        )
        connection.execute("UPDATE jobs SET state='succeeded',stage='complete',progress=100,progress_detail='{}'::jsonb,stage_started_at=now(),updated_at=now() WHERE id=%s", (job_id,))
    if rag_only_cleanup_after_publish is not None:
        _safe_unlink(rag_only_cleanup_after_publish)
