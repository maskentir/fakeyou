import argparse
import json
from pathlib import Path
from typing import Any

from fakeyou.api.app import create_app
from fakeyou.config.settings import Settings

WEB_OPENAPI = Path("web/openapi.json")


def openapi_document(settings: Settings) -> dict[str, Any]:
    return create_app(settings).openapi()


def rendered_openapi(settings: Settings) -> str:
    return json.dumps(openapi_document(settings), indent=2, sort_keys=True) + "\n"


def main(argv: list[str] | None = None, settings: Settings | None = None) -> None:
    parser = argparse.ArgumentParser(prog="fakeyou.api.openapi_export")
    parser.add_argument("output", type=Path, nargs="?", default=WEB_OPENAPI)
    arguments = parser.parse_args(argv)
    arguments.output.write_text(rendered_openapi(settings or Settings()), encoding="utf-8")


if __name__ == "__main__":
    main()
