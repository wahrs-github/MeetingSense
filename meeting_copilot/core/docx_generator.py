# -*- coding: utf-8 -*-
"""
MeetingSense Illustrated Word (.docx) Minutes Exporter
Generates clean, executive-ready Word documents with:
  - Proper Chinese/English typography (w:eastAsia="微软雅黑", w:ascii/hAnsi="Calibri")
  - Markdown parsing for headings (# / ## / ###), bullet/numbered lists, **bold** runs,
    [MM:SS] time anchors, and Markdown tables (header shading + thin borders + ragged-row safety)
  - Embedded slides & whiteboard screenshots via io.BytesIO (100% Windows Unicode path safe)
"""

import io
import re
from pathlib import Path
from typing import Dict, List, Optional


def _set_run_font(run, east_asia: str = "微软雅黑", ascii_font: str = "Calibri", size_pt: Optional[float] = None, bold: Optional[bool] = None, color_rgb=None) -> None:
    from docx.shared import Pt, RGBColor
    from docx.oxml.ns import qn
    from docx.oxml import OxmlElement

    run.font.name = ascii_font
    if size_pt is not None:
        run.font.size = Pt(size_pt)
    if bold is not None:
        run.bold = bold
    if color_rgb is not None:
        run.font.color.rgb = RGBColor(*color_rgb)

    rPr = run._r.get_or_add_rPr()
    rFonts = rPr.find(qn("w:rFonts"))
    if rFonts is None:
        rFonts = OxmlElement("w:rFonts")
        rPr.insert(0, rFonts)
    rFonts.set(qn("w:ascii"), ascii_font)
    rFonts.set(qn("w:hAnsi"), ascii_font)
    rFonts.set(qn("w:eastAsia"), east_asia)
    rFonts.set(qn("w:cs"), east_asia)


def _set_style_font(style, east_asia: str = "微软雅黑", ascii_font: str = "Calibri", size_pt: Optional[float] = None) -> None:
    from docx.shared import Pt
    from docx.oxml.ns import qn
    from docx.oxml import OxmlElement

    style.font.name = ascii_font
    if size_pt is not None:
        style.font.size = Pt(size_pt)
    rPr = style.element.get_or_add_rPr()
    rFonts = rPr.find(qn("w:rFonts"))
    if rFonts is None:
        rFonts = OxmlElement("w:rFonts")
        rPr.insert(0, rFonts)
    rFonts.set(qn("w:ascii"), ascii_font)
    rFonts.set(qn("w:hAnsi"), ascii_font)
    rFonts.set(qn("w:eastAsia"), east_asia)
    rFonts.set(qn("w:cs"), east_asia)


def _add_inline_markdown(paragraph, text: str, size_pt: float = 10.5, base_color=(31, 29, 26)) -> None:
    """Renders inline **bold**, `code`, and [MM:SS] time anchors with styled runs."""
    # Tokenize **bold**, `code`, and [MM:SS] anchors
    pattern = re.compile(r"(\*\*[^*]+\*\*|`[^`]+`|\[\d{1,2}:\d{2}(?:\s*-\s*\d{1,2}:\d{2})?\])")
    pos = 0
    for m in pattern.finditer(text):
        if m.start() > pos:
            r = paragraph.add_run(text[pos:m.start()])
            _set_run_font(r, size_pt=size_pt, color_rgb=base_color)
        tok = m.group(0)
        if tok.startswith("**") and tok.endswith("**"):
            r = paragraph.add_run(tok[2:-2])
            _set_run_font(r, size_pt=size_pt, bold=True, color_rgb=base_color)
        elif tok.startswith("`") and tok.endswith("`"):
            r = paragraph.add_run(tok[1:-1])
            _set_run_font(r, ascii_font="Consolas", size_pt=max(9.0, size_pt - 0.5), color_rgb=(0, 102, 204))
        else:
            r = paragraph.add_run(tok)
            _set_run_font(r, ascii_font="Consolas", size_pt=max(9.0, size_pt - 0.5), bold=True, color_rgb=(0, 122, 255))
        pos = m.end()
    if pos < len(text):
        r = paragraph.add_run(text[pos:])
        _set_run_font(r, size_pt=size_pt, color_rgb=base_color)


def _set_cell_shading(cell, fill_hex: str) -> None:
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn
    tcPr = cell._tc.get_or_add_tcPr()
    shd = OxmlElement("w:shd")
    shd.set(qn("w:val"), "clear")
    shd.set(qn("w:color"), "auto")
    shd.set(qn("w:fill"), fill_hex)
    tcPr.append(shd)


