from pathlib import Path
from typing import override

from fastapi import FastAPI
from fastapi.routing import APIRoute
from starlette.exceptions import HTTPException
from starlette.responses import Response
from starlette.staticfiles import StaticFiles
from starlette.types import Scope

WEB_BUILD = Path("web/dist")
SERVER_PATHS = ("v1/", "openapi.json", "docs", "redoc")
NOT_FOUND = 404


def operation_id(route: APIRoute) -> str:
    return route.name


class SinglePageApp(StaticFiles):
    @override
    async def get_response(self, path: str, scope: Scope) -> Response:
        try:
            return await super().get_response(path, scope)
        except HTTPException as missing:
            if missing.status_code != NOT_FOUND or path.startswith(SERVER_PATHS):
                raise
            return await super().get_response("index.html", scope)


def mount_web(app: FastAPI, build: Path | None) -> None:
    if build is not None and (build / "index.html").is_file():
        app.mount("/", SinglePageApp(directory=build, html=True), name="web")
