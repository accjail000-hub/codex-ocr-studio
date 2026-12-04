# Codex OCR Studio
CodexDigital-Perú · React + Vite frontend, FastAPI OCR backend, Capacitor Android.

## Current capabilities
- Image OCR (Spanish) with editable text and TXT export.
- PDF text extraction and page-by-page OCR for scanned PDFs.
- PDF to DOCX conversion; layout-aware for text PDFs and OCR text fallback for scanned pages.
- PDF to XLSX conversion with extracted text organized into spreadsheet rows.
- Edit recognized text before exporting it as DOCX, XLSX or TXT.
- Tab-separated, pipe-separated and multi-space rows are converted into editable Word tables or Excel columns.
- Android debug APK workflow and Render Docker backend.

## Editing and export
1. Import an image or PDF and run text recognition.
2. Correct the recognized text in the editor.
3. For a table, separate columns with tabs or vertical bars (|) and keep each row on its own line.
4. Export the edited content to Word or Excel. Word export recognizes simple headings and table rows.

## Run locally
Backend: install backend/requirements.txt, then run uvicorn app.main:app --reload from backend.
Frontend: cd frontend && npm install && npm run dev.
Set VITE_API_URL to the backend API base URL.

## Conversion notes
A PDF does not always contain its original Word/Excel structure. DOCX conversion attempts to preserve layout, while scanned pages use OCR and editable text paragraphs. Excel export organizes extracted text into rows; review complex tables and formatting after conversion.

## Android APK
Pushes to main trigger GitHub Actions. Download the debug APK from Actions → workflow run → Artifacts. This is a debug APK; Play Store publishing requires a signed release build.
