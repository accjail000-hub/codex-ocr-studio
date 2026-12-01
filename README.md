# Codex OCR Studio
CodexDigital-Perú · React + Vite frontend, FastAPI OCR backend, Capacitor Android.

## MVP scope
- Responsive document workspace
- Image upload and Spanish OCR via Tesseract API
- Editable recognized text and TXT export
- Android wrapper and automated debug APK build
- Render Docker backend configuration

## Run locally
Backend: install `backend/requirements.txt`, then run `uvicorn app.main:app --reload` from backend.
Frontend: `cd frontend && npm install && npm run dev`.
Set `VITE_API_URL` in frontend environment to the API base URL.

## Android APK
Push to main triggers GitHub Actions. Download the debug APK from Actions → workflow run → Artifacts.
This is a debug APK; Play Store publishing needs signed release configuration.

PDF multipage rendering, page-layout OCR editing, background reconstruction, font matching and PDF export are planned phases. OCR cannot guarantee exact original font recovery.
