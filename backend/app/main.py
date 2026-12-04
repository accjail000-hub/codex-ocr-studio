from fastapi import FastAPI, UploadFile, File, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from PIL import Image, ImageOps
import pytesseract, io, os, re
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

@app.post("/api/ocr/image")
async def ocr_image(file: UploadFile = File(...), lang: str = "spa"):
    raw = await file.read()
    try:
        # Validate actual image bytes rather than relying on Android's MIME type.
        im = Image.open(io.BytesIO(raw))
        im.load()
        im = ImageOps.exif_transpose(im).convert("RGB")
        if im.width < 1200:
            scale = min(3.0, 1200 / max(im.width, 1))
            im = im.resize((int(im.width * scale), int(im.height * scale)), Image.Resampling.LANCZOS)
        gray = ImageOps.grayscale(im)
        gray = ImageOps.autocontrast(gray)
        # OCR with the requested language, then a robust alternate page segmentation.
        installed = set(pytesseract.get_languages(config=""))
        ocr_lang = lang if lang in installed else ("spa" if "spa" in installed else "eng")
        configs = ["--oem 3 --psm 6", "--oem 3 --psm 11"]
        text = ""
        for config in configs:
            candidate = pytesseract.image_to_string(gray, lang=ocr_lang, config=config).strip()
            if len(candidate) > len(text):
                text = candidate
            if len(text) >= 8:
                break
        data = pytesseract.image_to_data(gray, lang=ocr_lang, config="--oem 3 --psm 6", output_type=pytesseract.Output.DICT)
        words = [
            {"text": t.strip(), "x": int(data["left"][i]), "y": int(data["top"][i]),
             "width": int(data["width"][i]), "height": int(data["height"][i]),
             "confidence": float(data["conf"][i])}
            for i, t in enumerate(data["text"]) if t.strip()
        ]
        if not text:
            raise HTTPException(422, "No se detectó texto en la imagen. Prueba con una imagen más nítida.")
        return {"text": text, "words": words, "width": im.width, "height": im.height, "language": ocr_lang}
    except HTTPException:
        raise
    except pytesseract.TesseractNotFoundError:
        raise HTTPException(503, "Tesseract no está instalado en el servidor.")
    except Exception as e:
        raise HTTPException(400, f"No se pudo leer la imagen: {e}")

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
        output.seek(0)
        return StreamingResponse(output, media_type=mime, headers={"Content-Disposition": f'attachment; filename="{filename}"'})
    except Exception as e:
        raise HTTPException(400, f"Conversión fallida: {e}")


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
        output.seek(0)
        return StreamingResponse(
            output,
            media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            headers={"Content-Disposition": 'attachment; filename="codex-documento-editado.docx"'},
        )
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
        output.seek(0)
        return StreamingResponse(
            output,
            media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            headers={"Content-Disposition": 'attachment; filename="codex-documento-editado.xlsx"'},
        )
    except Exception as e:
        raise HTTPException(400, f"No se pudo generar Excel: {e}")
