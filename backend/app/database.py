import sqlite3
import threading
import time
from typing import Any, Dict, List, Optional
from .config import DB_PATH

_db_lock = threading.Lock()


def get_connection() -> sqlite3.Connection:
    conn = sqlite3.connect(str(DB_PATH), check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA foreign_keys=ON;")
    return conn


def init_db() -> None:
    with _db_lock:
        conn = get_connection()
        try:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS documents (
                    id TEXT PRIMARY KEY,
                    filename TEXT NOT NULL,
                    file_path TEXT NOT NULL,
                    file_size INTEGER NOT NULL,
                    page_count INTEGER DEFAULT 0,
                    processed_pages INTEGER DEFAULT 0,
                    ocr_pages INTEGER DEFAULT 0,
                    status TEXT NOT NULL DEFAULT 'queued',
                    error_message TEXT DEFAULT '',
                    ocr_engine TEXT DEFAULT 'auto',
                    deep_ocr INTEGER DEFAULT 0,
                    created_at REAL NOT NULL
                );

                CREATE TABLE IF NOT EXISTS pages (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    document_id TEXT NOT NULL,
                    page_number INTEGER NOT NULL,
                    native_text TEXT DEFAULT '',
                    ocr_text TEXT DEFAULT '',
                    combined_text TEXT DEFAULT '',
                    has_images INTEGER DEFAULT 0,
                    extraction_method TEXT DEFAULT 'native',
                    ocr_engine_used TEXT DEFAULT '',
                    UNIQUE(document_id, page_number),
                    FOREIGN KEY(document_id) REFERENCES documents(id) ON DELETE CASCADE
                );

                CREATE VIRTUAL TABLE IF NOT EXISTS pages_fts USING fts5(
                    document_id UNINDEXED,
                    page_number UNINDEXED,
                    filename,
                    native_text,
                    ocr_text,
                    combined_text,
                    tokenize='unicode61'
                );
                """
            )
            conn.commit()
        finally:
            conn.close()


def create_document(
    doc_id: str,
    filename: str,
    file_path: str,
    file_size: int,
    ocr_engine: str = "auto",
    deep_ocr: bool = False,
) -> Dict[str, Any]:
    now = time.time()
    with _db_lock:
        conn = get_connection()
        try:
            conn.execute(
                """
                INSERT INTO documents (
                    id, filename, file_path, file_size, status,
                    ocr_engine, deep_ocr, created_at
                ) VALUES (?, ?, ?, ?, 'queued', ?, ?, ?)
                """,
                (doc_id, filename, file_path, file_size, ocr_engine, 1 if deep_ocr else 0, now),
            )
            conn.commit()
            return get_document(doc_id)
        finally:
            conn.close()


def update_document(doc_id: str, **fields: Any) -> None:
    if not fields:
        return
    cols = ", ".join(f"{k} = ?" for k in fields.keys())
    vals = list(fields.values()) + [doc_id]
    with _db_lock:
        conn = get_connection()
        try:
            conn.execute(f"UPDATE documents SET {cols} WHERE id = ?", vals)
            conn.commit()
        finally:
            conn.close()


def get_document(doc_id: str) -> Optional[Dict[str, Any]]:
    conn = get_connection()
    try:
        row = conn.execute("SELECT * FROM documents WHERE id = ?", (doc_id,)).fetchone()
        return dict(row) if row else None
    finally:
        conn.close()


def list_documents() -> List[Dict[str, Any]]:
    conn = get_connection()
    try:
        rows = conn.execute(
            "SELECT * FROM documents ORDER BY created_at DESC"
        ).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


def delete_document(doc_id: str) -> Optional[Dict[str, Any]]:
    doc = get_document(doc_id)
    if not doc:
        return None
    with _db_lock:
        conn = get_connection()
        try:
            conn.execute("DELETE FROM pages_fts WHERE document_id = ?", (doc_id,))
            conn.execute("DELETE FROM pages WHERE document_id = ?", (doc_id,))
            conn.execute("DELETE FROM documents WHERE id = ?", (doc_id,))
            conn.commit()
        finally:
            conn.close()
    return doc


def upsert_page(
    doc_id: str,
    filename: str,
    page_number: int,
    native_text: str,
    ocr_text: str,
    has_images: bool,
    extraction_method: str,
    ocr_engine_used: str = "",
) -> None:
    combined = "\n\n".join(p for p in [native_text.strip(), ocr_text.strip()] if p)
    with _db_lock:
        conn = get_connection()
        try:
            conn.execute(
                """
                INSERT INTO pages (
                    document_id, page_number, native_text, ocr_text, combined_text,
                    has_images, extraction_method, ocr_engine_used
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(document_id, page_number) DO UPDATE SET
                    native_text = excluded.native_text,
                    ocr_text = excluded.ocr_text,
                    combined_text = excluded.combined_text,
                    has_images = excluded.has_images,
                    extraction_method = excluded.extraction_method,
                    ocr_engine_used = excluded.ocr_engine_used
                """,
                (
                    doc_id,
                    page_number,
                    native_text,
                    ocr_text,
                    combined,
                    1 if has_images else 0,
                    extraction_method,
                    ocr_engine_used,
                ),
            )
            conn.execute(
                "DELETE FROM pages_fts WHERE document_id = ? AND page_number = ?",
                (doc_id, page_number),
            )
            conn.execute(
                """
                INSERT INTO pages_fts (
                    document_id, page_number, filename, native_text, ocr_text, combined_text
                ) VALUES (?, ?, ?, ?, ?, ?)
                """,
                (doc_id, page_number, filename, native_text, ocr_text, combined),
            )
            conn.commit()
        finally:
            conn.close()


def get_page(doc_id: str, page_number: int) -> Optional[Dict[str, Any]]:
    conn = get_connection()
    try:
        row = conn.execute(
            """
            SELECT p.*, d.filename
            FROM pages p
            JOIN documents d ON d.id = p.document_id
            WHERE p.document_id = ? AND p.page_number = ?
            """,
            (doc_id, page_number),
        ).fetchone()
        return dict(row) if row else None
    finally:
        conn.close()


def _build_fts_query(raw_query: str) -> str:
    tokens = []
    for part in raw_query.replace('"', " ").split():
        cleaned = "".join(ch for ch in part if ch.isalnum() or ch in ("_", "-", "."))
        if cleaned:
            tokens.append(f'"{cleaned}"*')
    return " OR ".join(tokens)


def search_pages(
    query: str,
    doc_id: Optional[str] = None,
    source_filter: str = "all",
    limit: int = 30,
) -> List[Dict[str, Any]]:
    fts_query = _build_fts_query(query)
    if not fts_query:
        return []

    conn = get_connection()
    try:
        where_clauses = ["pages_fts MATCH ?"]
        params: List[Any] = [fts_query]

        if doc_id and doc_id != "all":
            where_clauses.append("p.document_id = ?")
            params.append(doc_id)

        if source_filter == "native":
            where_clauses.append("length(trim(p.native_text)) > 0")
        elif source_filter == "ocr":
            where_clauses.append("length(trim(p.ocr_text)) > 0")

        where_sql = " AND ".join(where_clauses)
        params.append(limit)

        rows = conn.execute(
            f"""
            SELECT
                p.document_id,
                d.filename,
                p.page_number,
                p.native_text,
                p.ocr_text,
                p.combined_text,
                p.extraction_method,
                p.ocr_engine_used,
                p.has_images,
                snippet(pages_fts, 5, '<mark>', '</mark>', '...', 28) AS snippet,
                bm25(pages_fts) AS rank_score
            FROM pages_fts
            JOIN pages p
                ON p.document_id = pages_fts.document_id
                AND p.page_number = pages_fts.page_number
            JOIN documents d
                ON d.id = p.document_id
            WHERE {where_sql}
            ORDER BY rank_score ASC
            LIMIT ?
            """,
            params,
        ).fetchall()

        results = []
        for r in rows:
            item = dict(r)
            item["score"] = round(abs(float(item.get("rank_score", 0.0))), 3)
            results.append(item)
        return results
    finally:
        conn.close()


def get_top_pages_for_context(
    doc_id: Optional[str] = None,
    limit: int = 12,
) -> List[Dict[str, Any]]:
    """Fallback context pages when user asks broad summary/overview questions."""
    conn = get_connection()
    try:
        if doc_id and doc_id != "all":
            rows = conn.execute(
                """
                SELECT p.document_id, d.filename, p.page_number, p.combined_text,
                       p.extraction_method, p.ocr_engine_used
                FROM pages p
                JOIN documents d ON d.id = p.document_id
                WHERE p.document_id = ? AND length(trim(p.combined_text)) > 0
                ORDER BY p.page_number ASC
                LIMIT ?
                """,
                (doc_id, limit),
            ).fetchall()
        else:
            rows = conn.execute(
                """
                SELECT p.document_id, d.filename, p.page_number, p.combined_text,
                       p.extraction_method, p.ocr_engine_used
                FROM pages p
                JOIN documents d ON d.id = p.document_id
                WHERE length(trim(p.combined_text)) > 0
                ORDER BY d.created_at DESC, p.page_number ASC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()
