"""Rich conversation exporters for PDF, Word (.docx), and Markdown (.md).

Parses Markdown structure (headings, paragraphs, bold/italic/inline code, bullet &
numbered lists, fenced code blocks / diagrams, Markdown tables, and image links)
with generous spacing, clean typography, and wrapped table cells to avoid overlaps.
"""

from __future__ import annotations

from io import BytesIO
import re
from xml.sax.saxutils import escape as xml_escape

_INLINE_IMAGE_RE = re.compile(r"!\[([^\]]*)\]\((https?://[^)\s]+)\)")
_INLINE_TOKEN_RE = re.compile(r"(\*\*[^*]+\*\*|`[^`]+`|\*[^*]+\*)")
_LIST_NUM_RE = re.compile(r"^\s*\d+[.)]\s+(.*)$")
_LIST_BUL_RE = re.compile(r"^\s*[-*+]\s+(.*)$")
_HEADING_RE = re.compile(r"^(#{1,4})\s+(.*)$")
_TABLE_SEP_RE = re.compile(r"^\s*\|?[\s:\-|\+]+\|?\s*$")


def _safe_filename(title: str, ext: str) -> str:
    slug = re.sub(r"[^A-Za-z0-9]+", "-", (title or "chat").strip()).strip("-").lower()
    return f"{(slug[:48] or 'rag-chat')}.{ext}"


def _parse_blocks(markdown_text: str) -> list[dict]:
    """Convert markdown text into ordered typed blocks for PDF and Word renderers."""
    lines = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]", "", markdown_text or "").splitlines()
    blocks: list[dict] = []
    i = 0
    while i < len(lines):
        line = lines[i]
        stripped = line.strip()
        if not stripped:
            i += 1
            continue

        # Fenced code block / ASCII diagram
        if stripped.startswith("```"):
            lang = stripped[3:].strip()
            code_lines: list[str] = []
            i += 1
            while i < len(lines) and not lines[i].strip().startswith("```"):
                code_lines.append(lines[i])
                i += 1
            blocks.append({"type": "code", "lang": lang, "text": "\n".join(code_lines)})
            i += 1
            continue

        # Standalone image ![alt](url)
        img_match = _INLINE_IMAGE_RE.fullmatch(stripped)
        if img_match:
            blocks.append({"type": "image", "alt": img_match.group(1), "url": img_match.group(2)})
            i += 1
            continue

        # Markdown table
        if "|" in stripped and i + 1 < len(lines) and "|" in lines[i + 1] and _TABLE_SEP_RE.match(lines[i + 1]):
            def _split_row(raw: str) -> list[str]:
                inner = raw.strip().strip("|")
                return [cell.strip() for cell in inner.split("|")]

            header = _split_row(line)
            rows = [header]
            i += 2
            while i < len(lines) and "|" in lines[i] and lines[i].strip():
                rows.append(_split_row(lines[i]))
                i += 1
            col_count = max(len(r) for r in rows)
            norm_rows = [r + [""] * (col_count - len(r)) for r in rows]
            blocks.append({"type": "table", "rows": norm_rows})
            continue

        # Heading
        h_match = _HEADING_RE.match(stripped)
        if h_match:
            blocks.append({"type": "heading", "level": len(h_match.group(1)), "text": h_match.group(2).strip()})
            i += 1
            continue

        # Bullet / numbered list
        b_match = _LIST_BUL_RE.match(line)
        n_match = _LIST_NUM_RE.match(line)
        if b_match or n_match:
            ordered = bool(n_match)
            items: list[str] = []
            while i < len(lines):
                bm = _LIST_BUL_RE.match(lines[i])
                nm = _LIST_NUM_RE.match(lines[i])
                if ordered and nm:
                    items.append(nm.group(1).strip())
                elif (not ordered) and bm:
                    items.append(bm.group(1).strip())
                else:
                    break
                i += 1
            blocks.append({"type": "list", "ordered": ordered, "items": items})
            continue

        # Paragraph (group consecutive non-special lines)
        para_lines = [stripped]
        i += 1
        while i < len(lines):
            nxt = lines[i].strip()
            if (
                not nxt
                or nxt.startswith("```")
                or _HEADING_RE.match(nxt)
                or _LIST_BUL_RE.match(lines[i])
                or _LIST_NUM_RE.match(lines[i])
                or ("|" in nxt and i + 1 < len(lines) and _TABLE_SEP_RE.match(lines[i + 1]))
            ):
                break
            para_lines.append(nxt)
            i += 1
        blocks.append({"type": "paragraph", "text": " ".join(para_lines)})

    return blocks


