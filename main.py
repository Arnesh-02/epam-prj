"""Application entry point for the Phase 1 BI Analyst API."""

from __future__ import annotations

import uvicorn

from app.api import app
from app.config import load_settings


if __name__ == "__main__":
    settings = load_settings()
    uvicorn.run(
        "main:app",
        host=settings.app_host,
        port=settings.app_port,
        reload=False,
    )
