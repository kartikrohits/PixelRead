import os
from pathlib import Path

try:
    from dotenv import load_dotenv
except ImportError:
    def load_dotenv(*_args, **_kwargs):
        return False

BASE_DIR = Path(__file__).resolve().parent.parent.parent
load_dotenv(BASE_DIR / ".env")
load_dotenv(BASE_DIR / "backend" / ".env")

DATA_DIR = Path(os.getenv("DATA_DIR", str(BASE_DIR / "data")))
UPLOAD_DIR = DATA_DIR / "uploads"
_LEGACY_DB_PATH = DATA_DIR / "doculens.db"
DB_PATH = _LEGACY_DB_PATH if _LEGACY_DB_PATH.exists() else DATA_DIR / "pixelread.db"

UPLOAD_DIR.mkdir(parents=True, exist_ok=True)

MAX_UPLOAD_MB = int(os.getenv("MAX_UPLOAD_MB", "500"))
MAX_UPLOAD_BYTES = MAX_UPLOAD_MB * 1024 * 1024

GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "").strip()
GEMINI_MODEL = os.getenv("GEMINI_MODEL", "gemini-2.5-flash").strip()

# Options: auto, tesseract, paddle, gemini_vision, none
DEFAULT_OCR_ENGINE = os.getenv("OCR_ENGINE", "auto").strip().lower()
OCR_LANGUAGES = os.getenv("OCR_LANGUAGES", "eng").strip()
MIN_NATIVE_CHARS_FOR_SKIP_OCR = int(os.getenv("MIN_NATIVE_CHARS_FOR_SKIP_OCR", "40"))
MAX_WORKERS = int(os.getenv("MAX_WORKERS", "2"))
