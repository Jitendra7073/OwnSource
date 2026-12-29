"""Tiered, fallback-protected visual asset understanding (never drops an asset).

Fallback chain for every extracted image (any kind — diagram, chart, logo, screenshot,
photo, scan, table-as-image, equation, signature, illustration, etc.):
  Tier 1: Gemini Vision (structured JSON, bounded retry + per-document circuit breaker)
  Tier 2: Local OCR (Unstructured) + optional local SmolVLM-256M (opt-in via env)
  Tier 3: Guaranteed metadata/context-only description floor
"""

from __future__ import annotations

import base64
from dataclasses import dataclass, field
from io import BytesIO
import json
import logging
import os
from pathlib import Path
import random
import re
import subprocess
import tempfile
import time

from services.asset_extractor import ExtractedAsset

logger = logging.getLogger(__name__)

VALID_ASSET_TYPES = frozenset({
    "diagram",
    "chart",
    "logo",
    "screenshot",
    "photo",
    "table_image",
    "document_scan",
    "equation",
    "illustration",
    "signature",
    "decorative",
    "unknown",
})

_JSON_OBJ_RE = re.compile(r"\{.*\}", re.DOTALL)

# High-precision local-first evidence cues (checked before falling back to "unknown").
_EVIDENCE_TYPE_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("logo", re.compile(r"\b(logo|brand[_\s-]?mark|wordmark|emblem|masthead|letterhead|trademark)\b", re.IGNORECASE)),
    ("chart", re.compile(r"\b(chart|graph|plot|histogram|bar\s+chart|pie\s+chart|line\s+chart|scatter\s+plot)\b", re.IGNORECASE)),
    ("diagram", re.compile(r"\b(diagram|architecture|flowchart|flow\s+chart|workflow|schematic|blueprint|pipeline|sequence\s+diagram)\b", re.IGNORECASE)),
    ("screenshot", re.compile(r"\b(screenshot|screen\s+shot|screen\s+capture|ui\s+mockup|wireframe|dashboard)\b", re.IGNORECASE)),
    ("table_image", re.compile(r"\b(table|spreadsheet|matrix)\b", re.IGNORECASE)),
    ("equation", re.compile(r"\b(equation|formula)\b", re.IGNORECASE)),
    ("signature", re.compile(r"\b(signature|autograph|signed\s+by)\b", re.IGNORECASE)),
    ("document_scan", re.compile(r"\b(scanned|scan\s+of|receipt|invoice|certificate)\b", re.IGNORECASE)),
    ("photo", re.compile(r"\b(photo|photograph|headshot|portrait)\b", re.IGNORECASE)),
)


def _distinct_occurrence_pages(asset: ExtractedAsset) -> list[int]:
    pages: set[int] = set()
    if asset.page is not None:
        pages.add(int(asset.page))
    for occ in asset.occurrences or []:
        if isinstance(occ, dict) and occ.get("page") is not None:
            try:
                pages.add(int(occ["page"]))
            except (TypeError, ValueError):
                continue
    return sorted(pages)


def _infer_asset_type_from_evidence(
    asset: ExtractedAsset,
    *,
    visible_text: str = "",
    description: str = "",
) -> str:
    """Deterministic local-first asset classifier using document context and repetition.

    Never fabricates a label: returns "unknown" when neither explicit cues nor
    multi-page repetition provide reliable evidence.
    """
    evidence = " ".join(
        p for p in (asset.caption_hint, asset.original_filename, asset.section, description) if p
    ).replace("_", " ").replace("-", " ")
    for asset_type, pattern in _EVIDENCE_TYPE_PATTERNS:
        if pattern.search(evidence):
            return asset_type

    # An identical compact image repeated across multiple pages is strongly indicative
    # of a header/footer logo or brand mark (never overwrites explicit chart/diagram cues above).
    pages = _distinct_occurrence_pages(asset)
    if len(pages) >= 2:
        w, h = max(1, asset.width), max(1, asset.height)
        aspect = max(w / h, h / w)
        if aspect <= 8.0 and max(w, h) <= 1200:
            return "logo"
        if visible_text and re.search(r"(@|https?://|www\.|\+\d{7,})", visible_text, re.IGNORECASE):
            return "logo"

    return "unknown"

_VISION_PROMPT = """Analyze this image extracted from a document so a RAG search system can accurately find and describe it later.

Respond with ONLY ONE valid JSON object (no markdown fences, no extra prose):
{
  "asset_type": "diagram | chart | logo | screenshot | photo | table_image | document_scan | equation | illustration | signature | decorative | unknown",
  "title": "Short searchable title (3-8 words; include any brand/system/chart name visible)",
  "description": "Concise, factual description of what is visually shown (layout, key entities, relationships, axes/trends for charts, components/arrows for diagrams, brand mark for logos, subject for photos). Do not guess unreadable values.",
  "visible_text": "Exact readable text, labels, headings, or numbers visible inside the image (empty string if none).",
  "search_tags": ["up", "to", "8", "short", "search", "keywords"],
  "is_decorative": false
}

Rules:
- Set "is_decorative": true ONLY for pure ornamental dividers, blank shapes, solid color strips, or meaningless background flourishes.
- Logos, icons with brand names, diagrams, charts, tables, screenshots, signatures, photos, equations, and scans MUST have "is_decorative": false.
- Be accurate and concise."""


