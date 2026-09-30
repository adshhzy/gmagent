"""Standalone entry: python -m uvicorn reply_assistant.app:app --port 8091 --workers 1."""
from .api import create_app

app = create_app()
