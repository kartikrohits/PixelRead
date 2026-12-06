#!/usr/bin/env bash
set -e

if [ ! -f ".env" ]; then
  cp .env.example .env
  echo "Created .env from .env.example (edit .env to add your GEMINI_API_KEY)."
fi

if [ ! -d ".venv" ]; then
  python3 -m venv .venv
fi

source .venv/bin/activate
pip install --upgrade pip
pip install -r backend/requirements.txt

echo "Starting PixelRead at http://localhost:8000"
uvicorn backend.app.main:app --host 0.0.0.0 --port 8000 --reload
