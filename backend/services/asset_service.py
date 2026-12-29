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
    r"(?:"
    r"\b(?:"
    r"image|images|img|logo|logos|icon|icons|diagram|diagrams|chart|charts|"
    r"graph|graphs|plot|plots|figure|figures|fig\.?\s*\d+|screenshot|screenshots|"
    r"photo|photos|picture|pictures|pic|pics|visual|visuals|illustration|illustrations|"
    r"flowchart|schematic|blueprint|infographic|drawing|mockup|wireframe|thumbnail|"
    r"chitra|tasveer|naksha"
    r")\b"
    r"|चित्र|तस्वीर|आकृति|डायग्राम|ग्राफ|ग्राफ़"
    r")",
    re.IGNORECASE,
)

_EXHAUSTIVE_VISUAL_RE = re.compile(
    r"\b("
    r"(all|every|list|show\s+me\s+all|give\s+me\s+all)\s+(the\s+)?"
    r"(images|logos|diagrams|charts|graphs|figures|screenshots|photos|pictures|visuals|illustrations|scans|assets)"
    r")\b",
    re.IGNORECASE,
)

_PAGE_REF_RE = re.compile(r"(?:\b(?:page|pg\.?|p\.)\s*(\d{1,4})\b|पृष्ठ\s*(\d{1,4}))", re.IGNORECASE)
_FIG_REF_RE = re.compile(
    r"(?:\b(?:fig(?:ure)?\.?|diagram|chart|image|chitra)\s*(\d{1,3})\b|चित्र(?:\s*संख्या)?\s*(\d{1,3}))",
    re.IGNORECASE,
)
MAX_RETURNED_ASSETS = 12


def is_visual_query(query: str) -> bool:
    return bool(_VISUAL_INTENT_RE.search(query or ""))


def is_exhaustive_visual_query(query: str) -> bool:
    return bool(_EXHAUSTIVE_VISUAL_RE.search(query or ""))


def extract_requested_pages(query: str) -> list[int]:
    pages: list[int] = []
    for match in _PAGE_REF_RE.findall(query or ""):
        raw = match[0] or match[1] if isinstance(match, tuple) else match
        try:
            p = int(raw)
        except ValueError:
            continue
        if 1 <= p <= 500 and p not in pages:
            pages.append(p)
    return pages[:10]


def extract_requested_figures(query: str) -> list[int]:
    figs: list[int] = []
    for match in _FIG_REF_RE.findall(query or ""):
        raw = match[0] or match[1] if isinstance(match, tuple) else match
        try:
            num = int(raw)
        except ValueError:
            continue
        if 1 <= num <= 200 and num not in figs:
            figs.append(num)
    return figs[:10]


def _asset_matches_figure(row: dict, fig_nums: list[int]) -> bool:
    if not fig_nums:
        return False
    haystack = " ".join(
        str(row.get(k) or "") for k in ("title", "description", "visible_text")
    )
    for num in fig_nums:
        if re.search(rf"\b(?:fig(?:ure)?\.?|diagram|chart)\s*{num}\b", haystack, re.IGNORECASE):
            return True
    return False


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
    raw_query: str = "",
) -> list[dict]:
    """Attach matching visual assets ONLY when the query asks for visuals, honoring explicit figure/page refs."""
    if not document_ids:
        return []

    combined_query = f"{query or ''}\n{raw_query or ''}".strip()
    exhaustive = is_exhaustive_visual_query(combined_query)
    visual = exhaustive or is_visual_query(combined_query)
    if not visual:
        return []

    max_items = max(1, min(MAX_RETURNED_ASSETS, int(limit)))
    req_pages = extract_requested_pages(combined_query)
    req_figs = extract_requested_figures(combined_query)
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

    # 1) Exhaustive visual query ("show all images/diagrams/logos...").
    if exhaustive and hasattr(repository, "list_assets_for_documents"):
        _append_rows(
            repository.list_assets_for_documents(
                owner_id, document_ids, public_only=public_only, limit=max_items
            )
        )
        return [sign_asset_row(owner_id, r) for r in ordered_rows[:max_items]]

    # 2) Explicit figure reference ("Figure 2", "Fig. 3", "चित्र संख्या 3"):
    #    prefer exact figure caption/title match (or caption chunks pointing to that figure's page).
    if req_figs:
        if hasattr(repository, "list_assets_for_documents"):
            all_rows = repository.list_assets_for_documents(
                owner_id, document_ids, public_only=public_only, limit=100
            )
            exact_fig_rows = [r for r in all_rows if _asset_matches_figure(r, req_figs)]
            _append_rows(exact_fig_rows)
            # Also match via retrieved caption chunks mentioning "Fig. N" / "Figure N" on a known page.
            if not ordered_rows and sources and hasattr(repository, "get_assets_for_pages"):
                fig_pages: list[tuple[UUID, int]] = []
                for src in sources:
                    text = str(src.get("content") or "")
                    meta = src.get("metadata") or {}
                    if src.get("document_id") is None or not isinstance(meta, dict) or meta.get("page") is None:
                        continue
                    if any(re.search(rf"\b(?:fig(?:ure)?\.?|diagram|chart)\s*{n}\b", text, re.IGNORECASE) for n in req_figs):
                        try:
                            pair = (UUID(str(src["document_id"])), int(meta["page"]))
                            if pair not in fig_pages:
                                fig_pages.append(pair)
                        except (ValueError, TypeError):
                            pass
                if fig_pages:
                    _append_rows(
                        repository.get_assets_for_pages(
                            owner_id, fig_pages[:10], public_only=public_only, limit=max_items
                        )
                    )
            # Fallback to 1-indexed figure ordering ONLY when an exact page/title match wasn't found.
            if not ordered_rows:
                idx_rows = [r for r in all_rows if (int(r.get("asset_index") or 0) + 1) in req_figs]
                _append_rows(idx_rows)
        return [sign_asset_row(owner_id, r) for r in ordered_rows[:max_items]]

    # 3) Direct asset references attached to retrieved chunks.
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

    # 4) Explicit page reference ("page 3", "p. 3").
    if len(ordered_rows) < max_items and req_pages and hasattr(repository, "get_assets_for_pages"):
        page_pairs = [(d_id, p) for p in req_pages for d_id in document_ids]
        _append_rows(
            repository.get_assets_for_pages(
                owner_id, page_pairs[:20], public_only=public_only, limit=max_items
            )
        )

    # 5) Page match from retrieved chunks (only when no explicit page/figure constraint failed).
    if not ordered_rows and not req_pages and chunk_doc_pages and hasattr(repository, "get_assets_for_pages"):
        _append_rows(
            repository.get_assets_for_pages(
                owner_id, list(chunk_doc_pages)[:20], public_only=public_only, limit=max_items
            )
        )

    # 6) Generic visual fallback (e.g. "show me the logo") when no explicit page/figure was given.
    if not ordered_rows and not req_pages and hasattr(repository, "list_assets_for_documents"):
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
