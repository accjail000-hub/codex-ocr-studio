from fastapi import FastAPI, UploadFile, File, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import StreamingResponse
from PIL import Image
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

@app.get("/health")
def health():
    return {"status": "ok", "service": "codex-ocr-studio", "features": ["image-ocr", "pdf-ocr", "pdf-to-docx", "pdf-to-xlsx"]}

@app.post("/api/ocr/image")
async def ocr_image(file: UploadFile = File(...), lang: str = "spa"):
    if not file.content_type or not file.content_type.startswith("image/"):
        raise HTTPException(415, "Upload an image")
    try:
        im = Image.open(io.BytesIO(await file.read())).convert("RGB")
        text = pytesseract.image_to_string(im, lang=lang)
        data = pytesseract.image_to_data(im, lang=lang, output_type=pytesseract.Output.DICT)
        words = [
            {"text": t.strip(), "x": int(data["left"][i]), "y": int(data["top"][i]),
             "width": int(data["width"][i]), "height": int(data["height"][i]),
             "confidence": float(data["conf"][i])}
            for i, t in enumerate(data["text"]) if t.strip()
        ]
        return {"text": text, "words": words, "width": im.width, "height": im.height}
    except pytesseract.TesseractNotFoundError:
        raise HTTPException(503, "Tesseract unavailable")
    except Exception as e:
        raise HTTPException(400, str(e))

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
                        cells = re.split(r"\\s{2,}|\\t|\\s*\\|\\s*", cleaned)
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
