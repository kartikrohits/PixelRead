@echo off
if not exist ".env" (
  copy .env.example .env
  echo Created .env from .env.example. Edit .env to add your GEMINI_API_KEY.
)

if not exist ".venv" (
  python -m venv .venv
)

call .venv\Scripts\activate.bat
pip install -r backend\requirements.txt

echo Starting PixelRead at http://localhost:8000
uvicorn backend.app.main:app --host 0.0.0.0 --port 8000 --reload