def _set_table_borders(table, border_hex: str = "D8D3C8") -> None:
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn
    tblPr = table._tbl.tblPr
    borders = OxmlElement("w:tblBorders")
    for edge in ("top", "left", "bottom", "right", "insideH", "insideV"):
        el = OxmlElement(f"w:{edge}")
        el.set(qn("w:val"), "single")
        el.set(qn("w:sz"), "4")
        el.set(qn("w:space"), "0")
        el.set(qn("w:color"), border_hex)
        borders.append(el)
    tblPr.append(borders)


def _parse_md_table_row(line: str) -> List[str]:
    s = line.strip()
    if s.startswith("|"):
        s = s[1:]
    if s.endswith("|"):
        s = s[:-1]
    return [c.strip() for c in s.split("|")]


def _is_md_table_sep(line: str) -> bool:
    cells = _parse_md_table_row(line)
    if not cells:
        return False
    return all(bool(re.match(r"^:?-{2,}:?$", c.replace(" ", ""))) for c in cells if c != "")


def _flush_table(doc, table_lines: List[str]) -> None:
    rows: List[List[str]] = []
    for ln in table_lines:
        if _is_md_table_sep(ln):
            continue
        cells = _parse_md_table_row(ln)
        if cells:
            rows.append(cells)
    if not rows:
        return
    n_cols = max(len(r) for r in rows)
    if n_cols <= 0:
        return

    table = doc.add_table(rows=len(rows), cols=n_cols)
    table.autofit = True
    _set_table_borders(table, "D8D3C8")

    for r_idx, row_vals in enumerate(rows):
        is_hdr = (r_idx == 0)
        for c_idx in range(n_cols):
            val = row_vals[c_idx] if c_idx < len(row_vals) else ""
            cell = table.cell(r_idx, c_idx)
            if is_hdr:
                _set_cell_shading(cell, "EFECE5")
            p = cell.paragraphs[0]
            p.paragraph_format.space_before = 0
            p.paragraph_format.space_after = 0
            if is_hdr:
                r = p.add_run(re.sub(r"\*\*", "", val))
                _set_run_font(r, size_pt=9.5, bold=True, color_rgb=(31, 29, 26))
            else:
                _add_inline_markdown(p, val, size_pt=9.5)
    doc.add_paragraph("")


