import io
import logging
import threading
from typing import Dict, Optional, Tuple

import fitz  # PyMuPDF
from PIL import Image

from .ai_service import ocr_image_with_gemini, resolve_api_key
from .config import DEFAULT_OCR_ENGINE, MIN_NATIVE_CHARS_FOR_SKIP_OCR, OCR_LANGUAGES
from .database import get_document, update_document, upsert_page

logger = logging.getLogger("pixelread.extractor")

_paddle_instance = None
_paddle_lock = threading.Lock()


def check_available_ocr_engines() -> Dict[str, bool]:
    engines = {
        "pymupdf": True,
        "tesseract": False,
        "paddle": False,
        "gemini_vision": bool(resolve_api_key()),
    }
    try:
        import pytesseract
        pytesseract.get_tesseract_version()
        engines["tesseract"] = True
    except Exception:
        engines["tesseract"] = False

    try:
        import paddleocr  # noqa: F401
        engines["paddle"] = True
    except Exception:
        engines["paddle"] = False

    return engines


def _get_paddle_ocr():
    global _paddle_instance
    if _paddle_instance is not None:
        return _paddle_instance
    with _paddle_lock:
        if _paddle_instance is None:
            from paddleocr import PaddleOCR
            _paddle_instance = PaddleOCR(use_angle_cls=True, lang="en", show_log=False)
    return _paddle_instance


def _ocr_with_tesseract(image_bytes: bytes, lang: str = OCR_LANGUAGES) -> str:
    import pytesseract
    img = Image.open(io.BytesIO(image_bytes))
    return pytesseract.image_to_string(img, lang=lang).strip()


def _ocr_with_paddle(image_bytes: bytes) -> str:
    import numpy as np
    img = Image.open(io.BytesIO(image_bytes)).convert("RGB")
    ocr = _get_paddle_ocr()
    result = ocr.ocr(np.array(img), cls=True)
    lines = []
    if result:
        for block in result:
            if not block:
                continue
            for item in block:
                if item and len(item) >= 2 and item[1]:
                    text = item[1][0]
                    if text:
                        lines.append(str(text))
    return "\n".join(lines).strip()


def run_ocr_on_image(
    image_bytes: bytes,
    preferred_engine: str = "auto",
    api_key: Optional[str] = None,
) -> Tuple[str, str]:
    """
    Run OCR using preferred engine with graceful fallback chain:
    auto -> paddle -> tesseract -> gemini_vision
    Returns (extracted_text, engine_used).
    """
    engine = (preferred_engine or DEFAULT_OCR_ENGINE or "auto").lower()

    if engine == "none":
        return "", "none"

    if engine == "paddle":
        try:
            return _ocr_with_paddle(image_bytes), "paddle"
        except Exception as exc:
            logger.warning("PaddleOCR failed, falling back: %s", exc)

    if engine == "tesseract":
        try:
            return _ocr_with_tesseract(image_bytes), "tesseract"
        except Exception as exc:
            logger.warning("Tesseract failed, falling back: %s", exc)

    if engine == "gemini_vision":
        try:
            return ocr_image_with_gemini(image_bytes, api_key=api_key), "gemini_vision"
        except Exception as exc:
            logger.warning("Gemini Vision OCR failed, falling back: %s", exc)

    # Auto fallback chain
    for candidate in ("paddle", "tesseract", "gemini_vision"):
        if candidate == engine:
            continue
        try:
            if candidate == "paddle":
                return _ocr_with_paddle(image_bytes), "paddle"
            if candidate == "tesseract":
                return _ocr_with_tesseract(image_bytes), "tesseract"
            if candidate == "gemini_vision" and resolve_api_key(api_key):
                return ocr_image_with_gemini(image_bytes, api_key=api_key), "gemini_vision"
        except Exception as exc:
            logger.debug("Fallback engine %s unavailable: %s", candidate, exc)

    return "", "unavailable"


def render_page_png(file_path: str, page_number: int, dpi: int = 160) -> bytes:
    """Render a 1-indexed PDF page to PNG bytes using PyMuPDF."""
    doc = fitz.open(file_path)
    try:
        if page_number < 1 or page_number > len(doc):
            raise IndexError(f"Page {page_number} out of range (1..{len(doc)})")
        page = doc[page_number - 1]
        zoom = dpi / 72.0
        pix = page.get_pixmap(matrix=fitz.Matrix(zoom, zoom), alpha=False)
        return pix.tobytes("png")
    finally:
        doc.close()


