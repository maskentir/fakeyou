from collections.abc import AsyncIterator
from pathlib import Path

import httpx2
import pytest

from fakeyou.api.app import ApiDeps, create_app
from fakeyou.api.web import IMMUTABLE, REVALIDATE
from fakeyou.config.settings import Settings

INDEX = "<!doctype html><title>FakeYou</title>"


@pytest.fixture
async def client(tmp_path: Path, settings: Settings) -> AsyncIterator[httpx2.AsyncClient]:
    (tmp_path / "assets").mkdir()
    (tmp_path / "index.html").write_text(INDEX, encoding="utf-8")
    (tmp_path / "assets" / "app.js").write_text("export {}", encoding="utf-8")
    app = create_app(settings, ApiDeps(web_build=tmp_path))
    async with httpx2.AsyncClient(
        transport=httpx2.ASGITransport(app=app), base_url="http://web.test"
    ) as client:
        yield client


async def test_the_app_serves_assets_and_falls_back_to_the_page_for_deep_links(
    client: httpx2.AsyncClient,
) -> None:
    asset = await client.get("/assets/app.js")
    deep = await client.get("/meetings/cal_123")
    home = await client.get("/")

    assert (asset.status_code, asset.text) == (200, "export {}")
    assert (deep.status_code, deep.text) == (200, INDEX)
    assert home.text == INDEX


async def test_unknown_api_paths_stay_json_errors(client: httpx2.AsyncClient) -> None:
    missing = await client.get("/v1/nothing-here")
    health = await client.get("/v1/health")

    assert missing.status_code == 404
    assert missing.json()["error"]["code"]
    assert health.json() == {"status": "ok"}


async def test_hashed_assets_are_cached_forever_and_pages_are_revalidated(
    client: httpx2.AsyncClient,
) -> None:
    asset = await client.get("/assets/app.js")
    page = await client.get("/decisions")

    assert asset.headers["cache-control"] == IMMUTABLE
    assert page.headers["cache-control"] == REVALIDATE
    for response in (asset, page):
        assert response.headers["x-content-type-options"] == "nosniff"
        assert "frame-ancestors 'none'" in response.headers["content-security-policy"]


async def test_a_missing_file_is_a_404_not_the_page(client: httpx2.AsyncClient) -> None:
    old_chunk = await client.get("/assets/routes-old.js")
    stray_file = await client.get("/robots.txt")

    assert (old_chunk.status_code, stray_file.status_code) == (404, 404)
    assert old_chunk.json()["error"]["code"]


async def test_only_whole_server_path_segments_are_kept_from_the_app(
    client: httpx2.AsyncClient,
) -> None:
    bare = await client.get("/v1")
    lookalike = await client.get("/docs-guide")
    wrong_method = await client.post("/v1/nothing-here")

    assert bare.status_code == 404
    assert (lookalike.status_code, lookalike.text) == (200, INDEX)
    assert wrong_method.json()["error"]["code"]


async def test_without_a_build_the_api_serves_no_pages(settings: Settings) -> None:
    app = create_app(settings, ApiDeps(web_build=None))
    async with httpx2.AsyncClient(
        transport=httpx2.ASGITransport(app=app), base_url="http://web.test"
    ) as client:
        page = await client.get("/")

    assert page.status_code == 404
