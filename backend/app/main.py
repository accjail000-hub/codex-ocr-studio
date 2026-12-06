from fastapi import FastAPI, UploadFile, File, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from PIL import Image, ImageOps
import pytesseract, io, os, re, base64, zipfile, hashlib
import cv2
import numpy as np
import fitz
from docx import Document
from docx.shared import Inches, Pt
from docx.enum.table import WD_CELL_VERTICAL_ALIGNMENT
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from openpyxl import Workbook
from pdf2docx import Converter

app = FastAPI(title="Codex OCR Studio API", version="0.2.0")
app.add_middleware(
    CORSMiddleware,
    allow_origins=os.getenv("CORS_ORIGINS", "*").split(","),
    allow_methods=["*"],
    allow_headers=["*"],
)

@app.get("/")
def root():
    return {"service": "Codex OCR Studio API", "status": "online", "health": "/health", "docs": "/docs"}

@app.get("/health")
def health():
    return {"status": "ok", "service": "codex-ocr-studio", "features": ["image-ocr", "pdf-ocr", "pdf-to-docx", "pdf-to-xlsx", "edited-docx-export", "edited-xlsx-export"]}


def _order_points(points):
    points = np.asarray(points, dtype="float32")
    total = points.sum(axis=1)
    diff = np.diff(points, axis=1).reshape(-1)
    return np.array([points[np.argmin(total)], points[np.argmin(diff)],
                     points[np.argmax(total)], points[np.argmax(diff)]], dtype="float32")


def correct_document_orientation(image: Image.Image) -> Image.Image:
    """Detect and correct 90/180/270-degree page rotations before OCR.

    Tesseract OSD is used as a lightweight orientation detector. If there is
    too little text or OSD data is unavailable, keep the original pixels
    unchanged rather than guessing and rotating a correctly oriented page.
    """
    image = ImageOps.exif_transpose(image).convert("RGB")
    probe = image.copy()
    probe.thumbnail((1800, 1800), Image.Resampling.LANCZOS)
    try:
        orientation = pytesseract.image_to_osd(
            probe, config="--psm 0", output_type=pytesseract.Output.DICT
        )
        rotation = int(orientation.get("rotate", 0)) % 360
        confidence = float(orientation.get("orientation_conf", 0) or 0)
        if rotation in (90, 180, 270) and confidence >= 1.0:
            # Tesseract reports clockwise correction degrees; PIL's positive
            # rotate direction is counter-clockwise.
            return image.rotate(-rotation, expand=True, resample=Image.Resampling.BICUBIC)
    except (pytesseract.TesseractError, pytesseract.TesseractNotFoundError, ValueError, KeyError):
        # OSD can legitimately fail on short labels or pages with little text.
        pass
    return image


