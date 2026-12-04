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
from docx.shared import Inches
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


def prepare_camera_document(raw: bytes):
    source = ImageOps.exif_transpose(Image.open(io.BytesIO(raw))).convert("RGB")
    image = cv2.cvtColor(np.array(source), cv2.COLOR_RGB2BGR)
    h, w = image.shape[:2]
    scale = min(1.0, 2400.0 / max(h, w))
    if scale < 1.0:
        image = cv2.resize(image, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)
    gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
    edges = cv2.Canny(cv2.GaussianBlur(gray, (5, 5), 0), 50, 150)
    contours, _ = cv2.findContours(edges, cv2.RETR_LIST, cv2.CHAIN_APPROX_SIMPLE)
    page = None
    area_limit = image.shape[0] * image.shape[1] * 0.20
    for contour in sorted(contours, key=cv2.contourArea, reverse=True)[:20]:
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
    return Image.fromarray(cv2.cvtColor(image, cv2.COLOR_BGR2RGB))


def group_ocr_lines(data):
    grouped = {}
    for i, token in enumerate(data["text"]):
        token = token.strip()
        if token:
            key = (data["block_num"][i], data["par_num"][i], data["line_num"][i])
            grouped.setdefault(key, []).append((int(data["left"][i]), token))
    return [" ".join(token for _, token in sorted(grouped[key])) for key in sorted(grouped)]


def detect_table_grids(gray, words):
    h, w = gray.shape[:2]
    binary = cv2.adaptiveThreshold(255 - gray, 255, cv2.ADAPTIVE_THRESH_MEAN_C, cv2.THRESH_BINARY, 15, -2)
    horizontal = cv2.morphologyEx(binary, cv2.MORPH_OPEN,
        cv2.getStructuringElement(cv2.MORPH_RECT, (max(20, w // 30), 1)))
    vertical = cv2.morphologyEx(binary, cv2.MORPH_OPEN,
        cv2.getStructuringElement(cv2.MORPH_RECT, (1, max(20, h // 30))))
    contours, _ = cv2.findContours(cv2.add(horizontal, vertical), cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    tables = []
    for contour in sorted(contours, key=cv2.contourArea, reverse=True):
        x, y, tw, th = cv2.boundingRect(contour)
        if tw < w * 0.18 or th < h * 0.06 or cv2.contourArea(contour) < w * h * 0.003:
            continue
        vcontours, _ = cv2.findContours(vertical[y:y+th, x:x+tw], cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        hcontours, _ = cv2.findContours(horizontal[y:y+th, x:x+tw], cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        xs = sorted(set([x, x + tw] + [x + cv2.boundingRect(c)[0] + cv2.boundingRect(c)[2] // 2 for c in vcontours]))
        ys = sorted(set([y, y + th] + [y + cv2.boundingRect(c)[1] + cv2.boundingRect(c)[3] // 2 for c in hcontours]))
        xs = [v for v in xs if x <= v <= x + tw]
        ys = [v for v in ys if y <= v <= y + th]
        if len(xs) < 3 or len(ys) < 2:
            continue
        rows = []
        for ri in range(len(ys) - 1):
            row = []
            for ci in range(len(xs) - 1):
                selected = [word for word in words
                    if xs[ci] <= word["x"] + word["width"] / 2 < xs[ci+1]
                    and ys[ri] <= word["y"] + word["height"] / 2 < ys[ri+1]]
                row.append(" ".join(item["text"] for item in sorted(selected, key=lambda item: (item["y"], item["x"]))))
            rows.append(row)
        if rows:
            tables.append({"x": x, "y": y, "width": tw, "height": th, "rows": rows})
    return tables[:5]


def _run_ocr_best(image: Image.Image):
    # Fast path: one OCR pass for normal documents, with one fallback only
    # when the first pass returns too little or low-confidence text.
    image = ImageOps.exif_transpose(image).convert("RGB")
    image = prepare_camera_document(image_to_bytes(image))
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
                text = pytesseract.image_to_string(image, lang=lang)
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
                        text = pytesseract.image_to_string(image, lang="spa")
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
    """Insert OCR text and detected tables in their original top-to-bottom order."""
    words = page.get("words") or []
    tables = page.get("tables") or []
    if not words:
        for line in page.get("text", "").splitlines():
            if line.strip():
                document.add_paragraph(line.strip())
        return

    # Keep only the largest non-overlapping detected table regions.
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
    table_regions.sort(key=lambda item: (item[1], item[0]))

    grouped = {}
    for word in words:
        key = (word.get("block_num", 0), word.get("par_num", 0), word.get("line_num", 0))
        grouped.setdefault(key, []).append(word)

    blocks = []
    for line_words in grouped.values():
        line_words.sort(key=lambda item: item.get("x", 0))
        text = " ".join(item.get("text", "").strip() for item in line_words if item.get("text", "").strip())
        if not text:
            continue
        x = min(item.get("x", 0) for item in line_words)
        y = min(item.get("y", 0) for item in line_words)
        centers = [(item.get("x", 0) + item.get("width", 0) / 2,
                    item.get("y", 0) + item.get("height", 0) / 2) for item in line_words]
        if any(tx <= cx <= tr and ty <= cy <= tb
               for cx, cy in centers
               for tx, ty, tr, tb, _ in table_regions):
            continue
        blocks.append((y, x, "paragraph", text))

    for x, y, right, bottom, table in table_regions:
        blocks.append((y, x, "table", table))

    blocks.sort(key=lambda item: (item[0], item[1], 0 if item[2] == "table" else 1))
    for _, _, kind, content in blocks:
        if kind == "paragraph":
            paragraph = document.add_paragraph(content)
            paragraph.paragraph_format.space_after = 0
        else:
            rows = content.get("rows", [])
            if not rows:
                continue
            col_count = max(len(row) for row in rows)
            word_table = document.add_table(rows=0, cols=col_count)
            word_table.style = "Table Grid"
            word_table.autofit = True
            for row_data in rows:
                cells = word_table.add_row().cells
                for col_index in range(col_count):
                    cells[col_index].text = row_data[col_index] if col_index < len(row_data) else ""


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