def _is_public_https_url(url: str) -> bool:
    """Block non-HTTPS schemes and private/loopback/link-local/reserved IP targets (SSRF guard)."""
    import ipaddress
    import socket
    from urllib.parse import urlsplit

    try:
        parts = urlsplit(url)
    except Exception:
        return False
    if parts.scheme.lower() != "https" or not parts.hostname or parts.username or parts.password:
        return False
    try:
        infos = socket.getaddrinfo(parts.hostname, parts.port or 443, type=socket.SOCK_STREAM)
    except OSError:
        return False
    if not infos:
        return False
    for info in infos:
        ip_str = info[4][0]
        try:
            ip = ipaddress.ip_address(ip_str)
        except ValueError:
            return False
        if not ip.is_global:
            return False
    return True


def _fetch_image_bytes(url: str) -> BytesIO | None:
    """Fetch remote images only when explicitly enabled via env var, with strict SSRF checks."""
    import os
    import urllib.request

    if os.getenv("ALLOW_EXPORT_REMOTE_IMAGES", "false").strip().lower() not in {"1", "true", "yes"}:
        return None
    if not _is_public_https_url(url):
        return None

    class _SafeRedirectHandler(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, req, fp, code, msg, headers, newurl):
            if not _is_public_https_url(newurl):
                return None
            return super().redirect_request(req, fp, code, msg, headers, newurl)

    try:
        opener = urllib.request.build_opener(_SafeRedirectHandler())
        with opener.open(url, timeout=4) as resp:
            ctype = (resp.headers.get("Content-Type") or "").lower()
            if not ctype.startswith("image/"):
                return None
            data = resp.read(2 * 1024 * 1024 + 1)
            if len(data) > 2 * 1024 * 1024:
                return None
        from PIL import Image
        Image.MAX_IMAGE_PIXELS = 25_000_000
        return BytesIO(data)
    except Exception:
        return None


def _unique_source_names(sources: list) -> list[str]:
    seen: list[str] = []
    for s in sources or []:
        name = getattr(s, "source_name", "") or (s.get("source_name") if isinstance(s, dict) else "")
        if name and name not in seen:
            seen.append(name)
    return seen


def export_markdown_bytes(title: str, messages: list) -> tuple[str, bytes]:
    lines = [f"# {title}", ""]
    for m in messages:
        heading = "## You" if m.role == "user" else "## Assistant"
        lines.append(f"{heading} — {m.created_at}")
        lines.append("")
        lines.append(m.content or m.error or "")
        srcs = _unique_source_names(m.sources)
        if srcs:
            lines.append("")
            lines.append("**Sources:**")
            for i, name in enumerate(srcs, start=1):
                lines.append(f"- [{i}] {name}")
        lines.append("")
    return _safe_filename(title, "md"), "\n".join(lines).encode("utf-8")


# ---------------------------------------------------------------------------
# ReportLab PDF Export (pure Python, wrapped tables, zero overlapping text)
# ---------------------------------------------------------------------------

def _inline_to_reportlab(text: str) -> str:
    parts = _INLINE_TOKEN_RE.split(text or "")
    out: list[str] = []
    for part in parts:
        if not part:
            continue
        if part.startswith("**") and part.endswith("**") and len(part) > 4:
            out.append(f"<b>{xml_escape(part[2:-2])}</b>")
        elif part.startswith("`") and part.endswith("`") and len(part) > 2:
            out.append(f"<font name='Courier' backColor='#F3F4F6'>{xml_escape(part[1:-1])}</font>")
        elif part.startswith("*") and part.endswith("*") and len(part) > 2:
            out.append(f"<i>{xml_escape(part[1:-1])}</i>")
        else:
            out.append(xml_escape(part))
    return "".join(out)


