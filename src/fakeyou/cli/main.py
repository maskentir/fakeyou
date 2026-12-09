import asyncio
import functools
import math
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Annotated, Any, NoReturn

import typer
from pydantic import AwareDatetime, TypeAdapter, ValidationError

from fakeyou.catalog.errors import ErrorCode, FakeYouError, render_error
from fakeyou.catalog.exit_codes import ExitCode
from fakeyou.cli.accounts import (
    add_account_twin,
    issue_account_token,
    register_account,
    set_account_admin,
)
from fakeyou.cli.audio import audio_purge_expired, perception_purge_expired
from fakeyou.cli.brief import default_brief_path, prepare_brief
from fakeyou.cli.calibrate import calibrate_eval, calibrate_lock
from fakeyou.cli.chat import chat_via_api
from fakeyou.cli.client import ApiFailure, api_failure, client_settings_from_env
from fakeyou.cli.db import db_stamp, db_status, db_upgrade
from fakeyou.cli.debrief import debrief_meeting
from fakeyou.cli.decisions import import_decision_lineage, show_decision_lineage
from fakeyou.cli.diagnostics import check_api, show_browser_tools, show_session_report
from fakeyou.cli.diarize import diarize_show
from fakeyou.cli.memory import (
    forget_meeting_memory,
    ingest_recorded_meeting,
    initialize_memory,
    reembed_memory,
    twin_id_for,
)
from fakeyou.cli.output import emit_error, emit_json
from fakeyou.cli.owner_model import (
    OwnerModelItem,
    OwnerModelTarget,
    add_owner_model_item,
    decide_owner_model_proposal,
    forget_owner_model_item,
    import_persona_knowledge,
    retire_owner_model_item,
    revise_owner_model_item,
    show_owner_model,
    show_owner_model_history,
    show_owner_model_proposals,
)
from fakeyou.cli.reliability import show_join_reliability
from fakeyou.cli.replay import ReplaySource, replay_meeting, replay_report
from fakeyou.cli.sessions import (
    SessionOptions,
    resume_session,
    run_session,
    worker_status,
    worker_stop,
)
from fakeyou.cli.storage import initialize_storage
from fakeyou.cli.voiceprint import (
    voiceprint_challenge,
    voiceprint_delete,
    voiceprint_enroll,
    voiceprint_list,
    voiceprint_purge_expired,
    voiceprint_verify,
)
from fakeyou.config.identifiers import parse_session_id
from fakeyou.config.settings import Settings
from fakeyou.db.accounts import NewAccount
from fakeyou.db.checkpoint import is_database_error
from fakeyou.db.owner_model import ItemDisclosure
from fakeyou.diarization.diarize_service import diarize_run
from fakeyou.foundation.participation import ParticipationLevel
from fakeyou.identity.enrollment import EnrollSubject, LivenessGate
from fakeyou.observability.provider_faults import ProviderFault
from fakeyou.session.facts import Confidence, OwnerModelKind

_VALID_AT_ARGUMENT = TypeAdapter(AwareDatetime)


def _valid_at_value(value: str) -> datetime:
    try:
        return _VALID_AT_ARGUMENT.validate_python(value)
    except ValidationError:
        raise typer.BadParameter(
            render_error(ErrorCode.OWNER_MODEL_VALID_AT_INVALID, value=value)
        ) from None


def _latency_scale_value(value: float) -> float:
    if not math.isfinite(value) or value < 0:
        raise typer.BadParameter(render_error(ErrorCode.REPLAY_SCALE_INVALID, value=value))
    return value


def _load_settings() -> Settings:
    try:
        return Settings()
    except ValidationError as error:
        raise FakeYouError(ErrorCode.CONFIG_INVALID, reason=_describe(error)) from None


def _guard_interrupts(command: Callable[..., None]) -> Callable[..., None]:
    @functools.wraps(command)
    def run(*args: Any, **kwargs: Any) -> None:
        try:
            command(*args, **kwargs)
        except KeyboardInterrupt:
            raise FakeYouError(ErrorCode.OPERATION_INTERRUPTED) from None

    return run


def _resolve_barge_in(*, barge_in: bool | None, conversation: bool) -> bool:
    return conversation if barge_in is None else barge_in


