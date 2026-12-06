import base64
import json
import re
import time
from typing import Any, Dict, List, Optional
import httpx
from .config import GEMINI_API_KEY, GEMINI_MODEL

GEMINI_ENDPOINT_TEMPLATE = (
    "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
)


def resolve_api_key(override_key: Optional[str] = None) -> str:
    if override_key and override_key.strip():
        return override_key.strip()
    return GEMINI_API_KEY


FALLBACK_MODELS = [
    "gemini-3.8-flash",
    "gemini-3.6-flash",
    "gemini-3.5-flash-lite",
    "gemini-3.1-flash-lite",
]


def _post_with_fallback(payload: Dict[str, Any], key: str, preferred_model: Optional[str] = None, timeout: float = 45.0) -> httpx.Response:
    primary = preferred_model or GEMINI_MODEL
    models_to_try = [primary] + [m for m in FALLBACK_MODELS if m != primary]
    last_resp = None

    with httpx.Client(timeout=timeout) as client:
        for model_name in models_to_try:
            url = GEMINI_ENDPOINT_TEMPLATE.format(model=model_name)
            resp = client.post(url, params={"key": key}, json=payload)
            last_resp = resp
            if resp.status_code == 200:
                return resp
            if resp.status_code in (404, 429, 503):
                time.sleep(0.8)
                continue
            return resp  # Stop immediately on 400/403 key errors

    return last_resp


def ocr_image_with_gemini(
    image_bytes: bytes,
    api_key: Optional[str] = None,
    model: Optional[str] = None,
) -> str:
    """Use Gemini Vision to transcribe scanned pages, tables, forms, and receipts."""
    key = resolve_api_key(api_key)
    if not key:
        raise RuntimeError("No Gemini API key configured for Gemini Vision OCR.")

    b64_img = base64.b64encode(image_bytes).decode("utf-8")

    payload = {
        "contents": [
            {
                "parts": [
                    {
                        "text": (
                            "Extract ALL visible text from this PDF page image accurately. "
                            "Preserve headings, tables (as clean rows), numbers, dates, "
                            "invoice amounts, form fields, and labels. "
                            "Return ONLY the extracted text with no commentary."
                        )
                    },
                    {
                        "inline_data": {
                            "mime_type": "image/png",
                            "data": b64_img,
                        }
                    },
                ]
            }
        ],
        "generationConfig": {
            "temperature": 0.1,
            "maxOutputTokens": 4096,
        },
    }

    resp = _post_with_fallback(payload, key, model, timeout=45.0)

    if resp.status_code != 200:
        raise RuntimeError(f"Gemini Vision OCR error (HTTP {resp.status_code}): {resp.text[:300]}")

    data = resp.json()
    candidates = data.get("candidates", [])
    if not candidates:
        return ""
    parts = candidates[0].get("content", {}).get("parts", [])
    return "\n".join(p.get("text", "") for p in parts if p.get("text")).strip()


def answer_question_with_gemini(
    query: str,
    context_pages: List[Dict[str, Any]],
    api_key: Optional[str] = None,
    model: Optional[str] = None,
) -> Dict[str, Any]:
    """Generate a grounded AI answer with citations using retrieved PDF pages."""
    key = resolve_api_key(api_key)
    if not key:
        return {
            "status": "no_key",
            "answer": None,
            "citations": [],
            "error": (
                "No Gemini API key configured. Add GEMINI_API_KEY in your .env file "
                "or click Settings in the top bar to enter a key. Local FTS5 search results are shown below."
            ),
        }

    if not context_pages:
        return {
            "status": "no_context",
            "answer": "No matching text was found in the uploaded documents for that query.",
            "citations": [],
            "error": None,
        }

    context_blocks = []
    source_map = {}
    for idx, page in enumerate(context_pages[:10], start=1):
        source_id = f"S{idx}"
        source_map[source_id] = {
            "source_id": source_id,
            "document_id": page["document_id"],
            "filename": page["filename"],
            "page_number": page["page_number"],
            "extraction_method": page.get("extraction_method", "native"),
        }
        text_chunk = (page.get("combined_text") or "").strip()[:3500]
        context_blocks.append(
            f"[{source_id}] File: {page['filename']} | Page {page['page_number']} "
            f"(Method: {page.get('extraction_method', 'native')})\n{text_chunk}"
        )

    prompt = (
        "You are PixelRead, an intelligent PDF document analyst.\n"
        "Answer the user's question using ONLY the document excerpts provided below.\n"
        "Rules:\n"
        "1. Cite every factual claim inline using the exact source tag like [S1], [S2].\n"
        "2. Be concise, accurate, and quote exact numbers, invoice totals, dates, or names when relevant.\n"
        "3. If the excerpts do not contain the answer, clearly state what is missing.\n\n"
        f"USER QUESTION:\n{query}\n\n"
        "DOCUMENT EXCERPTS:\n" + "\n\n---\n\n".join(context_blocks)
    )

    payload = {
        "contents": [{"parts": [{"text": prompt}]}],
        "generationConfig": {
            "temperature": 0.2,
            "maxOutputTokens": 1500,
        },
    }

    try:
        resp = _post_with_fallback(payload, key, model, timeout=45.0)

        if resp.status_code != 200:
            err_msg = f"Gemini API returned HTTP {resp.status_code}"
            try:
                err_json = resp.json()
                detail = err_json.get("error", {}).get("message", "")
                if detail:
                    err_msg = f"Gemini API ({resp.status_code}): {detail}"
            except json.JSONDecodeError:
                pass
            return {
                "status": "error",
                "answer": None,
                "citations": [],
                "error": err_msg,
            }

        data = resp.json()
        candidates = data.get("candidates", [])
        if not candidates:
            return {
                "status": "error",
                "answer": None,
                "citations": [],
                "error": "Gemini returned an empty response.",
            }

        parts = candidates[0].get("content", {}).get("parts", [])
        answer_text = "\n".join(p.get("text", "") for p in parts if p.get("text")).strip()

        cited_ids = []
        for tag in re.findall(r"\[(S\d+)\]", answer_text):
            if tag in source_map and tag not in cited_ids:
                cited_ids.append(tag)

        citations = [source_map[sid] for sid in cited_ids]
        if not citations:
            citations = list(source_map.values())[:3]

        return {
            "status": "ok",
            "answer": answer_text,
            "citations": citations,
            "error": None,
        }
    except Exception as exc:
        return {
            "status": "error",
            "answer": None,
            "citations": [],
            "error": f"Could not reach Gemini API: {exc}",
        }
