# Codex OCR Studio
CodexDigital-Perú · React + Vite frontend, FastAPI OCR backend, Capacitor Android.

## Current capabilities
- Image OCR (Spanish) with editable text and TXT export.
- PDF text extraction and page-by-page OCR for scanned PDFs.
- PDF to editable DOCX conversion; uses layout-aware conversion for text PDFs and OCR text fallback for scanned pages.
- PDF to XLSX conversion, placing extracted lines in editable spreadsheet cells.
- Android debug APK workflow and Render Docker backend.

## Run locally
Backend: install `backend/requirements.txt`, then run `uvicorn app.main:app --reload` from backend.
Frontend: `cd frontend && npm install && npm run dev`.
Set `VITE_API_URL` to the backend API base URL.

## Conversion notes
A PDF does not always contain its original Word/Excel structure. DOCX conversion attempts to preserve layout, while scanned pages use OCR and editable text paragraphs. Excel export extracts text lines and splits obvious tabular delimiters; it is a useful starting workbook, not guaranteed automatic semantic table recognition. Review the converted file before relying on it.

## Android APK
Pushes to main trigger GitHub Actions. Download the debug APK from Actions → workflow run → Artifacts. This is a debug APK; Play Store publishing requires a signed release build.