app = typer.Typer(
    help="Digital twin integration foundation",
    add_completion=False,
    no_args_is_help=False,
    pretty_exceptions_enable=False,
    rich_markup_mode=None,
)
worker_app = typer.Typer(
    help="Start, monitor, and stop meeting workers",
    add_completion=False,
    no_args_is_help=False,
    pretty_exceptions_enable=False,
    rich_markup_mode=None,
)
db_app = typer.Typer(
    help="Manage the database schema",
    add_completion=False,
    no_args_is_help=False,
    pretty_exceptions_enable=False,
    rich_markup_mode=None,
)
storage_app = typer.Typer(
    help="Manage the session object storage",
    add_completion=False,
    no_args_is_help=False,
    pretty_exceptions_enable=False,
    rich_markup_mode=None,
)
voiceprint_app = typer.Typer(
    help="Enroll and verify speaker voiceprints",
    add_completion=False,
    no_args_is_help=False,
    pretty_exceptions_enable=False,
    rich_markup_mode=None,
)
calibrate_app = typer.Typer(
    help="Lock and evaluate verified-name calibration",
    add_completion=False,
    no_args_is_help=False,
    pretty_exceptions_enable=False,
    rich_markup_mode=None,
)
audio_app = typer.Typer(
    help="Manage persisted meeting audio",
    add_completion=False,
    no_args_is_help=False,
    pretty_exceptions_enable=False,
    rich_markup_mode=None,
)
perception_app = typer.Typer(
    help="Manage what the twin saw in meetings: screens and readings",
    add_completion=False,
    no_args_is_help=False,
    pretty_exceptions_enable=False,
    rich_markup_mode=None,
)
accounts_app = typer.Typer(
    help="Bootstrap accounts, twins and personal tokens directly in PostgreSQL",
    no_args_is_help=True,
)
owner_model_app = typer.Typer(
    help="Review and edit what the twin knows about the owner's positions and style",
    add_completion=False,
    no_args_is_help=False,
    pretty_exceptions_enable=False,
    rich_markup_mode=None,
)
decisions_app = typer.Typer(
    help="Import and read curated relationships between recorded decision claims",
    add_completion=False,
    no_args_is_help=False,
    pretty_exceptions_enable=False,
    rich_markup_mode=None,
)
diarize_app = typer.Typer(
    help="Run offline speaker correction for one meeting",
    add_completion=False,
    no_args_is_help=False,
    pretty_exceptions_enable=False,
    rich_markup_mode=None,
)
app.add_typer(worker_app, name="worker")
app.add_typer(db_app, name="db")
app.add_typer(storage_app, name="storage")
app.add_typer(voiceprint_app, name="voiceprint")
app.add_typer(calibrate_app, name="calibrate")
app.add_typer(audio_app, name="audio")
app.add_typer(perception_app, name="perception")
app.add_typer(diarize_app, name="diarize")
app.add_typer(owner_model_app, name="owner-model")
app.add_typer(accounts_app, name="accounts")
app.add_typer(decisions_app, name="decisions")


@app.command("check", help="Inspect installed packages and credential presence")
@_guard_interrupts
def check_command() -> None:
    asyncio.run(check_api(client_settings_from_env()))


@app.command("browser-tools", help="Launch CloakBrowser and list its native MCP tools")
@_guard_interrupts
def browser_tools_command() -> None:
    asyncio.run(show_browser_tools(settings=_load_settings()))


@app.command("memory-init", help="Create the official Graphiti database indexes")
@_guard_interrupts
def memory_init_command() -> None:
    asyncio.run(initialize_memory(client_settings_from_env()))


@app.command("memory-forget", help="Delete one meeting from the persona's memory")
@_guard_interrupts
def memory_forget_command(
    *,
    meeting_id: Annotated[str, typer.Option("--meeting-id")],
    keep_record: Annotated[
        bool,
        typer.Option(
            "--keep-record",
            help="Keep the meeting record, journal, and thread "
            "so the meeting can be ingested again",
        ),
    ] = False,
) -> None:
    asyncio.run(
        forget_meeting_memory(
            meeting_id=str(parse_session_id(meeting_id, field="--meeting-id")),
            settings=client_settings_from_env(),
            keep_record=keep_record,
        )
    )


