# -*- coding: utf-8 -*-
"""
Slide & Whiteboard PDF Compilation
Generates clean, searchable presentation & whiteboard handout PDFs.
"""

import os
from pathlib import Path
from typing import Dict, List
from PIL import Image


def generate_slides_pdf(
    slides: List[Dict[str, object]],
    output_pdf_path: Path,
    meeting_title: str = "会议板书与演示幻灯片集锦",
    meeting_date: str = "",
) -> bool:
    """
    Assembles captured slide images and OCR text into a multi-page PDF.
    Uses ReportLab if available for professional layout, otherwise PIL.
    """
    if not slides:
        return False

    output_pdf_path = Path(output_pdf_path)
    output_pdf_path.parent.mkdir(parents=True, exist_ok=True)

    try:
        from reportlab.lib.pagesizes import A4, landscape
        from reportlab.lib.utils import simpleSplit
        from reportlab.pdfgen import canvas
        from reportlab.pdfbase import pdfmetrics
        from reportlab.pdfbase.cidfonts import UnicodeCIDFont
        from reportlab.pdfbase.ttfonts import TTFont

        # Resolve Windows Fonts via %WINDIR% with CJK CID fallback
        font_name = "Helvetica"
        windir = Path(os.environ.get("WINDIR", r"C:\Windows"))
        for fname in ("msyh.ttc", "simhei.ttf", "simsun.ttc"):
            candidate_font = windir / "Fonts" / fname
            if candidate_font.exists():
                try:
                    pdfmetrics.registerFont(TTFont("WinChinese", str(candidate_font)))
                    font_name = "WinChinese"
                    break
                except Exception:
                    pass
        if font_name == "Helvetica":
            try:
                pdfmetrics.registerFont(UnicodeCIDFont("STSong-Light"))
                font_name = "STSong-Light"
            except Exception:
                pass

        c = canvas.Canvas(str(output_pdf_path), pagesize=landscape(A4))
        page_w, page_h = landscape(A4)

        # Title Page (wrapped safely inside margins)
        c.setFont(font_name, 24)
        title_lines = simpleSplit(str(meeting_title or "会议板书与演示幻灯片集锦"), font_name, 24, page_w - 120)
        ty = page_h - 100
        for tline in title_lines[:3]:
            c.drawString(60, ty, tline)
            ty -= 32
        c.setFont(font_name, 14)
        c.drawString(60, ty - 16, f"会议日期: {meeting_date}")
        c.drawString(60, ty - 42, f"共捕获关键板书/演示页面: {len(slides)} 页")
        c.drawString(60, ty - 68, "自动由 MeetingSense Copilot 智能捕获与矫正排版")
        c.showPage()

        # Each Slide
        for slide in slides:
            img_path = slide.get("image_path")
            ts = float(slide.get("timestamp_sec", 0) or 0)
            idx = slide.get("slide_index", 1)
            ocr = str(slide.get("ocr_text", "") or "")

            # Header
            c.setFont(font_name, 14)
            c.drawString(40, page_h - 35, f"页面 #{idx}  (时刻: {int(ts // 60):02d}:{int(ts % 60):02d})")

            # Draw Image on Left/Center
            img_w = 480
            img_h = 320
            if img_path and Path(str(img_path)).exists():
                try:
                    c.drawImage(
                        str(img_path),
                        40,
                        page_h - 40 - img_h,
                        width=img_w,
                        height=img_h,
                        preserveAspectRatio=True,
                    )
                except Exception:
                    pass

            # Draw OCR text block on Right with width-aware wrapping
            c.setFont(font_name, 10)
            text_x = 540
            text_y = page_h - 60
            max_text_w = max(120, page_w - text_x - 36)
            c.drawString(text_x, text_y, "【识别文本】:")
            text_y -= 20

            for para in ocr.splitlines():
                wrapped = simpleSplit(para, font_name, 10, max_text_w) if para else [""]
                for wline in wrapped:
                    if text_y < 42:
                        break
                    c.drawString(text_x, text_y, wline)
                    text_y -= 15
                if text_y < 42:
                    break

            c.showPage()

        c.save()
        if output_pdf_path.exists() and output_pdf_path.stat().st_size > 0:
            return True

    except Exception as e:
        print(f"[PDF] ReportLab generation failed, falling back to PIL: {e}")

    # Fallback to PIL PDF generation with bounded image resize & file-handle cleanup
    pil_images: List[Image.Image] = []
    try:
        for slide in slides:
            p = slide.get("image_path")
            if p and Path(str(p)).exists():
                try:
                    with Image.open(str(p)) as im:
                        rgb = im.convert("RGB")
                        rgb.thumbnail((1920, 1080), Image.Resampling.LANCZOS)
                        pil_images.append(rgb)
                except Exception:
                    pass

        if pil_images:
            first = pil_images[0]
            rest = pil_images[1:]
            first.save(str(output_pdf_path), save_all=True, append_images=rest)
            return output_pdf_path.exists() and output_pdf_path.stat().st_size > 0
    except Exception as e:
        print(f"[PDF] PIL fallback generation failed: {e}")
    finally:
        for im in pil_images:
            try:
                im.close()
            except Exception:
                pass

    return False
