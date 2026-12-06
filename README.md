# PixelRead — AI-Powered Intelligent PDF Search Engine

**PixelRead** is a full-stack web application that lets you upload large, multi-page, and scanned PDF documents and search inside them instantly using **hybrid native text extraction**, **OCR (Optical Character Recognition)**, and **Gemini AI document understanding**.

---

## Intention & Purpose

Traditional PDF search (`Ctrl + F`) fails on scanned documents, receipts, invoices, screenshots, tables saved as images, and mixed-content PDFs—skipping over image-embedded text and forcing people to manually scroll through hundreds of pages to find a single invoice number, date, or clause.

**PixelRead is built to solve that gap:**
- **Make every word searchable:** Automatically combines native selectable PDF text extraction with OCR for scanned pages, receipts, invoices, screenshots, and mixed-content PDFs into one unified search index.
- **Turn static archives into instant answers:** Go beyond exact keywords—ask natural-language questions across one or multiple PDFs using Gemini AI Q&A and receive grounded answers with clickable page citations.
- **Eliminate manual document hunting:** Designed for students, researchers, operations teams, legal reviewers, and finance workflows handling large reports, scanned bills, contracts, and mixed archives up to **500 MB**.
- **Flexible by design:** Includes both a **zero-setup standalone browser app** (`index.html`) and a **production Python FastAPI backend** (`backend/`) for large files, persistent indexing, and secure server-side API keys.

---

## Key Features

- **Large & Multi-PDF Upload:** Drag-and-drop multiple PDFs up to **500 MB** via chunked streaming uploads, live progress tracking, and non-blocking background indexing (never freezes the UI).
- **Graceful File Handling:** Safely detects and reports corrupted, unreadable, empty, or password-protected/encrypted PDFs.
- **Hybrid Text Extraction Engine:**
  - **Native Extraction:** Uses **PyMuPDF (`fitz`)** on the backend (or **PDF.js** in standalone mode) to extract selectable text while preserving page numbers.
  - **Smart OCR Pipeline:** Detects image-only/scanned pages (and optionally mixed pages with **Deep Mixed-Page OCR**) and runs OCR via **PaddleOCR → Tesseract OCR → Gemini Vision OCR** (backend) or **Gemini Vision → Tesseract.js** (standalone).
- **Three Search Modes:**
  - **Hybrid AI:** Combines instant full-text search (**SQLite FTS5 + BM25** ranking) with grounded Gemini AI answers.
  - **Exact / Keyword:** Fast local keyword matching with highlighted snippets—works even offline or without an API key.
  - **Ask AI:** Natural-language Q&A across uploaded documents with clickable `[S1]`, `[S2]` page citations.
- **Interactive Page Inspector:** View rendered PDF pages, filter matches by document or source (**Native vs. OCR**), compare Native vs. OCR text side-by-side, copy extracted text, or trigger **↻ Re-OCR Page** on demand.
- **Built-In Sample Mixed PDF:** Generate a 3-page test PDF with one click to verify native extraction, pure scanned-invoice OCR, and mixed-page image OCR immediately.

---

## Project Structure

```text
pixelread/
├── index.html                  # Standalone browser-only website (PDF.js + Tesseract.js)
├── css/styles.css              # Standalone UI styles
├── js/app.js                   # Standalone client-side extraction & search engine
├── backend/
│   ├── app/
│   │   ├── main.py             # FastAPI server, streaming uploads, search & viewer APIs
│   │   ├── extractor.py        # Hybrid PyMuPDF + PaddleOCR / Tesseract / Gemini Vision OCR
│   │   ├── database.py         # Persistent SQLite + FTS5 full-text search (BM25)
│   │   ├── ai_service.py       # Server-side Gemini AI Q&A & Vision OCR
│   │   ├── sample_pdf.py       # 3-page mixed native + scanned sample PDF generator
│   │   └── config.py           # Environment configuration
│   ├── frontend/index.html     # Web UI served by the FastAPI backend
│   ├── requirements.txt        # Core Python dependencies
│   └── requirements-paddle.txt # Optional PaddleOCR dependencies
├── .env.example                # Environment variable template
├── Dockerfile                  # Production container (includes Tesseract OCR)
├── docker-compose.yml          # Local Docker Compose setup
├── start.bat                   # Windows launcher
└── start.sh                    # macOS / Linux launcher
```

---

## Quick Start (Local Development)