def extract_single_page(
    doc_id: str,
    page_number: int,
    user_id: str,
    ocr_engine: str = "auto",
    force_ocr: bool = True,
    api_key: Optional[str] = None,
) -> Dict[str, object]:
    """Extract (or re-run OCR on) a single page and update the search index."""
    record = get_document(doc_id, user_id)
    if not record:
        raise FileNotFoundError("Document not found.")

    pdf = fitz.open(record["file_path"])
    try:
        if pdf.is_encrypted:
            raise ValueError("PDF is password-protected / encrypted.")
        if page_number < 1 or page_number > len(pdf):
            raise IndexError("Page number out of range.")

        page = pdf[page_number - 1]
        native_text = (page.get_text("text") or "").strip()
        images = page.get_images(full=True)
        has_images = len(images) > 0

        ocr_text = ""
        engine_used = ""

        should_ocr = force_ocr or (len(native_text) < MIN_NATIVE_CHARS_FOR_SKIP_OCR)
        if should_ocr:
            pix = page.get_pixmap(matrix=fitz.Matrix(2.0, 2.0), alpha=False)
            ocr_text, engine_used = run_ocr_on_image(
                pix.tobytes("png"),
                preferred_engine=ocr_engine,
                api_key=api_key,
            )

        if native_text and ocr_text:
            method = "hybrid"
        elif ocr_text:
            method = "ocr"
        else:
            method = "native"

        upsert_page(
            doc_id=doc_id,
            user_id=user_id,
            filename=record["filename"],
            page_number=page_number,
            native_text=native_text,
            ocr_text=ocr_text,
            has_images=has_images,
            extraction_method=method,
            ocr_engine_used=engine_used,
        )
        return {
            "document_id": doc_id,
            "page_number": page_number,
            "native_text": native_text,
            "ocr_text": ocr_text,
            "extraction_method": method,
            "ocr_engine_used": engine_used,
            "has_images": has_images,
        }
    finally:
        pdf.close()


def process_document_background(
    doc_id: str,
    user_id: str,
    ocr_engine: str = "auto",
    deep_ocr: bool = False,
    api_key: Optional[str] = None,
) -> None:
    """Background worker that processes large PDFs page-by-page without freezing the API."""
    record = get_document(doc_id, user_id)
    if not record:
        return

    update_document(doc_id, user_id=user_id, status="processing", error_message="")
    file_path = record["file_path"]
    filename = record["filename"]

    try:
        pdf = fitz.open(file_path)
    except Exception as exc:
        update_document(doc_id, user_id=user_id, status="error", error_message=f"Corrupted or unreadable PDF: {exc}")
        return

    try:
        if pdf.is_encrypted:
            if not pdf.authenticate(""):
                update_document(
                    doc_id,
                    user_id=user_id,
                    status="error",
                    error_message="PDF is password-protected / encrypted and cannot be indexed.",
                )
                return

        total_pages = len(pdf)
        if total_pages == 0:
            update_document(doc_id, user_id=user_id, status="error", error_message="PDF has 0 pages.")
            return

        update_document(doc_id, user_id=user_id, page_count=total_pages, processed_pages=0, ocr_pages=0)
        ocr_pages_count = 0

        for idx in range(total_pages):
            if idx % 5 == 0 and get_document(doc_id, user_id) is None:
                return

            page_num = idx + 1
            page = pdf[idx]
            native_text = (page.get_text("text") or "").strip()
            images = page.get_images(full=True)
            has_images = len(images) > 0

            needs_ocr = (
                len(native_text) < MIN_NATIVE_CHARS_FOR_SKIP_OCR
                or (deep_ocr and has_images)
            )

            ocr_text = ""
            engine_used = ""
            if needs_ocr and ocr_engine != "none":
                try:
                    pix = page.get_pixmap(matrix=fitz.Matrix(2.0, 2.0), alpha=False)
                    ocr_text, engine_used = run_ocr_on_image(
                        pix.tobytes("png"),
                        preferred_engine=ocr_engine,
                        api_key=api_key,
                    )
                    if ocr_text:
                        ocr_pages_count += 1
                except Exception as exc:
                    logger.warning("OCR failed on %s page %d: %s", filename, page_num, exc)

            if native_text and ocr_text:
                method = "hybrid"
            elif ocr_text:
                method = "ocr"
            else:
                method = "native"

            upsert_page(
                doc_id=doc_id,
                user_id=user_id,
                filename=filename,
                page_number=page_num,
                native_text=native_text,
                ocr_text=ocr_text,
                has_images=has_images,
                extraction_method=method,
                ocr_engine_used=engine_used,
            )

            update_document(
                doc_id,
                user_id=user_id,
                processed_pages=page_num,
                ocr_pages=ocr_pages_count,
            )

        update_document(doc_id, user_id=user_id, status="ready", processed_pages=total_pages, ocr_pages=ocr_pages_count)
    except Exception as exc:
        logger.exception("Error processing document %s", doc_id)
        update_document(doc_id, user_id=user_id, status="error", error_message=str(exc))
    finally:
        pdf.close()