def export_pdf_bytes(title: str, messages: list) -> tuple[str, bytes]:
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
    from reportlab.lib.units import mm
    from reportlab.platypus import (
        HRFlowable,
        Image as RLImage,
        Paragraph,
        Preformatted,
        SimpleDocTemplate,
        Spacer,
        Table,
        TableStyle,
    )

    buffer = BytesIO()
    doc = SimpleDocTemplate(
        buffer,
        pagesize=A4,
        leftMargin=18 * mm,
        rightMargin=18 * mm,
        topMargin=18 * mm,
        bottomMargin=18 * mm,
        title=title or "RAG Studio Export",
    )
    styles = getSampleStyleSheet()
    title_style = ParagraphStyle(
        "DocTitle", parent=styles["Title"], fontName="Helvetica-Bold", fontSize=18,
        leading=23, textColor=colors.HexColor("#171717"), spaceAfter=10, alignment=0,
    )
    role_user = ParagraphStyle(
        "RoleUser", parent=styles["Normal"], fontName="Helvetica-Bold", fontSize=9.5,
        leading=13, textColor=colors.HexColor("#EA580C"), spaceBefore=10, spaceAfter=3,
    )
    role_asst = ParagraphStyle(
        "RoleAsst", parent=styles["Normal"], fontName="Helvetica-Bold", fontSize=9.5,
        leading=13, textColor=colors.HexColor("#374151"), spaceBefore=10, spaceAfter=3,
    )
    body_style = ParagraphStyle(
        "BodyTextClean", parent=styles["Normal"], fontName="Helvetica", fontSize=10,
        leading=15, textColor=colors.HexColor("#1F2937"), spaceAfter=6,
    )
    list_style = ParagraphStyle("ListItem", parent=body_style, leftIndent=14, firstLineIndent=-9, spaceAfter=3)
    heading_style = ParagraphStyle(
        "SubHead", parent=styles["Heading3"], fontName="Helvetica-Bold", fontSize=11.5,
        leading=16, textColor=colors.HexColor("#111827"), spaceBefore=8, spaceAfter=4,
    )
    code_style = ParagraphStyle(
        "CodeBlock", parent=styles["Code"], fontName="Courier", fontSize=8.3,
        leading=11.5, textColor=colors.HexColor("#1F2937"), backColor=colors.HexColor("#F4F4F5"),
        leftIndent=6, rightIndent=6, spaceBefore=4, spaceAfter=8,
    )
    cell_style = ParagraphStyle(
        "Cell", parent=styles["Normal"], fontName="Helvetica", fontSize=8.8, leading=12.5,
        textColor=colors.HexColor("#1F2937"),
    )
    header_cell_style = ParagraphStyle(
        "HeaderCell", parent=cell_style, fontName="Helvetica-Bold", textColor=colors.HexColor("#111827"),
    )
    source_style = ParagraphStyle(
        "Sources", parent=styles["Normal"], fontName="Helvetica", fontSize=8.6, leading=12.5,
        textColor=colors.HexColor("#6B7280"), spaceBefore=4, spaceAfter=8,
    )

    content_width = A4[0] - 36 * mm
    story = [
        Paragraph(xml_escape(title or "RAG Studio Conversation"), title_style),
        HRFlowable(width="100%", thickness=1, color=colors.HexColor("#E5E7EB"), spaceAfter=10),
    ]

    for m in messages:
        is_user = m.role == "user"
        story.append(
            Paragraph(
                f"{'YOU' if is_user else 'RAG STUDIO'}  ·  {xml_escape(m.created_at or '')}",
                role_user if is_user else role_asst,
            )
        )
        raw_text = m.content or m.error or ""
        for blk in _parse_blocks(raw_text):
            btype = blk["type"]
            if btype == "heading":
                story.append(Paragraph(_inline_to_reportlab(blk["text"]), heading_style))
            elif btype == "paragraph":
                story.append(Paragraph(_inline_to_reportlab(blk["text"]), body_style))
            elif btype == "list":
                for idx, item in enumerate(blk["items"], start=1):
                    prefix = f"{idx}. " if blk["ordered"] else "•  "
                    story.append(Paragraph(prefix + _inline_to_reportlab(item), list_style))
                story.append(Spacer(1, 3))
            elif btype == "code":
                pre = Preformatted(blk["text"], code_style, maxLineLength=88)
                box = Table([[pre]], colWidths=[content_width])
                box.setStyle(TableStyle([
                    ("BACKGROUND", (0, 0), (-1, -1), colors.HexColor("#F4F4F5")),
                    ("BOX", (0, 0), (-1, -1), 0.5, colors.HexColor("#E4E4E7")),
                    ("TOPPADDING", (0, 0), (-1, -1), 6),
                    ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
                    ("LEFTPADDING", (0, 0), (-1, -1), 8),
                    ("RIGHTPADDING", (0, 0), (-1, -1), 8),
                ]))
                story.append(box)
                story.append(Spacer(1, 6))
            elif btype == "table":
                rows = blk["rows"]
                col_count = max(1, len(rows[0]))
                weights = [max(8, min(36, max(len(row[i]) if i < len(row) else 0 for row in rows)))
                           for i in range(col_count)]
                total = sum(weights)
                styled_rows = []
                for r_idx, row in enumerate(rows):
                    st = header_cell_style if r_idx == 0 else cell_style
                    styled_rows.append([Paragraph(_inline_to_reportlab(c), st) for c in row])
                tbl = Table(styled_rows, colWidths=[content_width * w / total for w in weights], repeatRows=1)
                tbl.setStyle(TableStyle([
                    ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#FFF7ED")),
                    ("TEXTCOLOR", (0, 0), (-1, 0), colors.HexColor("#9A3412")),
                    ("GRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#E5E7EB")),
                    ("VALIGN", (0, 0), (-1, -1), "TOP"),
                    ("TOPPADDING", (0, 0), (-1, -1), 5),
                    ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
                    ("LEFTPADDING", (0, 0), (-1, -1), 6),
                    ("RIGHTPADDING", (0, 0), (-1, -1), 6),
                ]))
                story.append(tbl)
                story.append(Spacer(1, 8))
            elif btype == "image":
                img_bytes = _fetch_image_bytes(blk["url"])
                if not img_bytes:
                    story.append(Paragraph(f"[Image omitted: {xml_escape(blk.get('alt') or 'image')}]", source_style))
                else:
                    try:
                        img = RLImage(img_bytes)
                        max_w = content_width
                        if img.drawWidth > max_w:
                            scale = max_w / img.drawWidth
                            img.drawWidth *= scale
                            img.drawHeight *= scale
                        story.append(img)
                        if blk.get("alt"):
                            story.append(Paragraph(xml_escape(blk["alt"]), source_style))
                    except Exception:
                        story.append(Paragraph(f"[Image: {xml_escape(blk.get('alt') or blk['url'])}]", source_style))

        srcs = _unique_source_names(m.sources)
        if srcs:
            story.append(Paragraph("<b>Sources:</b> " + xml_escape("  ·  ".join(srcs)), source_style))
        story.append(HRFlowable(width="100%", thickness=0.5, color=colors.HexColor("#F1F5F9"), spaceBefore=4, spaceAfter=4))

    def _footer(canvas, pdf_doc):
        canvas.saveState()
        canvas.setFont("Helvetica", 8)
        canvas.setFillColor(colors.HexColor("#9CA3AF"))
        canvas.drawString(18 * mm, 10 * mm, "Exported from RAG Studio")
        canvas.drawRightString(A4[0] - 18 * mm, 10 * mm, f"Page {pdf_doc.page}")
        canvas.restoreState()

    doc.build(story, onFirstPage=_footer, onLaterPages=_footer)
    return _safe_filename(title, "pdf"), buffer.getvalue()