@app.command("memory-ingest", help="Ingest a recorded meeting into the persona's memory, resuming")
@_guard_interrupts
def memory_ingest_command(
    *,
    meeting_id: Annotated[str, typer.Option("--meeting-id")],
) -> None:
    asyncio.run(
        ingest_recorded_meeting(
            meeting_id=str(parse_session_id(meeting_id, field="--meeting-id")),
            settings=client_settings_from_env(),
        )
    )


@app.command(
    "memory-reembed",
    help="Recompute the persona's entity and fact embeddings with the configured model",
)
@_guard_interrupts
def memory_reembed_command(
    *,
    persona_path: Annotated[Path | None, typer.Option("--persona")] = None,
    twin_id: Annotated[str | None, typer.Option("--twin-id")] = None,
) -> None:
    asyncio.run(
        reembed_memory(
            twin_id=twin_id_for(persona_path, twin_id),
            settings=client_settings_from_env(),
        )
    )


@app.command(
    "report", help="Summarize latency, replies, tools, ingestion, and faults of one meeting"
)
@_guard_interrupts
def report_command(
    *,
    meeting_id: Annotated[str, typer.Option("--meeting-id")],
) -> None:
    asyncio.run(
        show_session_report(
            meeting_id=str(parse_session_id(meeting_id, field="--meeting-id")),
            settings=client_settings_from_env(),
        )
    )


@app.command(
    "replay", help="Replay a recorded meeting offline and compare it with the recorded metrics"
)
@_guard_interrupts
def replay_command(
    *,
    meeting_id: Annotated[str, typer.Option("--meeting-id")],
    journal_dir: Annotated[Path | None, typer.Option("--journal-dir")] = None,
    record_dir: Annotated[Path | None, typer.Option("--record-dir")] = None,
    out: Annotated[Path | None, typer.Option("--out")] = None,
    reply_latency_scale: Annotated[
        float,
        typer.Option("--reply-latency-scale", callback=_latency_scale_value),
    ] = 1.0,
) -> None:
    settings = _load_settings()
    parsed = parse_session_id(meeting_id, field="--meeting-id")
    result = replay_meeting(
        parsed,
        settings=settings,
        source=ReplaySource(
            journal_dir or settings.paths.journal_dir, record_dir or settings.paths.record_dir
        ),
        out=out,
        reply_latency_scale=reply_latency_scale,
    )
    emit_json(replay_report(str(parsed), result))
    if not result.comparison.passed:
        raise typer.Exit(ExitCode.EVAL_GATE_FAILED)


@app.command(
    "debrief", help="Generate a source-backed meeting debrief for operator review through the api"
)
@_guard_interrupts
def debrief_command(
    *,
    meeting_id: Annotated[str, typer.Option("--meeting-id")],
    force: Annotated[bool, typer.Option("--force")] = False,
) -> None:
    asyncio.run(
        debrief_meeting(
            meeting_id=str(parse_session_id(meeting_id, field="--meeting-id")),
            force=force,
            settings=client_settings_from_env(),
        )
    )


@app.command("brief", help="Prepare the pre-meeting brief for the twin to review")
@_guard_interrupts
def brief_command(
    meeting_id: Annotated[str, typer.Argument()],
    *,
    persona: Annotated[Path, typer.Option("--persona")],
    out: Annotated[Path | None, typer.Option("--out")] = None,
) -> None:
    settings = _load_settings()
    asyncio.run(
        prepare_brief(
            meeting_id=str(parse_session_id(meeting_id, field="meeting_id")),
            persona_path=persona,
            out_path=out or default_brief_path(settings, meeting_id),
            settings=settings,
            api=client_settings_from_env(),
        )
    )


