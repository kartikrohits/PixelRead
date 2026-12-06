import os
import re
import uuid
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from pathlib import Path
from typing import List, Optional

from fastapi import Depends, FastAPI, File, Form, Header, HTTPException, Query, Request, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, Response
from pydantic import BaseModel

from .ai_service import answer_question_with_gemini, resolve_api_key
from .config import (
    BASE_DIR,
    DEFAULT_OCR_ENGINE,
    GEMINI_MODEL,
    MAX_UPLOAD_BYTES,
    MAX_UPLOAD_MB,
    MAX_WORKERS,
    UPLOAD_DIR,
)
from .database import (
    create_document,
    delete_document,
    get_document,
    get_page,
    get_top_pages_for_context,
    init_db,
    list_documents,
    search_pages,
)
from .extractor import (
    check_available_ocr_engines,
    extract_single_page,
    process_document_background,
    render_page_png,
)
from .sample_pdf import generate_sample_mixed_pdf

executor = ThreadPoolExecutor(max_workers=MAX_WORKERS)
FRONTEND_DIR = BASE_DIR / "backend" / "frontend"
FRONTEND_FILE = FRONTEND_DIR / "index.html"
USER_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")


def get_user_id(request: Request) -> str:
    """Extract and validate per-browser user ID from header or query param."""
    raw = (request.headers.get("X-User-ID") or request.query_params.get("user_id") or "").strip()
    if not raw:
        raise HTTPException(
            status_code=400,
            detail="Missing X-User-ID header or user_id query parameter.",
        )
    sanitized = re.sub(r"[^A-Za-z0-9_-]", "", raw)[:64]
    if not sanitized or sanitized != raw or not USER_ID_RE.match(sanitized):
        raise HTTPException(
            status_code=400,
            detail="Invalid user ID. Only alphanumeric, hyphen, and underscore characters (max 64) are allowed.",
        )
    return sanitized


@asynccontextmanager
async def lifespan(_app: FastAPI):
    init_db()
    yield
    executor.shutdown(wait=False)