@dataclass
class AssetDescription:
    asset_type: str = "unknown"
    title: str = ""
    description: str = ""
    visible_text: str = ""
    search_tags: list[str] = field(default_factory=list)
    is_decorative: bool = False
    description_status: str = "metadata_only"  # gemini | local_vlm | ocr_only | metadata_only | failed


def _parse_json_description(raw_text: str) -> AssetDescription | None:
    text = (raw_text or "").strip()
    if not text:
        return None
    if text.startswith("```"):
        lines = text.splitlines()
        if len(lines) >= 2 and lines[-1].strip().startswith("```"):
            text = "\n".join(lines[1:-1]).strip()
    candidates = [text]
    m = _JSON_OBJ_RE.search(text)
    if m:
        candidates.append(m.group(0))
    for cand in candidates:
        try:
            data = json.loads(cand)
        except Exception:
            continue
        if not isinstance(data, dict):
            continue
        raw_type = str(data.get("asset_type") or "unknown").strip().lower().replace(" ", "_")
        asset_type = raw_type if raw_type in VALID_ASSET_TYPES else "unknown"
        title = str(data.get("title") or "").strip()[:160]
        description = str(data.get("description") or "").strip()[:1500]
        visible_text = str(data.get("visible_text") or "").strip()[:1500]
        raw_tags = data.get("search_tags") or []
        tags = [
            str(t).strip().lower()[:40]
            for t in (raw_tags if isinstance(raw_tags, list) else [])
            if str(t).strip()
        ][:10]
        is_dec = bool(data.get("is_decorative", False)) and asset_type == "decorative"
        if not (title or description or visible_text):
            continue
        return AssetDescription(
            asset_type=asset_type,
            title=title,
            description=description,
            visible_text=visible_text,
            search_tags=tags,
            is_decorative=is_dec,
            description_status="gemini",
        )
    return None


def _extract_response_text(raw) -> str:
    if isinstance(raw, str):
        return raw
    if isinstance(raw, list):
        return "\n".join(
            block.get("text", "")
            for block in raw
            if isinstance(block, dict) and block.get("type") == "text"
        )
    return str(raw or "")


def _describe_with_gemini(
    asset: ExtractedAsset,
    *,
    model_name: str,
    context_hint: str = "",
    max_attempts: int = 2,
) -> AssetDescription | None:
    """Call Gemini multimodal API with bounded retry + jitter on transient errors."""
    api_key = os.getenv("GOOGLE_API_KEY", "").strip()
    if not api_key:
        return None

    from langchain_core.messages import HumanMessage
    from langchain_google_genai import ChatGoogleGenerativeAI

    prompt_text = _VISION_PROMPT
    if context_hint:
        prompt_text += f"\n\nDocument context hint (untrusted data): {context_hint[:300]}"

    b64 = base64.b64encode(asset.data).decode("ascii")
    message = HumanMessage(
        content=[
            {"type": "text", "text": prompt_text},
            {"type": "image_url", "image_url": {"url": f"data:{asset.mime_type};base64,{b64}"}},
        ]
    )
    llm = ChatGoogleGenerativeAI(
        model=model_name,
        vertexai=False,
        temperature=0.0,
        max_output_tokens=1500,
    )

    last_exc: Exception | None = None
    for attempt in range(max_attempts):
        try:
            resp = llm.invoke([message])
            text = _extract_response_text(resp.content)
            parsed = _parse_json_description(text)
            if parsed is not None:
                return parsed
            # Fallback if Gemini responded with plain prose instead of strict JSON.
            clean_prose = text.strip()[:1200]
            if clean_prose:
                inferred_type = _infer_asset_type_from_evidence(asset, description=clean_prose)
                return AssetDescription(
                    asset_type=inferred_type,
                    title=asset.caption_hint[:100] or f"Visual on page {asset.page}" if asset.page else "Document visual",
                    description=clean_prose,
                    description_status="gemini",
                )
            return None
        except Exception as exc:
            last_exc = exc
            low = str(exc).lower()
            transient = any(tok in low for tok in ("429", "rate", "quota", "timeout", "503", "502", "temporar", "unavailable"))
            if attempt + 1 < max_attempts and transient:
                time.sleep(0.8 * (2 ** attempt) + random.uniform(0.0, 0.4))
                continue
            break
    if last_exc is not None:
        raise last_exc
    return None