@app.command("join", help="Join a Google Meet link as a guest twin through the api")
@_guard_interrupts
def join_command(
    link: Annotated[str, typer.Argument()],
    *,
    twin_name: Annotated[str | None, typer.Option("--twin-name")] = None,
    owner_id: Annotated[str | None, typer.Option("--owner-id")] = None,
    twin_id: Annotated[str | None, typer.Option("--twin-id")] = None,
    meeting_id: Annotated[str | None, typer.Option("--meeting-id")] = None,
    lobby_timeout: Annotated[float | None, typer.Option("--lobby-timeout")] = None,
    duration: Annotated[float | None, typer.Option("--duration")] = None,
    headless: Annotated[bool | None, typer.Option("--headless")] = None,
    audio_enabled: Annotated[
        bool, typer.Option("--audio", help="Enable Linux virtual audio and Muse transcription")
    ] = False,
    initial_speech: Annotated[
        str | None,
        typer.Option(
            "--speak", help="Speak this test sentence once after admission; requires --audio"
        ),
    ] = None,
    conversation_enabled: Annotated[
        bool,
        typer.Option(
            "--converse", help="Enable agent replies to final transcripts; requires --audio"
        ),
    ] = False,
    persona_path: Annotated[
        Path | None,
        typer.Option("--persona", help="Owner persona JSON profile"),
    ] = None,
    brief_path: Annotated[
        Path | None,
        typer.Option(
            "--brief",
            help="Per-meeting brief JSON; requires --converse, --persona, and --meeting-id",
        ),
    ] = None,
    memory: Annotated[
        bool,
        typer.Option(
            "--memory",
            help="Enable persona-scoped Graphiti recall; requires --converse and --persona",
        ),
    ] = False,
    wake_phrase: Annotated[
        str | None,
        typer.Option(
            "--wake-phrase",
            help="Comma-separated phrases that address the twin; requires --converse",
        ),
    ] = None,
    barge_in: Annotated[
        bool | None,
        typer.Option(
            "--barge-in/--no-barge-in",
            help="Let new speech interrupt playback; defaults on with --converse",
        ),
    ] = None,
    participation_level: Annotated[
        ParticipationLevel | None,
        typer.Option(
            "--participation-level",
            help="Speaking authority for this join; unset derives from attention settings",
        ),
    ] = None,
    detach: Annotated[
        bool, typer.Option("--detach", help="Stop after the session is accepted; do not follow")
    ] = False,
    resume: Annotated[
        bool, typer.Option("--resume", help="Resume an unfinished session for the same meeting ID")
    ] = False,
) -> None:
    options = SessionOptions(
        link=link,
        meeting_id=meeting_id,
        persona_path=persona_path,
        brief_path=brief_path,
        owner_id=owner_id,
        twin_id=twin_id,
        twin_name=twin_name,
        lobby_timeout=lobby_timeout,
        duration=duration,
        headless=headless,
        audio=audio_enabled,
        initial_speech=initial_speech,
        conversation=conversation_enabled,
        memory=memory,
        wake_phrase=wake_phrase,
        barge_in=_resolve_barge_in(barge_in=barge_in, conversation=conversation_enabled),
        participation_level=participation_level,
    )
    if resume:
        if meeting_id is None:
            raise api_failure(ErrorCode.INPUT_INVALID, reason="--resume requires --meeting-id")
        asyncio.run(resume_session(meeting_id, detach=detach, settings=client_settings_from_env()))
        return
    asyncio.run(run_session(options, detach=detach, settings=client_settings_from_env()))


@app.command("chat", help="Run one admin debug turn on the API with a persistent checkpoint")
@_guard_interrupts
def chat_command(
    message: Annotated[str, typer.Argument()],
    *,
    thread: Annotated[str, typer.Option("--thread")],
    memory_twin: Annotated[
        str | None,
        typer.Option("--memory-twin", help="Enable Graphiti recall and writes for this twin"),
    ] = None,
) -> None:
    asyncio.run(
        chat_via_api(
            message=message,
            thread=thread,
            memory_twin=memory_twin,
            settings=client_settings_from_env(),
        )
    )


