from fakeyou.cli.client import ClientSettings, api_client
from fakeyou.cli.output import emit_text
from fakeyou.config.identifiers import verify_chat_thread_id


async def chat_via_api(
    *, message: str, thread: str, memory_twin: str | None, settings: ClientSettings
) -> None:
    verify_chat_thread_id(thread)
    async with api_client(settings) as client:
        emit_text(
            await client.chat_turn(thread_id=thread, message=message, memory_twin=memory_twin)
        )
