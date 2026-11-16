"""Tests for NASA Earthdata authentication (Phase 1).

Two hard rules for this file:

1. **No real credentials.** Every test either sets fake values explicitly or
   proves that authentication fails without them. Nothing here reads the
   developer's real ``.env`` or ``~/.netrc``.
2. **No network.** ``earthaccess.login`` is always replaced by a mock, so the
   suite passes on a machine with no internet access and no Earthdata account.

The autouse fixture below is what makes rule 1 true: it wipes the credential
environment variables, points the default env-file at a path that does not
exist, and disables netrc detection for every test.
"""

from __future__ import annotations

import logging
import os
from pathlib import Path

import pytest
from earthaccess.exceptions import LoginAttemptFailure, LoginStrategyUnavailable

from terramind.acquisition import auth
from terramind.acquisition.auth import (
    REDACTED,
    AuthError,
    AuthResult,
    authenticate,
    load_env_file,
    redact_secrets,
)

USERNAME = "fake-earthdata-user"
PASSWORD = "fake-password-not-real-42"
_CREDENTIAL_VARS = ("EARTHDATA_USERNAME", "EARTHDATA_PASSWORD", "EARTHDATA_TOKEN", "NETRC")


class _FakeAuth:
    """Stand-in for the object ``earthaccess.login`` returns."""

    def __init__(self, *, authenticated: bool = True, username: str | None = USERNAME) -> None:
        self.authenticated = authenticated
        self.username = username


@pytest.fixture(autouse=True)
def isolated_credentials(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, request: pytest.FixtureRequest
) -> Path:
    """Remove every way a test could accidentally reach a real credential."""
    for name in _CREDENTIAL_VARS:
        monkeypatch.delenv(name, raising=False)

    # Make sure the values a .env load might add cannot survive the test.
    for name in _CREDENTIAL_VARS:
        request.addfinalizer(lambda key=name: os.environ.pop(key, None))

    missing_env = tmp_path / "no-such.env"
    monkeypatch.setattr(auth, "DEFAULT_ENV_FILE", missing_env)
    monkeypatch.setattr(auth, "netrc_available", lambda: False)
    return tmp_path


# ---------------------------------------------------------------------------
# Missing / incomplete credentials
# ---------------------------------------------------------------------------


def test_authentication_fails_clearly_when_no_credentials_exist() -> None:
    with pytest.raises(AuthError) as caught:
        authenticate()

    message = str(caught.value)
    # The message must be actionable: name the variables and the signup URL.
    assert "EARTHDATA_USERNAME" in message
    assert "EARTHDATA_PASSWORD" in message
    assert "urs.earthdata.nasa.gov" in message