@worker_app.command("start", help="Start a meeting worker through the api, detached")
@_guard_interrupts
def worker_start_command(
    link: Annotated[str, typer.Argument()],
    *,
    twin_name: Annotated[str | None, typer.Option("--twin-name")] = None,
    owner_id: Annotated[str | None, typer.Option("--owner-id")] = None,
    twin_id: Annotated[str | None, typer.Option("--twin-id")] = None,
    meeting_id: Annotated[str, typer.Option("--meeting-id")],
    lobby_timeout: Annotated[float | None, typer.Option("--lobby-timeout")] = None,
    duration: Annotated[float | None, typer.Option("--duration")] = None,
    headless: Annotated[bool | None, typer.Option("--headless")] = None,
    audio_enabled: Annotated[bool, typer.Option("--audio")] = False,
    initial_speech: Annotated[str | None, typer.Option("--speak")] = None,
    conversation_enabled: Annotated[bool, typer.Option("--converse")] = False,
    persona_path: Annotated[Path | None, typer.Option("--persona")] = None,
    brief_path: Annotated[Path | None, typer.Option("--brief")] = None,
    memory: Annotated[bool, typer.Option("--memory")] = False,
    wake_phrase: Annotated[str | None, typer.Option("--wake-phrase")] = None,
    barge_in: Annotated[
        bool | None,
        typer.Option(
            "--barge-in/--no-barge-in",
            help="Let new speech interrupt playback; defaults on with --converse",
        ),
    ] = None,
    participation_level: Annotated[
        ParticipationLevel | None,
        typer.Option(
            "--participation-level",
            help="Speaking authority for this join; unset derives from attention settings",
        ),
    ] = None,
) -> None:
    options = SessionOptions(
        link=link,
        meeting_id=meeting_id,
        persona_path=persona_path,
        brief_path=brief_path,
        owner_id=owner_id,
        twin_id=twin_id,
        twin_name=twin_name,
        lobby_timeout=lobby_timeout,
        duration=duration,
        headless=headless,
        audio=audio_enabled,
        initial_speech=initial_speech,
        conversation=conversation_enabled,
        memory=memory,
        wake_phrase=wake_phrase,
        barge_in=_resolve_barge_in(barge_in=barge_in, conversation=conversation_enabled),
        participation_level=participation_level,
    )
    asyncio.run(run_session(options, detach=True, settings=client_settings_from_env()))


@worker_app.command("status", help="Show worker status for one meeting or all")
@_guard_interrupts
def worker_status_command(
    meeting_id: Annotated[str | None, typer.Argument()] = None,
) -> None:
    asyncio.run(
        worker_status(
            meeting_id=None
            if meeting_id is None
            else str(parse_session_id(meeting_id, field="meeting_id")),
            settings=client_settings_from_env(),
        )
    )


@worker_app.command("stop", help="Stop a meeting worker gracefully")
@_guard_interrupts
def worker_stop_command(
    meeting_id: Annotated[str, typer.Argument()],
    *,
    timeout: Annotated[float, typer.Option("--timeout")] = 60.0,
) -> None:
    asyncio.run(
        worker_stop(
            meeting_id=str(parse_session_id(meeting_id, field="meeting_id")),
            limit_seconds=timeout,
            settings=client_settings_from_env(),
        )
    )


@worker_app.command("ingest", help="Ingest a finished meeting through the api worker")
@_guard_interrupts
def worker_ingest_command(
    meeting_id: Annotated[str, typer.Argument()],
) -> None:
    asyncio.run(
        ingest_recorded_meeting(
            meeting_id=str(parse_session_id(meeting_id, field="meeting_id")),
            settings=client_settings_from_env(),
        )
    )


@db_app.command("upgrade", help="Apply schema migrations up to head")
@_guard_interrupts
def db_upgrade_command() -> None:
    db_upgrade(settings=_load_settings())


@db_app.command("stamp", help="Adopt an existing voiceprints table as the baseline revision")
@_guard_interrupts
def db_stamp_command() -> None:
    db_stamp(settings=_load_settings())


@db_app.command("status", help="Show the applied schema revision and head")
@_guard_interrupts
def db_status_command() -> None:
    db_status(settings=_load_settings())


@storage_app.command("init", help="Create the session object storage bucket when it is missing")
@_guard_interrupts
def storage_init_command() -> None:
    asyncio.run(initialize_storage(_load_settings()))


@voiceprint_app.command("enroll", help="Enroll a voiceprint from audio clips")
@_guard_interrupts
def voiceprint_enroll_command(
    *,
    name: Annotated[str, typer.Option("--name")],
    clip: Annotated[list[str], typer.Option("--clip")],
    negative: Annotated[bool, typer.Option("--negative")] = False,
    challenge_id: Annotated[str | None, typer.Option("--challenge-id")] = None,
    challenge: Annotated[str | None, typer.Option("--challenge")] = None,
    transcript: Annotated[str | None, typer.Option("--transcript")] = None,
    owner_name: Annotated[str | None, typer.Option("--owner-name")] = None,
    spontaneous_clip: Annotated[list[str] | None, typer.Option("--spontaneous-clip")] = None,
) -> None:
    voiceprint_enroll(
        subject=EnrollSubject(name, negative),
        clip=clip,
        gate=LivenessGate(
            challenge_id,
            challenge,
            transcript,
            owner_name,
            tuple(spontaneous_clip or ()),
        ),
        settings=_load_settings(),
    )


