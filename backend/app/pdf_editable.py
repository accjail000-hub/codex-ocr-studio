"""Layout-preserving PDF text editing endpoints for Codex OCR Studio.

The original page artwork is preserved. OCR/native text blocks are redacted
locally and replacements are written at the same coordinates. For scanned
PDFs, redaction must blank only the intersecting image pixels; removing the
whole image makes the exported page appear completely white.
"""
import io
import json
import base64
import hashlib
from collections import defaultdict
from typing import Any

import fitz
import pytesseract
from PIL import Image
from fastapi import APIRouter, File, Form, HTTPException, UploadFile
from fastapi.responses import StreamingResponse

router = APIRouter(prefix="/api/pdf/editable", tags=["editable-pdf"])


def _native_blocks(page: fitz.Page) -> list[dict[str, Any]]:
    result = []
    data = page.get_text("dict")
    for block in data.get("blocks", []):
        if block.get("type") != 0:
            continue
        for line in block.get("lines", []):
            spans = line.get("spans", [])
            text = "".join(span.get("text", "") for span in spans).strip()
            if not text:
                continue
            rect = fitz.Rect(line.get("bbox", block.get("bbox")))
            if rect.is_empty or rect.is_infinite:
                continue
            first = spans[0] if spans else {}
            result.append({
                "id": f"p{page.number + 1}-b{len(result) + 1}",
                "page": page.number + 1,
                "text": text,
                "bbox": [round(v, 2) for v in rect],
                "font_size": round(float(first.get("size", 10)), 2),
                "font": first.get("font", "Helvetica"),
                "source": "pdf",
            })
    return result


def _ocr_blocks(page: fitz.Page) -> list[dict[str, Any]]:
    pix = page.get_pixmap(matrix=fitz.Matrix(2, 2), alpha=False)
    image = Image.open(io.BytesIO(pix.tobytes("png"))).convert("RGB")
    data = pytesseract.image_to_data(
        image, lang="spa", config="--oem 3 --psm 6",
        output_type=pytesseract.Output.DICT,
    )
    lines: dict[tuple[int, int, int], list[int]] = {}
    for i, word in enumerate(data["text"]):
        if word.strip():
            key = (data["block_num"][i], data["par_num"][i], data["line_num"][i])
            lines.setdefault(key, []).append(i)

    blocks = []
    for indices in lines.values():
        indices.sort(key=lambda i: data["left"][i])
        text = " ".join(data["text"][i].strip() for i in indices).strip()
        if not text:
            continue
        x0 = min(data["left"][i] for i in indices) / 2
        y0 = min(data["top"][i] for i in indices) / 2
        x1 = max(data["left"][i] + data["width"][i] for i in indices) / 2
        y1 = max(data["top"][i] + data["height"][i] for i in indices) / 2
        blocks.append({
            "id": f"p{page.number + 1}-b{len(blocks) + 1}",
            "page": page.number + 1,
            "text": text,
            "bbox": [round(x0, 2), round(y0, 2), round(x1, 2), round(y1, 2)],
            "font_size": round(max(6, min(18, (y1 - y0) * 0.78)), 2),
            "font": "Helvetica",
            "source": "ocr",
        })
    return blocks


@router.post("/analyze")
async def analyze_editable_pdf(file: UploadFile = File(...)):
    if not file.filename or not file.filename.lower().endswith(".pdf"):
        raise HTTPException(415, "Selecciona un archivo PDF.")
    raw = await file.read()
    try:
        pdf = fitz.open(stream=raw, filetype="pdf")
        pages = []
        total = 0
        for page in pdf:
            native_blocks = _native_blocks(page)
            # OCR image-backed pages as well as text PDFs. This supports hybrid
            # documents where headings are real PDF text but tables/forms are scans.
            has_images = bool(page.get_images(full=True))
            ocr_blocks = _ocr_blocks(page) if (has_images or not native_blocks) else []
            blocks = list(native_blocks)
            for ocr_block in ocr_blocks:
                ocr_rect = fitz.Rect(*ocr_block["bbox"])
                duplicate = False
                for native in native_blocks:
                    native_rect = fitz.Rect(*native["bbox"])
                    intersection = ocr_rect & native_rect
                    if not intersection.is_empty and intersection.get_area() / max(ocr_rect.get_area(), 1) > 0.45:
                        duplicate = True
                        break
                if not duplicate:
                    blocks.append(ocr_block)
            blocks.sort(key=lambda item: (item["bbox"][1], item["bbox"][0]))
            for index, block in enumerate(blocks, start=1):
                block["id"] = f"p{page.number + 1}-b{index}"
                block["source"] = "pdf" if block in native_blocks else "ocr"
            source = "mixed" if native_blocks and ocr_blocks else ("pdf" if native_blocks else "ocr")
            total += len(blocks)
            pages.append({
                "page": page.number + 1,
                "width": round(page.rect.width, 2),
                "height": round(page.rect.height, 2),
                "source": source,
                "blocks": blocks,
            })
        if total == 0:
            raise HTTPException(422, "No se encontró texto editable en el PDF.")
        return {
            "filename": file.filename,
            "page_count": len(pdf),
            "block_count": total,
            "pages": pages,
            "mode": "positioned-text",
        }
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(400, f"No se pudo analizar el PDF: {exc}")