app = FastAPI(
    title="PixelRead — Intelligent PDF Search Engine",
    version="1.0.0",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


class SearchRequest(BaseModel):
    query: str
    mode: str = "hybrid"  # hybrid | keyword | ai
    doc_id: Optional[str] = "all"
    source_filter: str = "all"  # all | native | ocr
    limit: int = 30


class ReOcrRequest(BaseModel):
    ocr_engine: str = "auto"


@app.get("/")
def serve_frontend():
    if FRONTEND_FILE.exists():
        return FileResponse(str(FRONTEND_FILE))
    return {"message": "PixelRead backend is running. Frontend file not found."}


@app.get("/manifest.json")
def serve_manifest():
    manifest_file = FRONTEND_DIR / "manifest.json"
    if not manifest_file.is_file():
        raise HTTPException(status_code=404, detail="Manifest not found.")
    return FileResponse(str(manifest_file), media_type="application/manifest+json")


@app.get("/sw.js")
def serve_service_worker():
    sw_file = FRONTEND_DIR / "sw.js"
    if not sw_file.is_file():
        raise HTTPException(status_code=404, detail="Service worker not found.")
    return FileResponse(str(sw_file), media_type="application/javascript")


@app.get("/icons/{filename}")
def serve_icon(filename: str):
    if filename != Path(filename).name or not filename.lower().endswith(".png"):
        raise HTTPException(status_code=404, detail="Icon not found.")
    icon_file = FRONTEND_DIR / "icons" / filename
    if not icon_file.is_file():
        raise HTTPException(status_code=404, detail="Icon not found.")
    return FileResponse(str(icon_file), media_type="image/png")


@app.get("/.well-known/assetlinks.json")
def serve_assetlinks():
    assetlinks_file = FRONTEND_DIR / "assetlinks.json"
    if assetlinks_file.is_file():
        return FileResponse(str(assetlinks_file), media_type="application/json")
    return JSONResponse(content=[], media_type="application/json")


@app.get("/api/health")
def health(x_gemini_api_key: Optional[str] = Header(default=None)):
    engines = check_available_ocr_engines()
    engines["gemini_vision"] = bool(resolve_api_key(x_gemini_api_key))
    return {
        "status": "ok",
        "max_upload_mb": MAX_UPLOAD_MB,
        "default_ocr_engine": DEFAULT_OCR_ENGINE,
        "gemini_model": GEMINI_MODEL,
        "gemini_configured": bool(resolve_api_key(x_gemini_api_key)),
        "available_engines": engines,
    }


@app.get("/api/documents")
def api_list_documents(user_id: str = Depends(get_user_id)):
    return {"documents": list_documents(user_id)}


@app.post("/api/documents/upload")
async def api_upload_documents(
    files: List[UploadFile] = File(...),
    ocr_engine: str = Form(default=DEFAULT_OCR_ENGINE),
    deep_ocr: bool = Form(default=False),
    x_gemini_api_key: Optional[str] = Header(default=None),
    user_id: str = Depends(get_user_id),
):
    user_upload_dir = UPLOAD_DIR / user_id
    user_upload_dir.mkdir(parents=True, exist_ok=True)

    uploaded = []
    for upload in files:
        filename = upload.filename or "document.pdf"
        if not filename.lower().endswith(".pdf"):
            raise HTTPException(
                status_code=400,
                detail=f"Unsupported file type for '{filename}'. Only PDF files are supported.",
            )

        doc_id = uuid.uuid4().hex[:12]
        safe_name = f"{doc_id}_{Path(filename).name}"
        dest_path = user_upload_dir / safe_name

        total_bytes = 0
        try:
            with open(dest_path, "wb") as out:
                while True:
                    chunk = await upload.read(1024 * 1024)  # 1 MB streaming chunks
                    if not chunk:
                        break
                    total_bytes += len(chunk)
                    if total_bytes > MAX_UPLOAD_BYTES:
                        out.close()
                        dest_path.unlink(missing_ok=True)
                        raise HTTPException(
                            status_code=413,
                            detail=f"'{filename}' exceeds the {MAX_UPLOAD_MB} MB upload limit.",
                        )
                    out.write(chunk)
        finally:
            await upload.close()

        record = create_document(
            doc_id=doc_id,
            filename=filename,
            file_path=str(dest_path),
            file_size=total_bytes,
            user_id=user_id,
            ocr_engine=ocr_engine,
            deep_ocr=deep_ocr,
        )
        executor.submit(
            process_document_background,
            doc_id,
            user_id,
            ocr_engine,
            deep_ocr,
            x_gemini_api_key,
        )
        uploaded.append(record)

    return {"documents": uploaded}


@app.post("/api/documents/sample")
def api_load_sample_pdf(
    ocr_engine: str = Query(default=DEFAULT_OCR_ENGINE),
    deep_ocr: bool = Query(default=True),
    x_gemini_api_key: Optional[str] = Header(default=None),
    user_id: str = Depends(get_user_id),
):
    user_upload_dir = UPLOAD_DIR / user_id
    user_upload_dir.mkdir(parents=True, exist_ok=True)

    doc_id = uuid.uuid4().hex[:12]
    filename = "PixelRead_Sample_Mixed_Report.pdf"
    dest_path = user_upload_dir / f"{doc_id}_{filename}"
    generate_sample_mixed_pdf(str(dest_path))
    file_size = dest_path.stat().st_size

    record = create_document(
        doc_id=doc_id,
        filename=filename,
        file_path=str(dest_path),
        file_size=file_size,
        user_id=user_id,
        ocr_engine=ocr_engine,
        deep_ocr=deep_ocr,
    )
    executor.submit(
        process_document_background,
        doc_id,
        user_id,
        ocr_engine,
        deep_ocr,
        x_gemini_api_key,
    )
    return {"document": record}


@app.delete("/api/documents/{doc_id}")
def api_delete_document(doc_id: str, user_id: str = Depends(get_user_id)):
    doc = delete_document(doc_id, user_id)
    if not doc:
        raise HTTPException(status_code=404, detail="Document not found.")
    try:
        if os.path.exists(doc["file_path"]):
            os.remove(doc["file_path"])
    except OSError:
        pass
    return {"deleted": doc_id}


@app.get("/api/documents/{doc_id}/pages/{page_number}")
def api_get_page(doc_id: str, page_number: int, user_id: str = Depends(get_user_id)):
    page = get_page(doc_id, page_number, user_id)
    if not page:
        raise HTTPException(status_code=404, detail="Page not found or still processing.")
    return page


@app.get("/api/documents/{doc_id}/pages/{page_number}/image")
def api_get_page_image(
    doc_id: str,
    page_number: int,
    dpi: int = Query(default=150, ge=72, le=300),
    user_id: str = Depends(get_user_id),
):
    doc = get_document(doc_id, user_id)
    if not doc:
        raise HTTPException(status_code=404, detail="Document not found.")
    try:
        png_bytes = render_page_png(doc["file_path"], page_number, dpi=dpi)
        return Response(content=png_bytes, media_type="image/png")
    except IndexError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Failed to render page: {exc}")


@app.post("/api/documents/{doc_id}/pages/{page_number}/reocr")
def api_reocr_page(
    doc_id: str,
    page_number: int,
    payload: ReOcrRequest,
    x_gemini_api_key: Optional[str] = Header(default=None),
    user_id: str = Depends(get_user_id),
):
    try:
        result = extract_single_page(
            doc_id=doc_id,
            page_number=page_number,
            user_id=user_id,
            ocr_engine=payload.ocr_engine,
            force_ocr=True,
            api_key=x_gemini_api_key,
        )
        return result
    except FileNotFoundError:
        raise HTTPException(status_code=404, detail="Document not found.")
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Re-OCR failed: {exc}")


@app.post("/api/search")
def api_search(
    req: SearchRequest,
    x_gemini_api_key: Optional[str] = Header(default=None),
    user_id: str = Depends(get_user_id),
):
    query = req.query.strip()
    if not query:
        return {"results": [], "ai": None}

    keyword_results = search_pages(
        query=query,
        user_id=user_id,
        doc_id=req.doc_id,
        source_filter=req.source_filter,
        limit=req.limit,
    )

    ai_response = None
    if req.mode in ("hybrid", "ai"):
        context = (
            keyword_results[:8]
            if keyword_results
            else get_top_pages_for_context(user_id=user_id, doc_id=req.doc_id, limit=8)
        )
        ai_response = answer_question_with_gemini(
            query=query,
            context_pages=context,
            api_key=x_gemini_api_key,
        )

    return {
        "query": query,
        "mode": req.mode,
        "results": keyword_results,
        "ai": ai_response,
    }
