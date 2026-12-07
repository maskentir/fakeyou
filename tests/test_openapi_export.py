from pathlib import Path

from fakeyou.api.openapi_export import WEB_OPENAPI, main, openapi_document, rendered_openapi
from fakeyou.config.settings import Settings

ROOT = Path(__file__).resolve().parent.parent


def test_the_web_client_is_generated_from_the_current_api(settings: Settings) -> None:
    published = (ROOT / WEB_OPENAPI).read_text(encoding="utf-8")

    assert published == rendered_openapi(settings), (
        "web/openapi.json is stale: run `uv run python -m fakeyou.api.openapi_export`"
        " then `npm run api -w web`"
    )


def test_the_export_writes_the_document_where_it_is_asked(
    tmp_path: Path, settings: Settings
) -> None:
    target = tmp_path / "openapi.json"

    main([str(target)], settings)

    assert target.read_text(encoding="utf-8") == rendered_openapi(settings)


def test_every_operation_is_named_after_its_route_once(settings: Settings) -> None:
    operations = [
        operation["operationId"]
        for path in openapi_document(settings)["paths"].values()
        for operation in path.values()
    ]

    assert len(operations) == len(set(operations))
    assert "read_join_reliability" in operations
