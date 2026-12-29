"""Visual asset retrieval helpers, visual-intent detection, and fresh short-lived URL signing."""

from __future__ import annotations

import logging
import re
from uuid import UUID

from core.config import get_settings
from db import repository
from services.storage import sign_asset_url

logger = logging.getLogger(__name__)

_VISUAL_INTENT_RE = re.compile(
    r"\b("
    r"image|images|img|logo|logos|icon|icons|diagram|diagrams|chart|charts|"
    r"graph|graphs|plot|plots|figure|figures|fig\.?\s*\d+|screenshot|screenshots|"
    r"photo|photos|picture|pictures|pic|pics|visual|visuals|illustration|illustrations|"
    r"flowchart|architecture|schematic|blueprint|signature|stamp|scan|scans|infographic|"
    r"drawing|mockup|wireframe|banner|cover|thumbnail|slide"
    r")\b",
    re.IGNORECASE,
)

_EXHAUSTIVE_VISUAL_RE = re.compile(
    r"\b("
    r"(all|every|list|show\s+me\s+all|give\s+me\s+all)\s+(the\s+)?"
    r"(images|logos|diagrams|charts|graphs|figures|screenshots|photos|pictures|visuals|illustrations|scans|assets)"
    r")\b",
    re.IGNORECASE,
)

_PAGE_REF_RE = re.compile(r"\bpage\s*(\d{1,4})\b", re.IGNORECASE)
MAX_RETURNED_ASSETS = 12


def is_visual_query(query: str) -> bool:
    return bool(_VISUAL_INTENT_RE.search(query or ""))


def is_exhaustive_visual_query(query: str) -> bool:
    return bool(_EXHAUSTIVE_VISUAL_RE.search(query or ""))


def extract_requested_pages(query: str) -> list[int]:
    pages: list[int] = []
    for raw in _PAGE_REF_RE.findall(query or ""):
        try:
            p = int(raw)
        except ValueError:
            continue
        if 1 <= p <= 500 and p not in pages:
            pages.append(p)
    return pages[:10]


def _extract_pages(row: dict) -> list[int]:
    pages: list[int] = []
    if row.get("page") is not None:
        try:
            pages.append(int(row["page"]))
        except (TypeError, ValueError):
            pass
    for occ in row.get("occurrences") or []:
        if isinstance(occ, dict) and occ.get("page") is not None:
            try:
                p = int(occ["page"])
                if p not in pages:
                    pages.append(p)
            except (TypeError, ValueError):
                continue
    return sorted(pages)


def sign_asset_row(owner_id: UUID, row: dict, *, expires_in_sec: int | None = None) -> dict:
    """Build a safe client-facing AssetItem payload with fresh short-lived signed URLs."""
    settings = get_settings()
    ttl = expires_in_sec or settings.asset_url_ttl_sec
    storage_key = str(row.get("storage_key") or "")
    storage_backend = str(row.get("storage_backend") or settings.storage_backend)
    doc_id = row["document_id"]
    asset_id = row["id"]
    pages = _extract_pages(row)

    url = ""
    download_url = ""
    unavailable = False
    try:
        signed = sign_asset_url(
            document_id=doc_id,
            asset_id=asset_id,
            owner_id=owner_id,
            storage_backend=storage_backend,
            storage_key=storage_key,
            expires_in_sec=ttl,
        )
        url = signed["url"]
        download_url = signed.get("download_url") or url
    except Exception as exc:
        logger.warning("Could not sign asset %s for document %s: %s", asset_id, doc_id, type(exc).__name__)
        unavailable = True

    return {
        "asset_id": str(asset_id),
        "document_id": str(doc_id),
        "document_name": str(row.get("document_name") or row.get("source") or "Document")[:160],
        "asset_type": str(row.get("asset_type") or "unknown"),
        "title": str(row.get("title") or "Document visual")[:160],
        "caption": str(row.get("description") or "")[:400],
        "page": int(row["page"]) if row.get("page") is not None else None,
        "pages": pages,
        "width": int(row.get("width") or 0),
        "height": int(row.get("height") or 0),
        "mime_type": str(row.get("mime_type") or "image/png"),
        "url": url,
        "download_url": download_url,
        "unavailable": unavailable or not url,
    }


