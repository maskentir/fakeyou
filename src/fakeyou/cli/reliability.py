import httpx2

from fakeyou.cli.client import ClientSettings, api_client
from fakeyou.cli.output import emit_json


async def show_join_reliability(
    settings: ClientSettings,
    *,
    days: int,
    transport: httpx2.AsyncBaseTransport | None = None,
) -> None:
    async with api_client(settings, transport=transport) as client:
        emit_json(await client.join_reliability(days=days))