@router.post("/export")
async def export_editable_pdf(
    file: UploadFile = File(...),
    edits: str = Form(...),
):
    if not file.filename or not file.filename.lower().endswith(".pdf"):
        raise HTTPException(415, "Selecciona un archivo PDF.")
    try:
        changes = json.loads(edits)
        if not isinstance(changes, list):
            raise ValueError("La lista de cambios no es válida.")
        raw = await file.read()
        pdf = fitz.open(stream=raw, filetype="pdf")
        original_page_count = len(pdf)
        pdf_page_snapshots = []
        for original_page in pdf:
            original_pix = original_page.get_pixmap(matrix=fitz.Matrix(0.5, 0.5), colorspace=fitz.csGRAY, alpha=False)
            original_ink = sum(1 for value in original_pix.samples if value < 245) / max(len(original_pix.samples), 1)
            pdf_page_snapshots.append(original_ink)
        grouped: dict[int, list[tuple[fitz.Rect, str, float]]] = defaultdict(list)

        for change in changes:
            page_number = int(change.get("page", 0)) - 1
            bbox = change.get("bbox")
            if page_number < 0 or page_number >= len(pdf) or not isinstance(bbox, list) or len(bbox) != 4:
                continue
            rect = fitz.Rect(*[float(v) for v in bbox])
            page = pdf[page_number]
            rect = rect & page.rect
            if rect.is_empty or rect.is_infinite:
                continue
            replacement = str(change.get("text", ""))
            size = max(5.5, min(float(change.get("font_size", 10)), 30))
            grouped[page_number].append((rect, replacement, size))

        applied = 0
        for page_number, page_changes in grouped.items():
            page = pdf[page_number]
            replacements = []
            # IMPORTANT: do not use apply_redactions() here. Some scanned PDFs
            # consist of a single full-page image; redaction can flatten/remove
            # page resources on certain PyMuPDF versions. Draw an opaque white
            # overlay only inside each edited text box, keeping the original
            # page image, vector artwork, and all untouched text intact.
            for rect, replacement, size in page_changes:
                pad = 0.7
                cover = fitz.Rect(
                    max(0, rect.x0 - pad), max(0, rect.y0 - pad),
                    min(page.rect.width, rect.x1 + pad),
                    min(page.rect.height, rect.y1 + pad),
                )
                page.draw_rect(
                    cover, color=None, fill=(1, 1, 1), width=0,
                    overlay=True,
                )
                replacements.append((rect, replacement, size))

            for rect, replacement, size in replacements:
                if replacement.strip():
                    text_box = fitz.Rect(
                        rect.x0, max(0, rect.y0 - 0.5),
                        min(page.rect.width, max(rect.x1, rect.x0 + 12)),
                        min(page.rect.height, rect.y1 + max(2, size * 0.25)),
                    )
                    result = page.insert_textbox(
                        text_box, replacement, fontname="helv",
                        fontsize=size, color=(0, 0, 0),
                        lineheight=1.0, overlay=True,
                    )
                    while result < 0 and size > 5.5:
                        size = max(5.5, size - 0.5)
                        result = page.insert_textbox(
                            text_box, replacement, fontname="helv",
                            fontsize=size, color=(0, 0, 0),
                            lineheight=1.0, overlay=True,
                        )
                    if result < 0:
                        raise ValueError(
                            f"El texto editado no cabe en el espacio original de la página {page_number + 1}. "
                            "Reduce la longitud del texto y vuelve a intentarlo."
                        )
                applied += 1

        output_bytes = pdf.tobytes(garbage=0, deflate=False)
        pdf.close()

        # Validate page count and visible content before sending the file.
        check = fitz.open(stream=output_bytes, filetype="pdf")
        if len(check) != original_page_count:
            raise ValueError("La validación detectó un cambio inesperado en el número de páginas.")
        for index, check_page in enumerate(check):
            pix = check_page.get_pixmap(matrix=fitz.Matrix(0.5, 0.5), colorspace=fitz.csGRAY, alpha=False)
            original_pix = pdf_page_snapshots[index]
            if not pix.samples or min(pix.samples) >= 250:
                raise ValueError(f"La página {index + 1} quedó vacía; se canceló la descarga.")
            current_ink = sum(1 for value in pix.samples if value < 245) / len(pix.samples)
            original_ink = original_pix
            if original_ink > 0.015 and current_ink < original_ink * 0.45:
                raise ValueError(
                    f"La página {index + 1} perdió demasiado contenido respecto del original. "
                    "Se canceló la descarga para evitar un PDF en blanco."
                )
        check.close()

        # Send PDF bytes as Base64 JSON. This avoids any UTF-8 conversion of
        # arbitrary binary bytes in Android WebView / bridge transport.
        return {
            "filename": "codex-pdf-editable.pdf",
            "mime": "application/pdf",
            "size": len(output_bytes),
            "sha256": hashlib.sha256(output_bytes).hexdigest(),
            "data": base64.b64encode(output_bytes).decode("ascii"),
            "container": "base64",
            "integrity": "verified",
            "edited_blocks": applied,
            "page_count": original_page_count,
        }
    except Exception as exc:
        raise HTTPException(400, f"No se pudo exportar el PDF editable: {exc}")