# ---------------------------------------------------------------------------
# python-docx Word Export (.docx)
# ---------------------------------------------------------------------------

def _add_inline_runs(paragraph, text: str) -> None:
    from docx.shared import Pt

    for part in _INLINE_TOKEN_RE.split(text or ""):
        if not part:
            continue
        if part.startswith("**") and part.endswith("**") and len(part) > 4:
            run = paragraph.add_run(part[2:-2])
            run.bold = True
        elif part.startswith("`") and part.endswith("`") and len(part) > 2:
            run = paragraph.add_run(part[1:-1])
            run.font.name = "Consolas"
            run.font.size = Pt(9.5)
        elif part.startswith("*") and part.endswith("*") and len(part) > 2:
            run = paragraph.add_run(part[1:-1])
            run.italic = True
        else:
            paragraph.add_run(part)


def export_docx_bytes(title: str, messages: list) -> tuple[str, bytes]:
    from docx import Document
    from docx.oxml import parse_xml
    from docx.oxml.ns import nsdecls
    from docx.shared import Inches, Pt, RGBColor

    document = Document()
    for section in document.sections:
        section.top_margin = Inches(0.75)
        section.bottom_margin = Inches(0.75)
        section.left_margin = Inches(0.8)
        section.right_margin = Inches(0.8)

    heading = document.add_heading(title or "RAG Studio Conversation", level=1)
    for r in heading.runs:
        r.font.color.rgb = RGBColor(0x17, 0x17, 0x17)

    for m in messages:
        is_user = m.role == "user"
        role_p = document.add_paragraph()
        role_p.paragraph_format.space_before = Pt(10)
        role_p.paragraph_format.space_after = Pt(2)
        role_run = role_p.add_run(f"{'YOU' if is_user else 'RAG STUDIO'}  ·  {m.created_at or ''}")
        role_run.bold = True
        role_run.font.size = Pt(9.5)
        role_run.font.color.rgb = RGBColor(0xEA, 0x58, 0x0C) if is_user else RGBColor(0x37, 0x41, 0x51)

        for blk in _parse_blocks(m.content or m.error or ""):
            btype = blk["type"]
            if btype == "heading":
                lvl = min(4, max(2, blk["level"] + 1))
                document.add_heading(blk["text"], level=lvl)
            elif btype == "paragraph":
                p = document.add_paragraph()
                p.paragraph_format.space_after = Pt(5)
                p.paragraph_format.line_spacing = 1.25
                _add_inline_runs(p, blk["text"])
            elif btype == "list":
                style_name = "List Number" if blk["ordered"] else "List Bullet"
                for item in blk["items"]:
                    p = document.add_paragraph(style=style_name)
                    p.paragraph_format.space_after = Pt(2)
                    _add_inline_runs(p, item)
            elif btype == "code":
                tbl = document.add_table(rows=1, cols=1)
                cell = tbl.cell(0, 0)
                shading = parse_xml(f'<w:shd {nsdecls("w")} w:fill="F4F4F5"/>')
                cell._tc.get_or_add_tcPr().append(shading)
                p = cell.paragraphs[0]
                run = p.add_run(blk["text"])
                run.font.name = "Consolas"
                run.font.size = Pt(9)
                document.add_paragraph().paragraph_format.space_after = Pt(2)
            elif btype == "table":
                rows = blk["rows"]
                tbl = document.add_table(rows=len(rows), cols=len(rows[0]))
                tbl.style = "Table Grid"
                for r_idx, row in enumerate(rows):
                    for c_idx, val in enumerate(row):
                        cell = tbl.cell(r_idx, c_idx)
                        p = cell.paragraphs[0]
                        p.paragraph_format.space_after = Pt(2)
                        _add_inline_runs(p, val)
                        if r_idx == 0:
                            shading = parse_xml(f'<w:shd {nsdecls("w")} w:fill="FFF7ED"/>')
                            cell._tc.get_or_add_tcPr().append(shading)
                            for r in p.runs:
                                r.bold = True
                document.add_paragraph().paragraph_format.space_after = Pt(3)
            elif btype == "image":
                img_bytes = _fetch_image_bytes(blk["url"])
                if not img_bytes:
                    document.add_paragraph().add_run(f"[Image omitted: {blk.get('alt') or 'image'}]").italic = True
                else:
                    try:
                        document.add_picture(img_bytes, width=Inches(5.6))
                    except Exception:
                        document.add_paragraph(f"[Image: {blk.get('alt') or blk['url']}]")

        srcs = _unique_source_names(m.sources)
        if srcs:
            sp = document.add_paragraph()
            sr = sp.add_run("Sources: " + "  ·  ".join(srcs))
            sr.font.size = Pt(8.5)
            sr.font.color.rgb = RGBColor(0x6B, 0x72, 0x80)

    out = BytesIO()
    document.save(out)
    return _safe_filename(title, "docx"), out.getvalue()