def collect_and_sign_assets(
    owner_id: UUID,
    query: str,
    sources: list[dict],
    document_ids: list[UUID],
    *,
    public_only: bool = False,
    limit: int = MAX_RETURNED_ASSETS,
) -> list[dict]:
    """Collect matching visual assets from chunks + fallback lookups and return freshly signed items."""
    if not document_ids:
        return []

    max_items = max(1, min(MAX_RETURNED_ASSETS, int(limit)))
    ordered_rows: list[dict] = []
    seen_ids: set[str] = set()

    def _append_rows(rows: list[dict]) -> None:
        for r in rows or []:
            aid = str(r.get("id") or "")
            if not aid or aid in seen_ids:
                continue
            seen_ids.add(aid)
            ordered_rows.append(r)
            if len(ordered_rows) >= max_items:
                return

    # 1) Direct asset references attached to retrieved chunks.
    chunk_asset_ids: list[UUID] = []
    chunk_doc_pages: set[tuple[UUID, int]] = set()
    for src in sources or []:
        meta = src.get("metadata") or {}
        if not isinstance(meta, dict):
            continue
        raw_aid = meta.get("asset_id")
        if raw_aid:
            try:
                u = UUID(str(raw_aid))
                if u not in chunk_asset_ids:
                    chunk_asset_ids.append(u)
            except ValueError:
                pass
        if src.get("document_id") is not None and meta.get("page") is not None:
            try:
                chunk_doc_pages.add((UUID(str(src["document_id"])), int(meta["page"])))
            except (ValueError, TypeError):
                pass

    if chunk_asset_ids and hasattr(repository, "get_assets_by_ids"):
        _append_rows(repository.get_assets_by_ids(owner_id, chunk_asset_ids, public_only=public_only))

    # 2) Fallback: explicit exhaustive visual query ("show all images/diagrams/logos...").
    if len(ordered_rows) < max_items and is_exhaustive_visual_query(query):
        if hasattr(repository, "list_assets_for_documents"):
            _append_rows(
                repository.list_assets_for_documents(
                    owner_id, document_ids, public_only=public_only, limit=max_items
                )
            )

    # 3) Fallback: visual-intent query matching explicit page references or retrieved chunk pages.
    if len(ordered_rows) < max_items and is_visual_query(query):
        req_pages = extract_requested_pages(query)
        target_pairs = list(chunk_doc_pages)
        for p in req_pages:
            for d_id in document_ids:
                pair = (d_id, p)
                if pair not in target_pairs:
                    target_pairs.append(pair)
        if target_pairs and hasattr(repository, "get_assets_for_pages"):
            _append_rows(
                repository.get_assets_for_pages(
                    owner_id, target_pairs[:20], public_only=public_only, limit=max_items
                )
            )
        # Last fallback: if user clearly asked for an image/visual and nothing matched yet,
        # surface up to `max_items` assets from the selected documents (only when <= max_items total or no direct hit).
        if not ordered_rows and hasattr(repository, "list_assets_for_documents"):
            _append_rows(
                repository.list_assets_for_documents(
                    owner_id, document_ids, public_only=public_only, limit=min(6, max_items)
                )
            )

    return [sign_asset_row(owner_id, r) for r in ordered_rows[:max_items]]


def build_storable_asset_refs(assets: list[dict] | None) -> list[dict]:
    """Strip expiring signed URLs before storing asset references in `chat_messages.assets`."""
    refs: list[dict] = []
    for a in assets or []:
        if not isinstance(a, dict) or not a.get("asset_id"):
            continue
        refs.append({
            "asset_id": str(a["asset_id"]),
            "document_id": str(a.get("document_id") or ""),
            "document_name": str(a.get("document_name") or "Document")[:160],
            "asset_type": str(a.get("asset_type") or "unknown"),
            "title": str(a.get("title") or "Document visual")[:160],
            "caption": str(a.get("caption") or "")[:400],
            "page": a.get("page"),
            "pages": list(a.get("pages") or []),
            "width": int(a.get("width") or 0),
            "height": int(a.get("height") or 0),
            "mime_type": str(a.get("mime_type") or "image/png"),
        })
    return refs