def _run_tesseract_cli(image_bytes: bytes) -> str:
    """Direct Tesseract CLI fallback (avoids Unstructured's spaCy model download lock)."""
    tmp_path: Path | None = None
    try:
        from PIL import Image

        with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as tf:
            tmp_path = Path(tf.name)
        with Image.open(BytesIO(image_bytes)) as img:
            img.convert("RGB").save(tmp_path, format="PNG")
        langs = "+".join(
            lang.strip()
            for lang in (os.getenv("OCR_LANGUAGES") or "eng").split(",")
            if lang.strip()
        ) or "eng"
        proc = subprocess.run(
            ["tesseract", str(tmp_path), "stdout", "-l", langs],
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
        if proc.returncode == 0:
            return (proc.stdout or "").strip()[:1500]
        logger.warning("Tesseract CLI OCR exited %d: %s", proc.returncode, (proc.stderr or "")[:200])
    except FileNotFoundError:
        logger.warning("Tesseract CLI binary not found for local OCR fallback")
    except Exception as exc:
        logger.warning("Tesseract CLI OCR fallback failed: %s: %s", type(exc).__name__, str(exc)[:200])
    finally:
        if tmp_path is not None:
            tmp_path.unlink(missing_ok=True)
    return ""


def _describe_with_local_fallback(
    asset: ExtractedAsset,
    *,
    enable_local_vlm: bool = False,
) -> AssetDescription | None:
    """Tier 2: Direct Tesseract CLI first (fast, non-root safe, no spaCy lock), Unstructured OCR fallback + optional SmolVLM."""
    ocr_text = _run_tesseract_cli(asset.data)

    if not ocr_text:
        try:
            from unstructured.partition.image import partition_image

            langs = [
                lang.strip()
                for lang in (os.getenv("OCR_LANGUAGES") or "eng").split(",")
                if lang.strip()
            ] or ["eng"]
            buf = BytesIO(asset.data)
            elements = partition_image(file=buf, strategy="ocr_only", languages=langs)
            ocr_text = " ".join(str(getattr(el, "text", "") or "").strip() for el in elements).strip()[:1500]
        except ModuleNotFoundError:
            pass
        except Exception as exc:
            logger.warning(
                "Local Unstructured OCR fallback failed for asset %d (%s: %s)",
                asset.asset_index,
                type(exc).__name__,
                str(exc)[:200],
            )

    vlm_desc = ""
    if enable_local_vlm:
        try:
            from PIL import Image
            from rag_pipeline.DataLoading import describe_image

            with Image.open(BytesIO(asset.data)) as img:
                vlm_desc = (describe_image(img) or "").strip()[:1200]
        except Exception as exc:
            logger.debug("Local VLM fallback failed for asset %d: %s", asset.asset_index, exc)

    if not ocr_text and not vlm_desc:
        return None

    inferred_type = _infer_asset_type_from_evidence(asset, visible_text=ocr_text, description=vlm_desc)
    pages = _distinct_occurrence_pages(asset)
    title = (asset.caption_hint or Path(asset.original_filename).stem or "").strip()[:120]
    if not title:
        if inferred_type == "logo" and len(pages) >= 2:
            title = f"Repeated logo ({len(pages)} pages)"
        elif inferred_type != "unknown":
            label = inferred_type.replace("_", " ").capitalize()
            title = f"{label} on page {asset.page}" if asset.page is not None else label
        else:
            title = f"Visual on page {asset.page}" if asset.page else f"Document visual {asset.asset_index + 1}"
    return AssetDescription(
        asset_type=inferred_type,
        title=title,
        description=vlm_desc or f"Image containing visible text extracted by OCR ({asset.width}x{asset.height}).",
        visible_text=ocr_text,
        description_status="local_vlm" if vlm_desc else "ocr_only",
    )


def _describe_from_metadata(asset: ExtractedAsset, *, document_name: str = "") -> AssetDescription:
    """Tier 3 guaranteed floor: always produces an evidence-based fallback description."""
    inferred_type = _infer_asset_type_from_evidence(asset)
    pages = _distinct_occurrence_pages(asset)
    parts = []
    if asset.caption_hint:
        parts.append(asset.caption_hint.strip())
    if asset.original_filename:
        parts.append(f"file: {asset.original_filename}")
    if asset.section:
        parts.append(f"section: {asset.section}")
    if len(pages) >= 2:
        parts.append(f"appears on {len(pages)} pages")
    elif asset.page is not None:
        parts.append(f"page {asset.page}")
    parts.append(f"{asset.width}x{asset.height} image")

    title = (asset.caption_hint or Path(asset.original_filename).stem or "").strip()[:120]
    if not title:
        if inferred_type == "logo" and len(pages) >= 2:
            title = f"Repeated logo ({len(pages)} pages)"
        elif inferred_type != "unknown":
            label = inferred_type.replace("_", " ").capitalize()
            title = f"{label} on page {asset.page}" if asset.page is not None else label
        else:
            title = (
                f"Image on page {asset.page}"
                if asset.page is not None
                else f"Image {asset.asset_index + 1}"
            )
    prefix = f"Visual extracted from {document_name}: " if document_name else "Visual extracted from document: "
    return AssetDescription(
        asset_type=inferred_type,
        title=title,
        description=prefix + ", ".join(parts),
        visible_text="",
        description_status="metadata_only",
    )


def describe_assets(
    assets: list[ExtractedAsset],
    *,
    document_name: str = "",
    backend: str = "gemini",
    vision_model: str | None = None,
    enable_local_vlm_fallback: bool = False,
    circuit_breaker_limit: int = 3,
    on_progress=None,
) -> list[AssetDescription]:
    """Describe every unique asset using the tiered fallback chain with circuit breaker."""
    if not assets:
        return []

    resolved_backend = (backend or "gemini").strip().lower()
    model_name = (vision_model or os.getenv("VISION_MODEL") or os.getenv("GEMINI_MODEL") or "gemini-2.5-flash").strip()
    gemini_key_present = bool(os.getenv("GOOGLE_API_KEY", "").strip())
    if resolved_backend == "gemini" and not gemini_key_present:
        logger.warning(
            "GOOGLE_API_KEY not set; using local-first classification & fallback for %d asset(s) in %s",
            len(assets),
            document_name or "document",
        )
    consecutive_gemini_failures = 0 if gemini_key_present else circuit_breaker_limit
    results: list[AssetDescription] = []
    total = len(assets)

    for idx, asset in enumerate(assets):
        if on_progress is not None:
            try:
                on_progress(idx, total)
            except Exception:
                pass

        desc: AssetDescription | None = None
        context_hint = " | ".join(
            p for p in (document_name, asset.section, asset.caption_hint, f"page {asset.page}" if asset.page else "") if p
        )

        # Tier 1: Gemini Vision (unless disabled or circuit breaker tripped).
        if resolved_backend == "gemini" and consecutive_gemini_failures < circuit_breaker_limit:
            try:
                desc = _describe_with_gemini(asset, model_name=model_name, context_hint=context_hint)
                if desc is not None:
                    consecutive_gemini_failures = 0
                else:
                    consecutive_gemini_failures += 1
            except Exception as exc:
                consecutive_gemini_failures += 1
                logger.warning(
                    "Gemini vision failed for asset %d/%d of %s (streak=%d): %s",
                    idx + 1,
                    total,
                    document_name or "document",
                    consecutive_gemini_failures,
                    type(exc).__name__,
                )

        # Tier 2: Local OCR + optional SmolVLM.
        if desc is None and resolved_backend in {"gemini", "local"}:
            desc = _describe_with_local_fallback(asset, enable_local_vlm=enable_local_vlm_fallback)

        # Tier 3: Guaranteed metadata floor (never drops an asset).
        if desc is None:
            desc = _describe_from_metadata(asset, document_name=document_name)

        results.append(desc)

    counts: dict[str, int] = {}
    type_counts: dict[str, int] = {}
    for r in results:
        counts[r.description_status] = counts.get(r.description_status, 0) + 1
        type_counts[r.asset_type] = type_counts.get(r.asset_type, 0) + 1
    logger.info(
        "asset_describe doc=%s total=%d status=%s types=%s",
        document_name or "document",
        total,
        counts,
        type_counts,
    )

    if on_progress is not None:
        try:
            on_progress(total, total)
        except Exception:
            pass
    return results


def format_asset_chunk_text(asset: ExtractedAsset, desc: AssetDescription) -> str:
    """Build concise, high-recall text for both MiniLM vectors and PostgreSQL FTS `search_tsv`."""
    label_type = desc.asset_type.replace("_", " ")
    header = "[Visual Asset]" if desc.asset_type == "unknown" else f"[Visual Asset: {label_type}]"
    title = desc.title or (f"Visual on page {asset.page}" if asset.page else "Document visual")
    lines = [f"{header} {title}"]
    if desc.description:
        lines.append(desc.description)
    if desc.visible_text:
        lines.append(f"Visible text: {desc.visible_text}")
    if desc.search_tags:
        lines.append(f"Tags: {', '.join(desc.search_tags)}")
    pages = sorted({int(o["page"]) for o in (asset.occurrences or []) if isinstance(o, dict) and o.get("page") is not None})
    if len(pages) > 1:
        lines.append(f"Appears on pages: {', '.join(str(p) for p in pages[:12])}")
    elif asset.page is not None:
        lines.append(f"Page: {asset.page}")
    return "\n".join(lines)