def export_minutes_to_docx(
    title: str,
    started_at: str,
    duration_str: str,
    minutes_markdown: str,
    slides: Optional[List[Dict[str, object]]] = None,
    output_path: Optional[Path] = None,
    language: str = "zh",
) -> Path:
    """
    Exports structured meeting minutes Markdown + slide/whiteboard screenshots to a formatted .docx file.
    """
    from docx import Document
    from docx.shared import Inches, Pt

    if output_path is None:
        raise ValueError("output_path is required")
    out_p = Path(output_path)
    out_p.parent.mkdir(parents=True, exist_ok=True)

    is_en = str(language or "zh").strip().lower().startswith("en")
    doc = Document()

    # Configure page margins
    for sec in doc.sections:
        sec.top_margin = Inches(0.8)
        sec.bottom_margin = Inches(0.8)
        sec.left_margin = Inches(0.85)
        sec.right_margin = Inches(0.85)

    # Set Normal & Heading fonts (both eastAsia="微软雅黑" and ascii/hAnsi="Calibri")
    _set_style_font(doc.styles["Normal"], size_pt=10.5)
    for lvl in (1, 2, 3):
        st_name = f"Heading {lvl}"
        if st_name in doc.styles:
            _set_style_font(doc.styles[st_name])

    # Document Header Title + Metadata Subtitle
    h0 = doc.add_paragraph()
    h0.paragraph_format.space_after = Pt(4)
    r_title = h0.add_run(str(title or ("Meeting Minutes" if is_en else "会议纪要")).strip())
    _set_run_font(r_title, size_pt=18.0, bold=True, color_rgb=(31, 29, 26))

    meta_p = doc.add_paragraph()
    meta_p.paragraph_format.space_after = Pt(12)
    meta_txt = (
        f"Time: {started_at}   |   Duration: {duration_str}   |   MeetingSense Copilot"
        if is_en
        else f"会议时间：{started_at}   |   会议时长：{duration_str}   |   MeetingSense 智能纪要"
    )
    r_meta = meta_p.add_run(meta_txt)
    _set_run_font(r_meta, size_pt=9.5, color_rgb=(94, 90, 82))

    # Parse Markdown body
    lines = (minutes_markdown or "").splitlines()
    table_buf: List[str] = []
    skipped_first_h1 = False

    for raw_ln in lines:
        ln = raw_ln.rstrip()
        stripped = ln.strip()

        # Table accumulation
        if stripped.startswith("|") and stripped.count("|") >= 2:
            table_buf.append(stripped)
            continue
        elif table_buf:
            _flush_table(doc, table_buf)
            table_buf = []

        if not stripped or stripped in ("---", "***", "___"):
            continue

        # Headings
        if stripped.startswith("# ") and not skipped_first_h1:
            skipped_first_h1 = True
            continue
        if stripped.startswith("### "):
            p = doc.add_paragraph()
            p.paragraph_format.space_before = Pt(8)
            p.paragraph_format.space_after = Pt(3)
            r = p.add_run(re.sub(r"\*\*", "", stripped[4:].strip()))
            _set_run_font(r, size_pt=11.5, bold=True, color_rgb=(0, 102, 204))
            continue
        if stripped.startswith("## "):
            p = doc.add_paragraph()
            p.paragraph_format.space_before = Pt(12)
            p.paragraph_format.space_after = Pt(4)
            r = p.add_run(re.sub(r"\*\*", "", stripped[3:].strip()))
            _set_run_font(r, size_pt=13.5, bold=True, color_rgb=(31, 29, 26))
            continue
        if stripped.startswith("# "):
            p = doc.add_paragraph()
            p.paragraph_format.space_before = Pt(12)
            p.paragraph_format.space_after = Pt(4)
            r = p.add_run(re.sub(r"\*\*", "", stripped[2:].strip()))
            _set_run_font(r, size_pt=15.0, bold=True, color_rgb=(31, 29, 26))
            continue

        # Blockquote
        if stripped.startswith("> "):
            p = doc.add_paragraph()
            p.paragraph_format.left_indent = Inches(0.25)
            p.paragraph_format.space_after = Pt(4)
            _add_inline_markdown(p, stripped[2:].strip(), size_pt=9.5, base_color=(94, 90, 82))
            continue

        # Bullet list
        m_bul = re.match(r"^[-*•]\s+(.*)$", stripped)
        if m_bul:
            p = doc.add_paragraph(style="List Bullet")
            p.paragraph_format.space_after = Pt(3)
            _add_inline_markdown(p, m_bul.group(1).strip(), size_pt=10.5)
            continue

        # Numbered list
        m_num = re.match(r"^\d+[.)、]\s*(.*)$", stripped)
        if m_num:
            p = doc.add_paragraph(style="List Number")
            p.paragraph_format.space_after = Pt(3)
            _add_inline_markdown(p, m_num.group(1).strip(), size_pt=10.5)
            continue

        # Standard paragraph
        p = doc.add_paragraph()
        p.paragraph_format.space_after = Pt(4)
        _add_inline_markdown(p, stripped, size_pt=10.5)

    if table_buf:
        _flush_table(doc, table_buf)

    # Append Slides & Key Captures section
    valid_slides = [
        sl for sl in (slides or [])
        if sl.get("image_path") and Path(str(sl["image_path"])).exists()
    ]
    if valid_slides:
        sec_p = doc.add_paragraph()
        sec_p.paragraph_format.space_before = Pt(14)
        sec_p.paragraph_format.space_after = Pt(6)
        r_sec = sec_p.add_run("Slides & Key Captures" if is_en else "现场板书与关键截图")
        _set_run_font(r_sec, size_pt=13.5, bold=True, color_rgb=(31, 29, 26))

        for sl in valid_slides:
            idx = sl.get("slide_index", 1)
            ts = float(sl.get("timestamp_sec") or 0.0)
            mins, secs = int(ts // 60), int(ts % 60)
            img_path = Path(str(sl["image_path"]))
            try:
                img_bytes = img_path.read_bytes()
                cap_p = doc.add_paragraph()
                cap_p.paragraph_format.space_before = Pt(6)
                cap_p.paragraph_format.space_after = Pt(2)
                cap_lbl = (
                    f"Slide #{idx} [{mins:02d}:{secs:02d}]"
                    if is_en
                    else f"第 {idx} 页抓拍 [{mins:02d}:{secs:02d}]"
                )
                r_cap = cap_p.add_run(cap_lbl)
                _set_run_font(r_cap, size_pt=10.0, bold=True, color_rgb=(0, 122, 255))

                pic_p = doc.add_paragraph()
                pic_p.paragraph_format.space_after = Pt(3)
                pic_p.add_run().add_picture(io.BytesIO(img_bytes), width=Inches(5.8))

                ocr_txt = str(sl.get("ocr_text") or "").strip()
                if ocr_txt:
                    op = doc.add_paragraph()
                    op.paragraph_format.space_after = Pt(6)
                    r_o = op.add_run(ocr_txt.replace("\n", " / ")[:320])
                    _set_run_font(r_o, size_pt=9.0, color_rgb=(94, 90, 82))
            except Exception as e:
                print(f"[DocxGenerator] Skip unreadable slide {img_path}: {e}")
                continue

    # Save via BytesIO + atomic write for Windows Unicode path safety
    buf = io.BytesIO()
    doc.save(buf)
    tmp_p = out_p.with_suffix(out_p.suffix + ".tmp")
    tmp_p.write_bytes(buf.getvalue())
    tmp_p.replace(out_p)
    return out_p