def prepare_camera_document(raw: bytes):
    source = correct_document_orientation(Image.open(io.BytesIO(raw)))
    image = cv2.cvtColor(np.array(source), cv2.COLOR_RGB2BGR)
    h, w = image.shape[:2]
    scale = min(1.0, 2400.0 / max(h, w))
    if scale < 1.0:
        image = cv2.resize(image, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)

    # First try a four-corner page transform. Some wrinkled pages have no
    # reliable quadrilateral, so deskew below remains the fallback.
    gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
    edges = cv2.Canny(cv2.GaussianBlur(gray, (5, 5), 0), 50, 150)
    contours, _ = cv2.findContours(edges, cv2.RETR_LIST, cv2.CHAIN_APPROX_SIMPLE)
    page = None
    area_limit = image.shape[0] * image.shape[1] * 0.20
    for contour in sorted(contours, key=cv2.contourArea, reverse=True)[:30]:
        if cv2.contourArea(contour) < area_limit:
            continue
        approx = cv2.approxPolyDP(contour, 0.02 * cv2.arcLength(contour, True), True)
        if len(approx) == 4 and cv2.isContourConvex(approx):
            page = _order_points(approx.reshape(4, 2))
            break
    if page is not None:
        tl, tr, br, bl = page
        out_w = int(max(np.linalg.norm(br - bl), np.linalg.norm(tr - tl)))
        out_h = int(max(np.linalg.norm(tr - br), np.linalg.norm(tl - bl)))
        if out_w > 300 and out_h > 300:
            target = np.array([[0, 0], [out_w - 1, 0], [out_w - 1, out_h - 1], [0, out_h - 1]], dtype="float32")
            matrix = cv2.getPerspectiveTransform(page, target)
            image = cv2.warpPerspective(image, matrix, (out_w, out_h), borderMode=cv2.BORDER_REPLICATE)

    # Deskew using long near-horizontal page/table lines. This works even
    # when a torn or curled page prevents reliable corner detection.
    gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
    line_edges = cv2.Canny(cv2.GaussianBlur(gray, (5, 5), 0), 50, 150, apertureSize=3)
    lines = cv2.HoughLinesP(
        line_edges, 1, np.pi / 1800,
        threshold=max(50, int(min(gray.shape) * 0.08)),
        minLineLength=max(80, int(gray.shape[1] * 0.12)),
        maxLineGap=20
    )
    angles = []
    if lines is not None:
        for x1, y1, x2, y2 in lines[:, 0]:
            angle = float(np.degrees(np.arctan2(y2 - y1, x2 - x1)))
            if abs(angle) <= 12 and np.hypot(x2 - x1, y2 - y1) > gray.shape[1] * 0.10:
                angles.append(angle)
    if len(angles) >= 3:
        angle = float(np.median(angles))
        if 0.4 < abs(angle) <= 12:
            matrix = cv2.getRotationMatrix2D((image.shape[1] / 2, image.shape[0] / 2), angle, 1.0)
            image = cv2.warpAffine(
                image, matrix, (image.shape[1], image.shape[0]),
                flags=cv2.INTER_CUBIC, borderMode=cv2.BORDER_REPLICATE
            )
    return Image.fromarray(cv2.cvtColor(image, cv2.COLOR_BGR2RGB))



def group_ocr_lines(data):
    grouped = {}
    for i, token in enumerate(data["text"]):
        token = token.strip()
        if token:
            key = (data["block_num"][i], data["par_num"][i], data["line_num"][i])
            grouped.setdefault(key, []).append((int(data["left"][i]), token))
    return [" ".join(token for _, token in sorted(grouped[key])) for key in sorted(grouped)]


def _cluster_projection(projection, threshold, merge_gap):
    active = np.where(projection >= threshold)[0].tolist()
    groups = []
    for position in active:
        if not groups or position - groups[-1][-1] > merge_gap:
            groups.append([position])
        else:
            groups[-1].append(position)
    return [int(round(float(np.mean(group)))) for group in groups]


def _cell_text_from_words(words, x0, y0, x1, y1):
    selected = []
    for word in words:
        cx = word.get("x", 0) + word.get("width", 0) / 2
        cy = word.get("y", 0) + word.get("height", 0) / 2
        if x0 <= cx < x1 and y0 <= cy < y1 and word.get("text", "").strip():
            selected.append(word)
    if not selected:
        return "", 0.0
    selected.sort(key=lambda item: (item.get("y", 0) + item.get("height", 0) / 2, item.get("x", 0)))
    heights = [max(1, item.get("height", 1)) for item in selected]
    line_tolerance = max(8, int(np.median(heights) * 0.75))
    lines = []
    for word in selected:
        cy = word.get("y", 0) + word.get("height", 0) / 2
        if not lines or abs(cy - lines[-1]["cy"]) > line_tolerance:
            lines.append({"cy": cy, "words": [word]})
        else:
            lines[-1]["words"].append(word)
            lines[-1]["cy"] = float(np.mean([w.get("y", 0) + w.get("height", 0) / 2 for w in lines[-1]["words"]]))
    output = []
    for line in lines:
        line["words"].sort(key=lambda item: item.get("x", 0))
        output.append(" ".join(item["text"].strip() for item in line["words"]))
    confidence = float(np.mean([float(item.get("confidence", 0)) for item in selected]))
    return "\n".join(output).strip(), confidence