@voiceprint_app.command("challenge", help="Issue an enrollment liveness challenge")
@_guard_interrupts
def voiceprint_challenge_command() -> None:
    voiceprint_challenge()


@voiceprint_app.command("verify", help="Verify an audio clip against a voiceprint")
@_guard_interrupts
def voiceprint_verify_command(
    *,
    name: Annotated[str, typer.Option("--name")],
    clip: Annotated[str, typer.Option("--clip")],
) -> None:
    voiceprint_verify(name=name, clip=clip, settings=_load_settings())


@voiceprint_app.command("delete", help="Delete one enrolled voiceprint")
@_guard_interrupts
def voiceprint_delete_command(
    *,
    name: Annotated[str, typer.Option("--name")],
) -> None:
    voiceprint_delete(name=name, settings=_load_settings())


@voiceprint_app.command("list", help="List enrolled voiceprints")
@_guard_interrupts
def voiceprint_list_command() -> None:
    voiceprint_list(settings=_load_settings())


@voiceprint_app.command("purge-expired", help="Delete voiceprints past retention")
@_guard_interrupts
def voiceprint_purge_expired_command() -> None:
    voiceprint_purge_expired(settings=_load_settings())


@calibrate_app.command("lock", help="Fit calibration from dev score journals")
@_guard_interrupts
def calibrate_lock_command(
    *,
    dev_journals: Annotated[list[str], typer.Option("--dev")],
    out: Annotated[str, typer.Option("--out")],
    model_version: Annotated[str | None, typer.Option("--model-version")] = None,
) -> None:
    calibrate_lock(dev_journals=dev_journals, out=out, model_version=model_version)


@calibrate_app.command("eval", help="Evaluate calibration on eval score journals")
@_guard_interrupts
def calibrate_eval_command(
    *,
    eval_journals: Annotated[list[str], typer.Option("--eval")],
    artifact: Annotated[str, typer.Option("--artifact")],
    model_version: Annotated[str | None, typer.Option("--model-version")] = None,
) -> None:
    calibrate_eval(
        eval_journals=eval_journals,
        artifact=artifact,
        model_version=model_version,
    )


@audio_app.command("purge-expired", help="Delete meeting audio past retention")
@_guard_interrupts
def audio_purge_expired_command(
    *,
    root: Annotated[Path | None, typer.Option("--root")] = None,
    days: Annotated[int | None, typer.Option("--days")] = None,
) -> None:
    audio_purge_expired(root=root, days=days, settings=_load_settings())


@perception_app.command("purge-expired", help="Delete saved screens and readings past retention")
@_guard_interrupts
def perception_purge_expired_command(
    *,
    root: Annotated[Path | None, typer.Option("--root")] = None,
    days: Annotated[int | None, typer.Option("--days")] = None,
) -> None:
    perception_purge_expired(root=root, days=days, settings=_load_settings())


@diarize_app.command("run", help="Mix slot audio and write diarization sidecars")
@_guard_interrupts
def diarize_run_command(
    *,
    meeting_id: Annotated[str, typer.Option("--meeting-id")],
) -> None:
    diarize_run(
        meeting_id=parse_session_id(meeting_id, field="--meeting-id"), settings=_load_settings()
    )


@diarize_app.command("show", help="Show diarization correction coverage")
@_guard_interrupts
def diarize_show_command(
    *,
    meeting_id: Annotated[str, typer.Option("--meeting-id")],
) -> None:
    diarize_show(
        meeting_id=parse_session_id(meeting_id, field="--meeting-id"), settings=_load_settings()
    )


def main() -> None:
    try:
        app()
    except (asyncio.CancelledError, KeyboardInterrupt):
        _report(FakeYouError(ErrorCode.OPERATION_INTERRUPTED))
    except (FakeYouError, ApiFailure) as error:
        _report(error)
    except ValidationError as error:
        _report(FakeYouError(ErrorCode.INPUT_INVALID, reason=_describe(error)))
    except ProviderFault as fault:
        _report(FakeYouError(ErrorCode.PROVIDER_UNAVAILABLE, reason=fault))
    except Exception as error:
        if not is_database_error(error):
            raise
        _report(FakeYouError(ErrorCode.DATABASE_UNREACHABLE))


