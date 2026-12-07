import logging
from pathlib import Path, PurePosixPath
from typing import override

from fastapi import FastAPI
from starlette.exceptions import HTTPException
from starlette.responses import Response
from starlette.staticfiles import StaticFiles
from starlette.status import HTTP_404_NOT_FOUND
from starlette.types import Scope

logger = logging.getLogger(__name__)

WEB_BUILD = Path("web/dist")
SERVER_PATHS = ("v1", "docs", "redoc", "openapi.json")
ASSETS = "assets"
INDEX = "index.html"
IMMUTABLE = "public, max-age=31536000, immutable"
REVALIDATE = "no-cache"
PAGE_HEADERS = {
    "Content-Security-Policy": (
        "default-src 'self'; frame-ancestors 'none'; base-uri 'none'; object-src 'none'"
    ),
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "same-origin",
}


def _first_segment(path: str) -> str:
    return PurePosixPath(path).parts[0] if PurePosixPath(path).parts else ""


def _is_page(path: str) -> bool:
    first = _first_segment(path)
    return first not in SERVER_PATHS and first != ASSETS and not PurePosixPath(path).suffix


class SinglePageApp(StaticFiles):
    @override
    async def get_response(self, path: str, scope: Scope) -> Response:
        try:
            response = await super().get_response(path, scope)
        except HTTPException as missing:
            if missing.status_code != HTTP_404_NOT_FOUND or not _is_page(path):
                raise
            response = await super().get_response(INDEX, scope)
        immutable = _first_segment(path) == ASSETS
        response.headers["Cache-Control"] = IMMUTABLE if immutable else REVALIDATE
        response.headers.update(PAGE_HEADERS)
        return response


def mount_web(app: FastAPI, build: Path | None) -> None:
    if build is None:
        return
    if not (build / INDEX).is_file():
        logger.warning("no web build at %s; the api serves no pages", build.resolve())
        return
    app.mount("/", SinglePageApp(directory=build, html=True), name="web")