def detect_table_grids(gray, words):
    """Detect complete table grids from line projections and assign OCR words to cells."""
    h, w = gray.shape[:2]
    if h < 100 or w < 100:
        return []
    binary = cv2.adaptiveThreshold(
        255 - gray, 255, cv2.ADAPTIVE_THRESH_MEAN_C,
        cv2.THRESH_BINARY, 21, -8
    )
    horizontal = cv2.morphologyEx(
        binary, cv2.MORPH_OPEN,
        cv2.getStructuringElement(cv2.MORPH_RECT, (max(25, w // 40), 1))
    )
    vertical = cv2.morphologyEx(
        binary, cv2.MORPH_OPEN,
        cv2.getStructuringElement(cv2.MORPH_RECT, (1, max(25, h // 40)))
    )
    grid = cv2.bitwise_or(horizontal, vertical)
    joined = cv2.dilate(
        grid, cv2.getStructuringElement(cv2.MORPH_RECT, (5, 5)), iterations=2
    )
    # OpenCV Python bindings interpret the second positional argument as `labels`,
    # not as connectivity. Passing `8` positionally can therefore return malformed
    # stats (a scalar numpy.int32), which later breaks the five-value unpack below.
    # Use named arguments so connectedComponentsWithStats returns its standard
    # (count, labels, stats, centroids) tuple with an N x 5 stats matrix.
    count, labels, stats, _ = cv2.connectedComponentsWithStats(
        (joined > 0).astype(np.uint8), connectivity=8, ltype=cv2.CV_32S
    )
    if stats is None or getattr(stats, "ndim", 0) != 2 or stats.shape[1] < 5:
        raise RuntimeError("OpenCV no devolvió estadísticas válidas de componentes conectados.")
    candidates = []
    for index in range(1, count):
        x, y, tw, th, area = [int(value) for value in stats[index]]
        if tw < w * 0.18 or th < h * 0.06 or area < w * h * 0.003:
            continue
        candidates.append((x, y, tw, th))
    candidates.sort(key=lambda item: item[2] * item[3], reverse=True)

    tables = []
    for x, y, tw, th in candidates:
        roi_h = horizontal[y:y + th, x:x + tw]
        roi_v = vertical[y:y + th, x:x + tw]
        # Projection peaks merge fragmented pieces of the same printed line.
        x_projection = np.sum(roi_v > 0, axis=0)
        y_projection = np.sum(roi_h > 0, axis=1)
        xs = _cluster_projection(x_projection, max(18, int(th * 0.045)), max(6, int(min(w, h) * 0.006)))
        ys = _cluster_projection(y_projection, max(18, int(tw * 0.045)), max(6, int(min(w, h) * 0.006)))
        xs = [x + value for value in xs]
        ys = [y + value for value in ys]
        if len(xs) < 3 or len(ys) < 2:
            continue
        # Reject duplicate/near-duplicate boundaries and implausibly narrow cells.
        xs = [value for i, value in enumerate(xs) if i == 0 or value - xs[i - 1] >= max(12, int(w * 0.012))]
        ys = [value for i, value in enumerate(ys) if i == 0 or value - ys[i - 1] >= max(10, int(h * 0.006))]
        if len(xs) < 3 or len(ys) < 2:
            continue
        rows, cells = [], []
        for row_index in range(len(ys) - 1):
            row_values, cell_values = [], []
            for col_index in range(len(xs) - 1):
                x0, x1 = xs[col_index], xs[col_index + 1]
                y0, y1 = ys[row_index], ys[row_index + 1]
                value, confidence = _cell_text_from_words(words, x0, y0, x1, y1)
                row_values.append(value)
                cell_values.append({
                    "x": x0, "y": y0, "width": x1 - x0, "height": y1 - y0,
                    "text": value, "confidence": confidence
                })
            rows.append(row_values)
            cells.append(cell_values)
        if any(value.strip() for row in rows for value in row):
            tables.append({
                "x": xs[0], "y": ys[0], "width": xs[-1] - xs[0],
                "height": ys[-1] - ys[0], "rows": rows, "cells": cells,
                "columns": len(xs) - 1
            })
    # Keep the largest non-overlapping grid regions; avoid nested fragments.
    result = []
    for table in sorted(tables, key=lambda item: item["width"] * item["height"], reverse=True):
        left, top = table["x"], table["y"]
        right, bottom = left + table["width"], top + table["height"]
        if any(left >= item["x"] and top >= item["y"]
               and right <= item["x"] + item["width"]
               and bottom <= item["y"] + item["height"] for item in result):
            continue
        result.append(table)
    return sorted(result, key=lambda item: (item["y"], item["x"]))[:5]



def _run_ocr_best(image: Image.Image):
    # Fast path: one OCR pass for normal documents, with one fallback only
    # when the first pass returns too little or low-confidence text.
    image = prepare_camera_document(image_to_bytes(ImageOps.exif_transpose(image).convert("RGB")))
    if image.width < 1600:
        scale = min(2.0, 1600 / max(image.width, 1))
        image = image.resize((int(image.width * scale), int(image.height * scale)), Image.Resampling.LANCZOS)

    gray = ImageOps.autocontrast(ImageOps.grayscale(image))
    gray_array = np.array(gray)
    installed = set(pytesseract.get_languages(config=""))
    language = "spa" if "spa" in installed else "eng"

    def recognize(candidate: np.ndarray, psm: int):
        config = f"--oem 3 --psm {psm}"
        data = pytesseract.image_to_data(
            Image.fromarray(candidate), lang=language, config=config,
            output_type=pytesseract.Output.DICT
        )
        valid = [
            (data["text"][i].strip(), float(data["conf"][i]))
            for i in range(len(data["text"]))
            if data["text"][i].strip() and float(data["conf"][i]) >= 0
        ]
        lines = group_ocr_lines(data)
        text = "\\n".join(lines).strip()
        confidence = sum(conf for _, conf in valid) / len(valid) if valid else 0
        words = [
            {"text": data["text"][i].strip(), "x": int(data["left"][i]),
             "y": int(data["top"][i]), "width": int(data["width"][i]),
             "height": int(data["height"][i]), "confidence": float(data["conf"][i]),
             "block_num": int(data["block_num"][i]), "par_num": int(data["par_num"][i]),
             "line_num": int(data["line_num"][i])}
            for i in range(len(data["text"])) if data["text"][i].strip()
        ]
        return text, words, confidence, len(valid)

    text, words, confidence, count = recognize(gray_array, 6)

    # Retry with adaptive threshold only if the primary result is weak.
    if count < 8 or confidence < 42 or len(text) < 35:
        denoised = cv2.medianBlur(gray_array, 3)
        adaptive = cv2.adaptiveThreshold(
            denoised, 255, cv2.ADAPTIVE_THRESH_GAUSSIAN_C,
            cv2.THRESH_BINARY, 31, 11
        )
        retry_text, retry_words, retry_confidence, retry_count = recognize(adaptive, 11)
        if (retry_count, retry_confidence, len(retry_text)) > (count, confidence, len(text)):
            text, words = retry_text, retry_words

    if not text:
        return "", [], [], language

    tables = detect_table_grids(gray_array, words)
    return text, tables, words, language

@app.post("/api/ocr/image")
async def ocr_image(file: UploadFile = File(...), lang: str = "spa"):
    raw = await file.read()
    try:
        image = Image.open(io.BytesIO(raw))
        text, tables, words, language = _run_ocr_best(image)
        if not text:
            raise HTTPException(422, "No se detectó texto legible. Acerca la cámara, mejora la iluminación, evita sombras y enfoca la hoja.")
        lines = text.splitlines()
        return {"text": text, "lines": lines, "words": words, "tables": tables,
                "width": image.width, "height": image.height, "language": language,
                "page_type": "table" if tables else "document", "table_count": len(tables)}
    except HTTPException:
        raise
    except pytesseract.TesseractNotFoundError:
        raise HTTPException(503, "Tesseract no está instalado en el servidor.")
    except Exception as e:
        raise HTTPException(400, f"No se pudo procesar la fotografía: {e}")

@app.post("/api/ocr/pdf")
async def ocr_pdf(file: UploadFile = File(...), lang: str = "spa"):
    if not file.filename or not file.filename.lower().endswith(".pdf"):
        raise HTTPException(415, "Upload a PDF")
    try:
        pdf = fitz.open(stream=await file.read(), filetype="pdf")
        pages = []
        for index, page in enumerate(pdf):
            native = page.get_text("text").strip()
            if native:
                text = native
            else:
                pix = page.get_pixmap(matrix=fitz.Matrix(2, 2), alpha=False)
                image = Image.open(io.BytesIO(pix.tobytes("png"))).convert("RGB")
                text, _tables, _words, _language = _run_ocr_best(image)
            pages.append({"page": index + 1, "text": text})
        return {"pages": pages, "text": "\n\n".join(p["text"] for p in pages), "page_count": len(pages)}
    except Exception as e:
        raise HTTPException(400, f"PDF OCR/contenido no pudo procesarse: {e}")

@app.post("/api/convert/pdf")
async def convert_pdf(file: UploadFile = File(...), format: str = Query("docx", pattern="^(docx|xlsx)$")):
    if not file.filename or not file.filename.lower().endswith(".pdf"):
        raise HTTPException(415, "Upload a PDF")
    raw = await file.read()
    try:
        pdf = fitz.open(stream=raw, filetype="pdf")
        output = io.BytesIO()
        if format == "docx":
            # Text PDFs use layout-aware conversion; image-only scans need OCR fallback.
            native_chars = sum(len(page.get_text("text").strip()) for page in pdf)
            if native_chars >= 40:
                with open("/tmp/codex-input.pdf", "wb") as source:
                    source.write(raw)
                converter = Converter("/tmp/codex-input.pdf")
                converter.convert("/tmp/codex-output.docx")
                converter.close()
                with open("/tmp/codex-output.docx", "rb") as result:
                    output.write(result.read())
            else:
                # Scanned PDFs: generate editable OCR paragraphs, retaining page breaks.
                document = Document()
                for page_index, page in enumerate(pdf):
                    if page_index:
                        document.add_page_break()
                    text = page.get_text("text").strip()
                    if not text:
                        pix = page.get_pixmap(matrix=fitz.Matrix(2, 2), alpha=False)
                        image = Image.open(io.BytesIO(pix.tobytes("png"))).convert("RGB")
                        text, _tables, _words, _language = _run_ocr_best(image)
                    for line in text.splitlines():
                        if line.strip():
                            document.add_paragraph(line)
                document.save(output)
            filename = "codex-document-editable.docx"
            mime = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
        else:
            workbook = Workbook()
            sheet = workbook.active
            sheet.title = "Contenido PDF"
            sheet.append(["Página", "Contenido / fila"])
            row = 2
            for page_index, page in enumerate(pdf, start=1):
                text = page.get_text("text").strip()
                if not text:
                    pix = page.get_pixmap(matrix=fitz.Matrix(2, 2), alpha=False)
                    image = Image.open(io.BytesIO(pix.tobytes("png"))).convert("RGB")
                    text = pytesseract.image_to_string(image, lang="spa")
                for line in text.splitlines():
                    cleaned = line.strip()
                    if cleaned:
                        # Preserve tabular-looking lines as separate spreadsheet cells.
                        cells = re.split(r"\s{2,}|\t|\s*\|\s*", cleaned)
                        sheet.cell(row=row, column=1, value=page_index)
                        for col, value in enumerate(cells, start=2):
                            sheet.cell(row=row, column=col, value=value)
                        row += 1
            workbook.save(output)
            filename = "codex-document-editable.xlsx"
            mime = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
        required = ["[Content_Types].xml", "word/document.xml"] if format == "docx" else ["[Content_Types].xml", "xl/workbook.xml", "xl/worksheets/sheet1.xml"]
        return office_file_json(output, filename, mime, required)
    except Exception as e:
        raise HTTPException(400, f"Conversión fallida: {e}")


def _ocr_image_content(image: Image.Image):
    text, tables, _words, _language = _run_ocr_best(image)
    return text, tables


def _ocr_image_layout(image: Image.Image):
    """Return OCR words with coordinates and detected table bounds for ordered DOCX reconstruction."""
    text, tables, words, language = _run_ocr_best(image)
    return text, tables, words, language


def _docx_add_ocr_layout(document, page):
    """Rebuild OCR content in reading order, preserving detected table rows and columns."""
    words = page.get("words") or []
    tables = page.get("tables") or []
    if not words:
        for line in page.get("text", "").splitlines():
            if line.strip():
                paragraph = document.add_paragraph(line.strip())
                paragraph.paragraph_format.space_after = Pt(0)
        return

    table_regions = []
    for table in sorted(tables, key=lambda item: item.get("width", 0) * item.get("height", 0), reverse=True):
        x, y = table.get("x", 0), table.get("y", 0)
        right, bottom = x + table.get("width", 0), y + table.get("height", 0)
        if right <= x or bottom <= y:
            continue
        if any(x >= tx and y >= ty and right <= tr and bottom <= tb
               for tx, ty, tr, tb, _existing in table_regions):
            continue
        table_regions.append((x, y, right, bottom, table))

    grouped = {}
    for word in words:
        key = (word.get("block_num", 0), word.get("par_num", 0), word.get("line_num", 0))
        grouped.setdefault(key, []).append(word)

    blocks = []
    for line_words in grouped.values():
        line_words.sort(key=lambda item: item.get("x", 0))
        line_text = " ".join(item.get("text", "").strip() for item in line_words if item.get("text", "").strip())
        if not line_text:
            continue
        x = min(item.get("x", 0) for item in line_words)
        y = min(item.get("y", 0) for item in line_words)
        centers = [(item.get("x", 0) + item.get("width", 0) / 2,
                    item.get("y", 0) + item.get("height", 0) / 2) for item in line_words]
        if any(tx <= cx <= tr and ty <= cy <= tb
               for cx, cy in centers
               for tx, ty, tr, tb, _ in table_regions):
            continue
        blocks.append((y, x, "paragraph", line_text))
    for x, y, right, bottom, table in table_regions:
        blocks.append((y, x, "table", table))

    blocks.sort(key=lambda item: (item[0], item[1], 0 if item[2] == "table" else 1))
    for _, _, kind, content in blocks:
        if kind == "paragraph":
            paragraph = document.add_paragraph(content)
            paragraph.paragraph_format.space_after = Pt(0)
            paragraph.paragraph_format.keep_together = True
            continue

        rows = content.get("rows", [])
        if not rows:
            continue
        col_count = max(len(row) for row in rows)
        word_table = document.add_table(rows=0, cols=col_count)
        word_table.style = "Table Grid"
        word_table.autofit = False
        # Match the detected column proportions across the printable page width.
        boundaries = []
        for row_cells in content.get("cells", []):
            if row_cells:
                boundaries = [row_cells[0]["x"]] + [cell["x"] + cell["width"] for cell in row_cells]
                break
        if len(boundaries) == col_count + 1:
            total_width = max(1, boundaries[-1] - boundaries[0])
            for col_index in range(col_count):
                ratio = max(0.03, (boundaries[col_index + 1] - boundaries[col_index]) / total_width)
                word_table.columns[col_index].width = Inches(6.45 * ratio)

        for row_index, row_data in enumerate(rows):
            row = word_table.add_row()
            row._tr.get_or_add_trPr().append(OxmlElement("w:cantSplit"))
            for col_index in range(col_count):
                cell = row.cells[col_index]
                cell.text = row_data[col_index] if col_index < len(row_data) else ""
                cell.vertical_alignment = WD_CELL_VERTICAL_ALIGNMENT.TOP
                if len(boundaries) == col_count + 1:
                    ratio = max(0.03, (boundaries[col_index + 1] - boundaries[col_index]) / max(1, boundaries[-1] - boundaries[0]))
                    cell.width = Inches(6.45 * ratio)
                for paragraph in cell.paragraphs:
                    paragraph.paragraph_format.space_before = Pt(0)
                    paragraph.paragraph_format.space_after = Pt(0)
                    paragraph.paragraph_format.line_spacing = 1.0
                    for run in paragraph.runs:
                        run.font.size = Pt(8)
                cell_rows = content.get("cells", [])
                if row_index < len(cell_rows) and col_index < len(cell_rows[row_index]):
                    metadata = cell_rows[row_index][col_index]
                    if metadata.get("text", "").strip() and metadata.get("confidence", 0) < 55:
                        # Visually flag uncertain OCR instead of silently pretending it is exact.
                        shading = OxmlElement("w:shd")
                        shading.set(qn("w:fill"), "FFF2CC")
                        cell._tc.get_or_add_tcPr().append(shading)
            if row_index == 0:
                row._tr.get_or_add_trPr().append(OxmlElement("w:tblHeader"))



def image_to_bytes(image: Image.Image):
    output = io.BytesIO()
    image.save(output, format="JPEG", quality=95)
    return output.getvalue()


def _extract_upload_pages(filename: str, raw: bytes):
    pages = []
    if filename.lower().endswith(".pdf"):
        pdf = fitz.open(stream=raw, filetype="pdf")
        for page_index, page in enumerate(pdf, start=1):
            text = page.get_text("text").strip()
            tables = []
            words = []
            if not text or len(text) < 20:
                pix = page.get_pixmap(matrix=fitz.Matrix(2, 2), alpha=False)
                image = Image.open(io.BytesIO(pix.tobytes("png"))).convert("RGB")
                text, tables, words, _language = _ocr_image_layout(image)
            if not text.strip():
                raise HTTPException(422, f"No se detectó texto legible en la página {page_index} del PDF.")
            pages.append({"page": page_index, "text": text, "tables": tables, "words": words})
        return pages
    image = Image.open(io.BytesIO(raw))
    text, tables, words, _language = _ocr_image_layout(image)
    if not text.strip():
        raise HTTPException(422, f"No se detectó texto legible en {filename}. Prueba con más luz, enfoque y una fotografía tomada de frente.")
    return [{"page": 1, "text": text, "tables": tables, "words": words}]


@app.post("/api/pdf/preview")
async def pdf_preview(file: UploadFile = File(...), page: int = Query(1, ge=1)):
    if not file.filename or not file.filename.lower().endswith(".pdf"):
        raise HTTPException(415, "Se requiere un archivo PDF.")
    try:
        pdf = fitz.open(stream=await file.read(), filetype="pdf")
        if page > len(pdf):
            raise HTTPException(404, "La página solicitada no existe.")
        pix = pdf[page - 1].get_pixmap(matrix=fitz.Matrix(1.6, 1.6), alpha=False)
        png_bytes = pix.tobytes("png")
        return {
            "mime": "image/png",
            "size": len(png_bytes),
            "sha256": hashlib.sha256(png_bytes).hexdigest(),
            "data": base64.b64encode(png_bytes).decode("ascii"),
            "container": "base64",
            "integrity": "verified",
        }
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(400, f"No se pudo generar la vista previa del PDF: {exc}")


def office_file_json(output: io.BytesIO, filename: str, mime: str, required_parts: list[str]):
    raw = output.getvalue()
    try:
        with zipfile.ZipFile(io.BytesIO(raw), 'r') as archive:
            broken = archive.testzip()
            if broken:
                raise ValueError(f'CRC inválido en {broken}')
            missing = [part for part in required_parts if part not in archive.namelist()]
            if missing:
                raise ValueError(f'Faltan componentes: {missing}')
    except Exception as exc:
        raise HTTPException(500, f'El documento generado no superó la validación ZIP: {exc}')
    return {'filename': filename, 'mime': mime, 'size': len(raw), 'data': base64.b64encode(raw).decode('ascii'), 'container': 'zip', 'integrity': 'verified'}

@app.post("/api/convert/files")
async def convert_files(files: list[UploadFile] = File(...), format: str = Query("docx", pattern="^(docx|xlsx)$")):
    if not files:
        raise HTTPException(400, "Adjunta al menos un PDF o una imagen.")
    try:
        extracted = []
        for upload in files:
            filename = upload.filename or "documento"
            raw = await upload.read()
            if not (filename.lower().endswith(".pdf") or filename.lower().endswith((".jpg", ".jpeg", ".png", ".webp"))):
                raise HTTPException(415, f"Formato no compatible: {filename}")
            extracted.append((filename, _extract_upload_pages(filename, raw)))

        output = io.BytesIO()
        if format == "docx":
            document = Document()
            document.core_properties.title = "Documento convertido - Codex OCR Studio"
            for file_index, (filename, pages) in enumerate(extracted):
                if file_index:
                    document.add_page_break()
                document.add_heading(filename, level=1)
                for page_index, page in enumerate(pages):
                    if page_index:
                        document.add_page_break()
                    if len(pages) > 1:
                        document.add_heading(f"Página {page['page']}", level=2)
                    _docx_add_ocr_layout(document, page)
            document.save(output)
            filename = "codex-documento-convertido.docx"
            mime = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
        else:
            workbook = Workbook()
            sheet = workbook.active
            sheet.title = "Documento convertido"
            row_index = 1
            for filename, pages in extracted:
                sheet.cell(row=row_index, column=1, value=filename)
                row_index += 1
                for page in pages:
                    sheet.cell(row=row_index, column=1, value=f"Página {page['page']}")
                    row_index += 1
                    if page["tables"]:
                        for table_data in page["tables"]:
                            for table_row in table_data.get("rows", []):
                                for col_index, value in enumerate(table_row, start=1):
                                    sheet.cell(row=row_index, column=col_index, value=value or "")
                                row_index += 1
                    else:
                        for line in page["text"].splitlines():
                            if line.strip():
                                cells = re.split(r"\s{2,}|\t|\s*\|\s*", line.strip())
                                for col_index, value in enumerate(cells, start=1):
                                    sheet.cell(row=row_index, column=col_index, value=value)
                                row_index += 1
            for column_cells in sheet.columns:
                letter = column_cells[0].column_letter
                longest = max((len(str(cell.value or "")) for cell in column_cells), default=10)
                sheet.column_dimensions[letter].width = min(max(longest + 2, 12), 48)
            workbook.save(output)
            filename = "codex-documento-convertido.xlsx"
            mime = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
        required = (
            ["[Content_Types].xml", "word/document.xml"]
            if format == "docx"
            else ["[Content_Types].xml", "xl/workbook.xml", "xl/worksheets/sheet1.xml"]
        )
        # Match the JSON/Base64 contract expected by the Android and web clients.
        # Validate the Office ZIP package before transmitting any bytes.
        return office_file_json(output, filename, mime, required)
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(400, f"No se pudo convertir el documento: {exc}")


class EditedDocument(BaseModel):
    text: str = Field(min_length=1, max_length=1000000)
    title: str = Field(default="Documento editado", max_length=200)


def split_editable_rows(line: str):
    if "\t" in line:
        return [cell.strip() for cell in line.split("\t")]
    if "|" in line:
        return [cell.strip() for cell in line.strip("|").split("|")]
    if re.search(r"\s{2,}", line):
        return [cell.strip() for cell in re.split(r"\s{2,}", line) if cell.strip()]
    return None


@app.post("/api/export/docx")
def export_edited_docx(payload: EditedDocument):
    try:
        document = Document()
        document.core_properties.title = payload.title
        lines = payload.text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
        index = 0
        while index < len(lines):
            line = lines[index].strip()
            if not line:
                index += 1
                continue
            if re.match(r"^---\s*P[aá]gina\s+\d+\s*---$", line, re.IGNORECASE):
                document.add_page_break()
                index += 1
                continue
            cells = split_editable_rows(line)
            if cells and len(cells) > 1:
                table_lines = []
                while index < len(lines):
                    row = split_editable_rows(lines[index].strip())
                    if not row or len(row) < 2:
                        break
                    table_lines.append(row)
                    index += 1
                width = max(len(row) for row in table_lines)
                table = document.add_table(rows=0, cols=width)
                table.style = "Table Grid"
                for row_data in table_lines:
                    row = table.add_row().cells
                    for col, value in enumerate(row_data):
                        row[col].text = value
                continue
            if len(line) <= 90 and (line.isupper() or line.endswith(":")):
                document.add_heading(line.rstrip(":"), level=2)
            else:
                document.add_paragraph(line)
            index += 1
        output = io.BytesIO()
        document.save(output)
        return office_file_json(output, "codex-documento-editado.docx", "application/vnd.openxmlformats-officedocument.wordprocessingml.document", ["[Content_Types].xml", "word/document.xml"])
    except Exception as e:
        raise HTTPException(400, f"No se pudo generar Word: {e}")


@app.post("/api/export/xlsx")
def export_edited_xlsx(payload: EditedDocument):
    try:
        workbook = Workbook()
        sheet = workbook.active
        sheet.title = "Documento editado"
        lines = payload.text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
        row_index = 1
        for line in lines:
            cleaned = line.strip()
            if not cleaned:
                continue
            if re.match(r"^---\\s*P[aá]gina\\s+\\d+\\s*---$", cleaned, re.IGNORECASE):
                row_index += 1
                continue
            cells = split_editable_rows(cleaned) or [cleaned]
            for col_index, value in enumerate(cells, start=1):
                sheet.cell(row=row_index, column=col_index, value=value)
            row_index += 1
        for column_cells in sheet.columns:
            letter = column_cells[0].column_letter
            longest = max((len(str(cell.value or "")) for cell in column_cells), default=10)
            sheet.column_dimensions[letter].width = min(max(longest + 2, 12), 48)
        output = io.BytesIO()
        workbook.save(output)
        return office_file_json(output, "codex-documento-editado.xlsx", "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", ["[Content_Types].xml", "xl/workbook.xml", "xl/worksheets/sheet1.xml"])
    except Exception as e:
        raise HTTPException(400, f"No se pudo generar Excel: {e}")


# Layout-preserving PDF text editing API
from .pdf_editable import router as editable_pdf_router
app.include_router(editable_pdf_router)