def resign_message_assets(owner_id: UUID, raw_assets: list[dict] | None) -> list[dict]:
    """Re-sign stored asset references when reloading a chat thread (marks purged/trashed unavailable)."""
    if not raw_assets:
        return []
    asset_ids: list[UUID] = []
    for ref in raw_assets:
        if isinstance(ref, dict) and ref.get("asset_id"):
            try:
                asset_ids.append(UUID(str(ref["asset_id"])))
            except ValueError:
                continue
    live_by_id: dict[str, dict] = {}
    if asset_ids and hasattr(repository, "get_assets_by_ids"):
        for row in repository.get_assets_by_ids(owner_id, asset_ids, public_only=False):
            live_by_id[str(row["id"])] = row

    resolved: list[dict] = []
    for ref in raw_assets:
        if not isinstance(ref, dict) or not ref.get("asset_id"):
            continue
        aid = str(ref["asset_id"])
        live = live_by_id.get(aid)
        if live is not None:
            resolved.append(sign_asset_row(owner_id, live))
        else:
            resolved.append({
                "asset_id": aid,
                "document_id": str(ref.get("document_id") or ""),
                "document_name": str(ref.get("document_name") or "Document")[:160],
                "asset_type": str(ref.get("asset_type") or "unknown"),
                "title": str(ref.get("title") or "Document visual")[:160],
                "caption": str(ref.get("caption") or "")[:400],
                "page": ref.get("page"),
                "pages": list(ref.get("pages") or []),
                "width": int(ref.get("width") or 0),
                "height": int(ref.get("height") or 0),
                "mime_type": str(ref.get("mime_type") or "image/png"),
                "url": "",
                "download_url": "",
                "unavailable": True,
            })
    return resolved


def resign_messages_assets_batch(owner_id: UUID, messages: list[dict]) -> list[dict]:
    """Re-sign stored asset references across all messages in a single DB query (avoids N+1)."""
    all_ids: list[UUID] = []
    seen: set[str] = set()
    for msg in messages or []:
        for ref in msg.get("assets") or []:
            if isinstance(ref, dict) and ref.get("asset_id"):
                raw_id = str(ref["asset_id"])
                if raw_id in seen:
                    continue
                try:
                    all_ids.append(UUID(raw_id))
                    seen.add(raw_id)
                except ValueError:
                    continue

    if not all_ids:
        return list(messages or [])

    live_by_id: dict[str, dict] = {}
    if hasattr(repository, "get_assets_by_ids"):
        for row in repository.get_assets_by_ids(owner_id, all_ids, public_only=False):
            live_by_id[str(row["id"])] = row

    signed_messages: list[dict] = []
    for msg in messages or []:
        raw_assets = msg.get("assets") or []
        if not raw_assets:
            signed_messages.append(msg)
            continue
        resolved: list[dict] = []
        for ref in raw_assets:
            if not isinstance(ref, dict) or not ref.get("asset_id"):
                continue
            aid = str(ref["asset_id"])
            live = live_by_id.get(aid)
            if live is not None:
                resolved.append(sign_asset_row(owner_id, live))
            else:
                resolved.append({
                    "asset_id": aid,
                    "document_id": str(ref.get("document_id") or ""),
                    "document_name": str(ref.get("document_name") or "Document")[:160],
                    "asset_type": str(ref.get("asset_type") or "unknown"),
                    "title": str(ref.get("title") or "Document visual")[:160],
                    "caption": str(ref.get("caption") or "")[:400],
                    "page": ref.get("page"),
                    "pages": list(ref.get("pages") or []),
                    "width": int(ref.get("width") or 0),
                    "height": int(ref.get("height") or 0),
                    "mime_type": str(ref.get("mime_type") or "image/png"),
                    "url": "",
                    "download_url": "",
                    "unavailable": True,
                })
        signed_messages.append({**msg, "assets": resolved})
    return signed_messages