def _report(error: FakeYouError | ApiFailure) -> NoReturn:
    emit_error(error)
    raise SystemExit(error.exit_code) from None


def _describe(error: ValidationError) -> str:
    return "; ".join(
        f"{'.'.join(str(part) for part in issue['loc']) or 'input'}: {issue['msg']}"
        for issue in error.errors(include_url=False, include_input=False)
    )


_PersonaOption = Annotated[Path | None, typer.Option("--persona")]
_TwinOption = Annotated[str | None, typer.Option("--twin-id")]
_KindArgument = Annotated[OwnerModelKind, typer.Argument()]
_ConfidenceOption = Annotated[Confidence, typer.Option("--confidence")]
_DisclosureOption = Annotated[ItemDisclosure, typer.Option("--disclosure")]
_ReasonOption = Annotated[str | None, typer.Option("--reason")]
_ValidAtOption = Annotated[
    datetime | None,
    typer.Option(
        "--valid-at",
        parser=_valid_at_value,
        metavar="ISO-DATETIME",
        help="When the item became true, with a timezone",
    ),
]


def _owner_model_target(persona_path: Path | None, twin_id: str | None) -> OwnerModelTarget:
    return OwnerModelTarget(client_settings_from_env(), twin_id_for(persona_path, twin_id))


@owner_model_app.command("show", help="Show the active owner model, or an earlier version")
@_guard_interrupts
def owner_model_show_command(
    *,
    version: Annotated[int | None, typer.Option("--version", min=0)] = None,
    persona_path: _PersonaOption = None,
    twin_id: _TwinOption = None,
) -> None:
    asyncio.run(show_owner_model(_owner_model_target(persona_path, twin_id), version=version))


@owner_model_app.command("add", help="Add an item the owner stands behind")
@_guard_interrupts
def owner_model_add_command(
    kind: _KindArgument,
    topic: Annotated[str, typer.Argument()],
    statement: Annotated[str, typer.Argument()],
    *,
    confidence: _ConfidenceOption = "firm",
    disclosure: _DisclosureOption = "room_speakable",
    reason: _ReasonOption = None,
    valid_at: _ValidAtOption = None,
    persona_path: _PersonaOption = None,
    twin_id: _TwinOption = None,
) -> None:
    item = OwnerModelItem(kind, topic, statement, confidence, disclosure, reason, valid_at)
    asyncio.run(add_owner_model_item(_owner_model_target(persona_path, twin_id), item))


@owner_model_app.command("revise", help="Replace an item with a new revision")
@_guard_interrupts
def owner_model_revise_command(
    item_id: Annotated[str, typer.Argument()],
    kind: _KindArgument,
    topic: Annotated[str, typer.Argument()],
    statement: Annotated[str, typer.Argument()],
    *,
    confidence: _ConfidenceOption = "firm",
    disclosure: _DisclosureOption = "room_speakable",
    reason: _ReasonOption = None,
    valid_at: _ValidAtOption = None,
    persona_path: _PersonaOption = None,
    twin_id: _TwinOption = None,
) -> None:
    item = OwnerModelItem(kind, topic, statement, confidence, disclosure, reason, valid_at)
    target = _owner_model_target(persona_path, twin_id)
    asyncio.run(revise_owner_model_item(target, item_id, item))


@owner_model_app.command("retire", help="Stop holding an item; its history stays")
@_guard_interrupts
def owner_model_retire_command(
    item_id: Annotated[str, typer.Argument()],
    *,
    persona_path: _PersonaOption = None,
    twin_id: _TwinOption = None,
) -> None:
    asyncio.run(retire_owner_model_item(_owner_model_target(persona_path, twin_id), item_id))


@owner_model_app.command("forget", help="Erase an item and every revision of its content")
@_guard_interrupts
def owner_model_forget_command(
    item_id: Annotated[str, typer.Argument()],
    *,
    persona_path: _PersonaOption = None,
    twin_id: _TwinOption = None,
) -> None:
    asyncio.run(forget_owner_model_item(_owner_model_target(persona_path, twin_id), item_id))


@owner_model_app.command("history", help="Show every revision of one item")
@_guard_interrupts
def owner_model_history_command(
    item_id: Annotated[str, typer.Argument()],
    *,
    persona_path: _PersonaOption = None,
    twin_id: _TwinOption = None,
) -> None:
    asyncio.run(show_owner_model_history(_owner_model_target(persona_path, twin_id), item_id))