### 1. Configure Your Gemini API Key
1. Create a key at [Google AI Studio](https://aistudio.google.com/api-keys).
2. Create a `.env` file in the project root (copy `.env.example`) and add your key:
   ```env
   GEMINI_API_KEY=AIzaSyYourRealKeyHere
   GEMINI_MODEL=gemini-4-hydrogen
   OCR_ENGINE=auto
   OCR_LANGUAGES=eng
   MAX_UPLOAD_MB=500
   MAX_WORKERS=2
   ```
   *(You can also enter or override your API key anytime inside the web UI via **⚙ Settings & API Key**.)*

### 2. Run the Full-Stack App (Recommended)

#### Windows (PowerShell / Antigravity Terminal)
```powershell
cd "path\to\pixelread"
python -m pip install -r backend\requirements.txt
python -m uvicorn backend.app.main:app --host 0.0.0.0 --port 8000 --reload
```
> **Note:** Using `python -m pip` and `python -m uvicorn` avoids Windows Device Guard blocks on `.venv\Scripts\*.exe` wrappers. If your machine allows virtual environments, you can also run `.\start.bat`.

#### macOS / Linux
```bash
chmod +x start.sh
./start.sh
```

#### Docker (Includes Tesseract OCR Pre-Installed)
```bash
cp .env.example .env
docker compose up --build
```

Open **`http://localhost:8000`** in your browser. Press **`Ctrl + C`** in the terminal to stop the server.

### 3. Run the Standalone Frontend Only (Zero Python Installs)
```powershell
python -m http.server 5500
```
Open **`http://localhost:5500`** in your browser. All PDF parsing and Tesseract.js OCR run locally inside the browser tab.

---

## Testing Immediately

1. Open the app and confirm the top-right badge shows **Backend + Gemini AI Ready** (green).
2. Click **`+ Load Sample Mixed PDF`** and wait a few seconds until the status shows **Indexed**.
3. Run these test queries:
   - `Ananya Sharma` — matches **Page 1** (native selectable PDF text).
   - `INV-90421` or `What is the total amount for Apex Robotics?` — matches **Page 2** (`$14,850.00`, extracted via OCR from a rasterized image-only invoice).
   - `TRK-IND-559012` — matches **Page 3** (extracted from an embedded courier receipt graphic via Deep Mixed-Page OCR).

---

## Deploying Live

### Option A: Deploy Full-Stack on Render (Docker)
1. Ensure the final line of `Dockerfile` binds to Render's dynamic port:
   ```dockerfile
   CMD ["sh", "-c", "uvicorn backend.app.main:app --host 0.0.0.0 --port ${PORT:-8000}"]
   ```
2. Push this repository to GitHub (`.gitignore` automatically excludes `.env` and `data/`).
3. On [Render](https://render.com), click **New + → Web Service**, connect your GitHub repo, choose **Docker**, and set these environment variables:
   - `GEMINI_API_KEY` = your API key
   - `GEMINI_MODEL` = `gemini-4-hydrogen` *(or `gemini-3.5-flash-lite`)*
   - `OCR_ENGINE` = `auto`
4. Click **Deploy Web Service**.

### Option B: Deploy Standalone Frontend on Netlify Drop
Copy only `index.html`, `css/`, and `js/` into a clean folder and drag it onto [Netlify Drop](https://app.netlify.com/drop) for an instant public URL.

---

## Troubleshooting

| Issue | Fix |
| --- | --- |
| **`Gemini API (400): API key not valid`** | Confirm your key starts with `AIzaSy` with no quotes/spaces in `.env`, click **Clear Key** in **⚙ Settings & API Key** if an old value is cached, and restart Uvicorn. |
| **`Gemini API (404): model no longer available`** | Update `GEMINI_MODEL` in `.env` to a current model such as `gemini-4-hydrogen`, `gemini-3.8-flash`, or `gemini-3.5-flash-lite`, then restart Uvicorn. |
| **`Gemini API (503): high demand`** | Temporary traffic spike on Google's servers—retry after a few seconds or switch `GEMINI_MODEL` to another active Gemini model. |
| **Scanned page shows no OCR text** | Ensure either **Tesseract OCR** is installed locally or a valid **Gemini API Key** is configured, then open the page and click **↻ Re-OCR Page**. |
| **Windows Device Guard blocks `pip.exe`** | Run `python -m pip install -r backend\requirements.txt` and `python -m uvicorn backend.app.main:app --host 0.0.0.0 --port 8000 --reload` instead of `start.bat`. |