def test_partial_credentials_report_the_missing_variable_only(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("EARTHDATA_USERNAME", USERNAME)

    with pytest.raises(AuthError) as caught:
        authenticate()

    message = str(caught.value)
    assert "EARTHDATA_PASSWORD" in message
    assert "is not set" in message
    assert USERNAME not in message


def test_netrc_alone_is_not_used_when_detection_says_none_exists() -> None:
    # The autouse fixture patches netrc_available() to False, so even a machine
    # that really has ~/.netrc gets the "no credentials" path here.
    with pytest.raises(AuthError):
        authenticate()


# ---------------------------------------------------------------------------
# Credential loading
# ---------------------------------------------------------------------------


def test_env_file_is_loaded_and_drives_the_environment_strategy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env_file = tmp_path / ".env"
    env_file.write_text(
        f"EARTHDATA_USERNAME={USERNAME}\nEARTHDATA_PASSWORD={PASSWORD}\nTERRAMIND_LOG_LEVEL=INFO\n",
        encoding="utf-8",
    )

    seen: dict[str, object] = {}

    def fake_login(*, strategy: str, persist: bool = False) -> _FakeAuth:
        seen["strategy"] = strategy
        seen["persist"] = persist
        # Prove the file really reached the process environment, which is what
        # earthaccess itself reads.
        seen["username_env"] = os.environ.get("EARTHDATA_USERNAME")
        return _FakeAuth()

    monkeypatch.setattr(auth.earthaccess, "login", fake_login)

    result = authenticate(env_file=env_file)

    assert seen["strategy"] == "environment"
    assert seen["persist"] is False, "authentication must not write credentials to disk by default"
    assert seen["username_env"] == USERNAME
    assert result == AuthResult(username=USERNAME, source="environment")


def test_load_env_file_reports_absence_instead_of_raising(tmp_path: Path) -> None:
    assert load_env_file(tmp_path / "missing.env") is False


def test_env_file_does_not_override_an_already_exported_value(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env_file = tmp_path / ".env"
    env_file.write_text("EARTHDATA_USERNAME=from-file\n", encoding="utf-8")
    monkeypatch.setenv("EARTHDATA_USERNAME", "from-shell")

    load_env_file(env_file)

    assert os.environ["EARTHDATA_USERNAME"] == "from-shell"


# ---------------------------------------------------------------------------
# Successful and failed authentication
# ---------------------------------------------------------------------------


def test_successful_authentication_returns_a_secret_free_result(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("EARTHDATA_USERNAME", USERNAME)
    monkeypatch.setenv("EARTHDATA_PASSWORD", PASSWORD)
    monkeypatch.setattr(auth.earthaccess, "login", lambda **_: _FakeAuth())

    result = authenticate()

    assert result.username == USERNAME
    assert result.source == "environment"
    rendered = f"{result!r} {result}"
    assert PASSWORD not in rendered
    assert "password" not in rendered.lower()


def test_netrc_strategy_is_used_when_no_environment_variables_are_set(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(auth, "netrc_available", lambda: True)
    seen: dict[str, object] = {}

    def fake_login(*, strategy: str, persist: bool = False) -> _FakeAuth:
        seen["strategy"] = strategy
        return _FakeAuth()

    monkeypatch.setattr(auth.earthaccess, "login", fake_login)

    result = authenticate()

    assert seen["strategy"] == "netrc"
    assert result.source == "netrc"


def test_rejected_credentials_raise_auth_error(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("EARTHDATA_USERNAME", USERNAME)
    monkeypatch.setenv("EARTHDATA_PASSWORD", PASSWORD)

    def fake_login(**_: object) -> _FakeAuth:
        raise LoginAttemptFailure(
            "Authentication with Earthdata Login failed with:\n401 Unauthorized"
        )

    monkeypatch.setattr(auth.earthaccess, "login", fake_login)

    with pytest.raises(AuthError) as caught:
        authenticate()

    assert "rejected" in str(caught.value).lower()
    assert PASSWORD not in str(caught.value)


def test_unavailable_strategy_raises_auth_error(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("EARTHDATA_USERNAME", USERNAME)
    monkeypatch.setenv("EARTHDATA_PASSWORD", PASSWORD)

    def fake_login(**_: object) -> _FakeAuth:
        raise LoginStrategyUnavailable("strategy unavailable")

    monkeypatch.setattr(auth.earthaccess, "login", fake_login)

    with pytest.raises(AuthError) as caught:
        authenticate()

    assert "strategy" in str(caught.value).lower()


def test_silent_unauthenticated_result_is_treated_as_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("EARTHDATA_USERNAME", USERNAME)
    monkeypatch.setenv("EARTHDATA_PASSWORD", PASSWORD)
    monkeypatch.setattr(auth.earthaccess, "login", lambda **_: _FakeAuth(authenticated=False))

    with pytest.raises(AuthError):
        authenticate()


# ---------------------------------------------------------------------------
# Secret redaction
# ---------------------------------------------------------------------------


def test_redact_secrets_removes_values_and_keeps_the_rest() -> None:
    text = f"login failed for {USERNAME} with {PASSWORD}"

    cleaned = redact_secrets(text, [USERNAME, PASSWORD])

    assert PASSWORD not in cleaned
    assert USERNAME not in cleaned
    assert "login failed for" in cleaned
    assert REDACTED in cleaned


def test_redact_secrets_ignores_empty_and_short_values() -> None:
    # Blank or 1-2 character "secrets" must not shred the message.
    assert redact_secrets("status 401", [None, "", "4"]) == "status 401"


def test_library_echoed_password_is_redacted_from_the_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A third-party error message is not ours to trust.

    Simulates earthaccess echoing the submitted password back in its failure
    text, which is exactly the case that would leak a secret into logs.
    """
    monkeypatch.setenv("EARTHDATA_USERNAME", USERNAME)
    monkeypatch.setenv("EARTHDATA_PASSWORD", PASSWORD)

    def fake_login(**_: object) -> _FakeAuth:
        echoed = '{"password": "' + PASSWORD + '"}'
        raise LoginAttemptFailure(f"bad request {echoed}")

    monkeypatch.setattr(auth.earthaccess, "login", fake_login)

    with pytest.raises(AuthError) as caught:
        authenticate()

    assert PASSWORD not in str(caught.value)
    assert REDACTED in str(caught.value)


def test_password_never_reaches_the_logs(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setenv("EARTHDATA_USERNAME", USERNAME)
    monkeypatch.setenv("EARTHDATA_PASSWORD", PASSWORD)
    monkeypatch.setattr(auth.earthaccess, "login", lambda **_: _FakeAuth())
    caplog.set_level(logging.DEBUG, logger=auth.__name__)

    authenticate()

    assert caplog.records, "successful authentication should be logged at INFO"
    for record in caplog.records:
        assert PASSWORD not in record.getMessage()
        assert PASSWORD not in str(record.args)