@owner_model_app.command("proposals", help="List learned items waiting for the owner's decision")
@_guard_interrupts
def owner_model_proposals_command(
    *, persona_path: _PersonaOption = None, twin_id: _TwinOption = None
) -> None:
    asyncio.run(show_owner_model_proposals(_owner_model_target(persona_path, twin_id)))


@owner_model_app.command("approve", help="Approve a proposal into the owner model")
@_guard_interrupts
def owner_model_approve_command(
    revision_id: Annotated[str, typer.Argument()],
    *,
    persona_path: _PersonaOption = None,
    twin_id: _TwinOption = None,
) -> None:
    target = _owner_model_target(persona_path, twin_id)
    asyncio.run(decide_owner_model_proposal(target, revision_id, approve=True))


@owner_model_app.command("reject", help="Reject a proposal")
@_guard_interrupts
def owner_model_reject_command(
    revision_id: Annotated[str, typer.Argument()],
    *,
    persona_path: _PersonaOption = None,
    twin_id: _TwinOption = None,
) -> None:
    target = _owner_model_target(persona_path, twin_id)
    asyncio.run(decide_owner_model_proposal(target, revision_id, approve=False))


@owner_model_app.command(
    "import", help="Import a persona's verified_facts and goals once as approved items"
)
@_guard_interrupts
def owner_model_import_command(
    *,
    persona_path: Annotated[Path, typer.Option("--persona")],
    twin_id: _TwinOption = None,
) -> None:
    asyncio.run(import_persona_knowledge(client_settings_from_env(), persona_path, twin_id=twin_id))


@decisions_app.command(
    "import-lineage",
    help="Publish a curated decision_lineage/v1 document for one meeting; claims stay unreviewed",
)
@_guard_interrupts
def decisions_import_lineage_command(
    *,
    document_path: Annotated[Path, typer.Option("--file")],
) -> None:
    asyncio.run(import_decision_lineage(client_settings_from_env(), document_path))


@decisions_app.command("lineage", help="Show one decision record's compared relationships")
@_guard_interrupts
def decisions_lineage_command(
    record_id: Annotated[str, typer.Argument()],
    *,
    cursor: Annotated[str | None, typer.Option("--cursor")] = None,
) -> None:
    asyncio.run(show_decision_lineage(client_settings_from_env(), record_id, cursor=cursor))


@app.command("reliability", help="Show how often and how fast the twin got into meetings")
@_guard_interrupts
def reliability_command(*, days: Annotated[int, typer.Option("--days", min=1, max=90)] = 7) -> None:
    asyncio.run(show_join_reliability(client_settings_from_env(), days=days))


@accounts_app.command("create", help="Create an account")
@_guard_interrupts
def accounts_create_command(
    *,
    account_id: Annotated[str, typer.Option("--account-id")],
    email: Annotated[str, typer.Option("--email")],
    name: Annotated[str, typer.Option("--name")],
    admin: Annotated[bool, typer.Option("--admin")] = False,
) -> None:
    asyncio.run(
        register_account(
            _load_settings(),
            NewAccount(parse_session_id(account_id, field="--account-id"), email, name, admin),
        )
    )


@accounts_app.command("admin", help="Grant or withdraw the admin flag")
@_guard_interrupts
def accounts_admin_command(
    account_id: Annotated[str, typer.Argument()],
    *,
    revoke: Annotated[bool, typer.Option("--revoke")] = False,
) -> None:
    asyncio.run(set_account_admin(_load_settings(), account_id, is_admin=not revoke))


@accounts_app.command("twin", help="Create a twin for an account")
@_guard_interrupts
def accounts_twin_command(
    account_id: Annotated[str, typer.Argument()],
    twin_id: Annotated[str, typer.Option("--twin-id")],
    name: Annotated[str, typer.Option("--name")],
) -> None:
    asyncio.run(
        add_account_twin(
            _load_settings(), account_id, parse_session_id(twin_id, field="--twin-id"), name
        )
    )


@accounts_app.command("token", help="Issue a personal API token; the secret is shown once")
@_guard_interrupts
def accounts_token_command(
    account_id: Annotated[str, typer.Argument()],
    name: Annotated[str, typer.Option("--name")],
) -> None:
    asyncio.run(issue_account_token(_load_settings(), account_id, name))
