import json

import pytest

from fakeyou.catalog.errors import ErrorCode, FakeYouError
from fakeyou.cli.accounts import (
    add_account_twin,
    issue_account_token,
    register_account,
    set_account_admin,
)
from fakeyou.config.settings import Settings
from fakeyou.db.accounts import TOKEN_PREFIX, NewAccount
from tests._error_support import message_pattern


def emitted(capsys: pytest.CaptureFixture[str]) -> dict[str, object]:
    value: dict[str, object] = json.loads(capsys.readouterr().out)
    return value


async def test_the_bootstrap_creates_an_admin_with_a_twin_and_a_token(
    migrated_settings: Settings, capsys: pytest.CaptureFixture[str]
) -> None:
    await register_account(migrated_settings, NewAccount("rani", "rani@example.com", "Rani"))
    account = emitted(capsys)
    await set_account_admin(migrated_settings, "rani", is_admin=True)
    admin = emitted(capsys)
    await add_account_twin(migrated_settings, "rani", "rani-eng", "Rani engineering")
    twin = emitted(capsys)
    await issue_account_token(migrated_settings, "rani", "laptop")
    token = emitted(capsys)

    assert (account["is_admin"], admin["is_admin"], account["signed_in"]) == (False, True, False)
    assert twin == {"twin_id": "rani-eng", "account_id": "rani", "name": "Rani engineering"}
    assert str(token["token"]).startswith(TOKEN_PREFIX)


async def test_a_twin_for_an_unknown_account_is_refused(migrated_settings: Settings) -> None:
    with pytest.raises(FakeYouError, match=message_pattern(ErrorCode.ACCOUNT_UNKNOWN)):
        await add_account_twin(migrated_settings, "nobody", "ghost-twin", "Ghost")
