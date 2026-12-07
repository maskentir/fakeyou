from fastapi.responses import JSONResponse

from fakeyou.catalog.errors import ErrorCode, FakeYouError
from fakeyou.catalog.exit_codes import ExitCode

CONFLICT_CODES: frozenset[str] = frozenset(
    {
        "meeting.unfinished_session",
        "meeting.already_ended",
        "memory.forget_session_live",
        str(ErrorCode.OWNER_MODEL_ITEM_RETIRED),
        str(ErrorCode.OWNER_MODEL_ITEM_FORGOTTEN),
        str(ErrorCode.OWNER_MODEL_NOT_PROPOSED),
        str(ErrorCode.RECORD_LOCKED),
        str(ErrorCode.DECISION_LINEAGE_LOCKED),
        str(ErrorCode.DECISION_LINEAGE_EXISTS),
        str(ErrorCode.DECISION_LINEAGE_REVISION_STALE),
        str(ErrorCode.DECISION_LINEAGE_DISABLED),
        str(ErrorCode.ACCOUNT_EXISTS),
        str(ErrorCode.ACCOUNT_SUBJECT_MISMATCH),
        str(ErrorCode.TWIN_EXISTS),
        str(ErrorCode.TWIN_JOIN_PROFILE_STALE),
    }
)

_API_STATUS: dict[str, int] = {
    str(ErrorCode.API_UNAUTHORIZED): 401,
    str(ErrorCode.API_FORBIDDEN): 403,
    str(ErrorCode.API_ORIGIN_REFUSED): 403,
    str(ErrorCode.AUTH_EMAIL_UNVERIFIED): 403,
    str(ErrorCode.AUTH_EMAIL_NOT_GOOGLE_MANAGED): 403,
    str(ErrorCode.AUTH_SIGN_UP_CLOSED): 403,
    str(ErrorCode.AUTH_GOOGLE_FAILED): 401,
    str(ErrorCode.AUTH_GOOGLE_DISABLED): 404,
    str(ErrorCode.API_NOT_FOUND): 404,
    str(ErrorCode.ACCOUNT_UNKNOWN): 404,
    str(ErrorCode.TWIN_UNKNOWN): 404,
    str(ErrorCode.CALENDAR_NOT_CONNECTED): 404,
    str(ErrorCode.CALENDAR_MEETING_UNKNOWN): 404,
    str(ErrorCode.TWIN_JOIN_PROFILE_MISSING): 404,
    str(ErrorCode.API_TOKEN_UNKNOWN): 404,
    str(ErrorCode.OWNER_MODEL_ITEM_UNKNOWN): 404,
    str(ErrorCode.API_RATE_LIMITED): 429,
    str(ErrorCode.ACCOUNT_LIMIT_REACHED): 429,
}


def http_status_for(error: FakeYouError) -> int:
    api_status = _API_STATUS.get(str(error.code))
    if api_status is not None:
        return api_status
    if str(error.code) in CONFLICT_CODES:
        return 409
    if error.exit_code is ExitCode.INPUT_REJECTED:
        return 400
    if error.exit_code is ExitCode.INFRA_FAILURE:
        return 503
    return 500


def error_response(code: str, message: str, *, status: int, details: object = None) -> JSONResponse:
    error: dict[str, object] = {"code": code, "message": message}
    if details is not None:
        error["details"] = details
    return JSONResponse(status_code=status, content={"error": error})
