"""NASA Earthdata Login (EDL) authentication for TerraMind AI.

Scope
-----
This module answers exactly one question: "can this machine authenticate
against NASA Earthdata Login?" It does **not** search for datasets, resolve
granule URLs, or download anything. Those belong to later phases.

Credential precedence
---------------------
1. ``EARTHDATA_TOKEN``                      (a pre-issued EDL token)
2. ``EARTHDATA_USERNAME`` + ``EARTHDATA_PASSWORD``
3. ``~/.netrc`` (``~/_netrc`` on Windows), optional, for machines that
   already use the standard Earthdata tooling

Both (1) and (2) are read from the process environment. A repository-local
``.env`` file is loaded into that environment first, so ``.env`` is the
primary, self-contained mechanism for local development; the ``.netrc``
fallback exists so the code still works in environments where the file-based
credential store is already standard practice.

Security rules enforced here
----------------------------
* No credential value is ever logged, printed, returned in a repr, or
  included in an exception message. Everything that leaves this module is
  passed through :func:`redact_secrets` on the way out.
* The object returned by ``earthaccess`` is deliberately **not** exposed: it
  keeps ``.password`` in plaintext as an attribute, so handing it to callers
  would make accidental disclosure one careless ``print()`` away. Callers get
  a small immutable :class:`AuthResult` instead. The authenticated state itself
  lives inside the ``earthaccess`` singleton, which later phases read from.
* Authentication is never interactive. ``earthaccess``'s default ``"all"``
  strategy ends with ``"interactive"``, which would block on a password prompt
  in CI or any unattended run; only the two non-interactive strategies are
  used.
"""

from __future__ import annotations

import logging
import os
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Final

import earthaccess
from dotenv import load_dotenv
from earthaccess.exceptions import LoginAttemptFailure, LoginStrategyUnavailable

logger = logging.getLogger(__name__)

# Environment variable names. These are identities, not secrets.
USERNAME_ENV_VAR: Final[str] = "EARTHDATA_USERNAME"
PASSWORD_ENV_VAR: Final[str] = "EARTHDATA_PASSWORD"
TOKEN_ENV_VAR: Final[str] = "EARTHDATA_TOKEN"

#: ``src/terramind/acquisition/auth.py`` -> repository root.
REPO_ROOT: Final[Path] = Path(__file__).resolve().parents[3]

#: Repository-local ``.env``; git-ignored (see ``.gitignore``).
DEFAULT_ENV_FILE: Final[Path] = REPO_ROOT / ".env"

#: Replacement text used whenever a secret would otherwise be rendered.
REDACTED: Final[str] = "***REDACTED***"

#: Non-interactive strategies only, in precedence order.
_ENV_STRATEGY: Final[str] = "environment"
_NETRC_STRATEGY: Final[str] = "netrc"


class AuthError(RuntimeError):
    """Earthdata authentication could not be completed.

    The message is always safe to show a user or write to a log: it names
    environment variables and hosts, but never contains a credential value.
    """


@dataclass(frozen=True, slots=True)
class AuthResult:
    """Outcome of a successful Earthdata authentication.

    Intentionally holds no secret: ``username`` is an identity, not a password.
    """

    username: str
    source: str
    """``"token"``, ``"environment"`` or ``"netrc"`` - which mechanism was used."""

    def __str__(self) -> str:
        return f"authenticated as {self.username} (via {self.source})"


def redact_secrets(text: str, secrets: Iterable[str | None]) -> str:
    """Replace every occurrence of a secret value in ``text``.

    Used on anything derived from a third-party library, because a library's
    error message is not something this project controls. Empty and very short
    values are skipped: redacting a 1-character string would shred the message
    without protecting anything meaningful.
    """
    for secret in secrets:
        if secret and len(secret) >= 3:
            text = text.replace(secret, REDACTED)
    return text


def load_env_file(path: Path | None = None) -> bool:
    """Load ``KEY=VALUE`` pairs from a ``.env`` file into ``os.environ``.

    Returns ``True`` if the file existed and was read, ``False`` otherwise.
    A missing ``.env`` is not an error - it simply means credentials must
    already be in the environment (or in ``~/.netrc``).

    ``override=False`` is deliberate: a variable already exported in the shell
    wins over the file. That keeps CI and container environments authoritative
    instead of silently being overridden by a stale local file.
    """
    env_path = DEFAULT_ENV_FILE if path is None else path
    if not env_path.is_file():
        return False
    load_dotenv(env_path, override=False)
    return True


def netrc_available() -> bool:
    """Whether an ``.netrc``-style credential file exists on this machine."""
    override = os.environ.get("NETRC")
    if override:
        return Path(override).is_file()
    home = Path.home()
    return (home / ".netrc").is_file() or (home / "_netrc").is_file()


def credential_source(environ: Mapping[str, str] | None = None) -> str | None:
    """Which non-interactive mechanism is currently usable, if any."""
    env = os.environ if environ is None else environ
    if env.get(TOKEN_ENV_VAR):
        return "token"
    if env.get(USERNAME_ENV_VAR) and env.get(PASSWORD_ENV_VAR):
        return _ENV_STRATEGY
    if environ is None and netrc_available():
        return _NETRC_STRATEGY
    return None


def missing_environment_variables(environ: Mapping[str, str] | None = None) -> list[str]:
    """Names (never values) of the credentials that are absent."""
    env = os.environ if environ is None else environ
    if env.get(TOKEN_ENV_VAR):
        return []
    return [name for name in (USERNAME_ENV_VAR, PASSWORD_ENV_VAR) if not env.get(name)]


def _current_secret_values() -> list[str | None]:
    return [
        os.environ.get(USERNAME_ENV_VAR),
        os.environ.get(PASSWORD_ENV_VAR),
        os.environ.get(TOKEN_ENV_VAR),
    ]


def _no_credentials_error() -> AuthError:
    missing = missing_environment_variables()
    if len(missing) == 1:
        detail = f"{missing[0]} is not set"
    elif missing:
        detail = f"{' and '.join(missing)} are not set"
    else:
        detail = "no credential variables are set"
    return AuthError(
        f"No NASA Earthdata credentials available: {detail}, and no .netrc file was found.\n"
        f"Create a free account at https://urs.earthdata.nasa.gov/, then copy .env.example "
        f"to .env and fill in {USERNAME_ENV_VAR} and {PASSWORD_ENV_VAR}."
    )


def authenticate(*, persist: bool = False, env_file: Path | None = None) -> AuthResult:
    """Authenticate against NASA Earthdata Login using non-interactive credentials.

    Parameters
    ----------
    persist:
        Forwarded to ``earthaccess``. When ``True`` the library writes the
        credentials to a plaintext ``.netrc`` file. Default ``False`` so a
        routine authentication does not create a new copy of the secret on
        disk; ``.env`` remains the single local store.
    env_file:
        Override for the ``.env`` path. Defaults to :data:`DEFAULT_ENV_FILE`.
        Tests point this at a temporary file so they never read real
        credentials.

    Raises
    ------
    AuthError
        If no credentials are available, if the credentials are incomplete, or
        if NASA rejects them. The message never contains a secret value.

    Notes
    -----
    On success the ``earthaccess`` singleton is left in its authenticated
    state, so later phases (discovery and download) can reuse it without
    authenticating again.
    """
    load_env_file(env_file)

    strategy = credential_source()
    if strategy is None:
        raise _no_credentials_error()

    # A half-configured .env is the most common mistake, and earthaccess's own
    # message for it is buried in a tuple. Fail early with something readable.
    missing = missing_environment_variables()
    if strategy != _NETRC_STRATEGY and missing:
        raise AuthError(
            f"Incomplete NASA Earthdata credentials: {' and '.join(missing)} "
            f"{'is' if len(missing) == 1 else 'are'} not set. "
            f"Both {USERNAME_ENV_VAR} and {PASSWORD_ENV_VAR} are required."
        )

    try:
        auth = earthaccess.login(strategy=strategy, persist=persist)
    except LoginStrategyUnavailable as exc:
        detail = redact_secrets(str(exc), _current_secret_values())
        raise AuthError(f"Could not use the '{strategy}' login strategy: {detail}") from exc
    except LoginAttemptFailure as exc:
        detail = redact_secrets(str(exc), _current_secret_values())
        raise AuthError(
            f"NASA Earthdata Login rejected the credentials ({strategy}). Check that the "
            f"account is activated and that the password is current.\nServer said: {detail}"
        ) from exc

    if not auth.authenticated:  # defensive: some strategies return silently
        raise AuthError(
            f"NASA Earthdata Login did not confirm authentication via the '{strategy}' strategy."
        )

    result = AuthResult(username=auth.username or "<unknown>", source=strategy)
    logger.info("NASA Earthdata authentication succeeded for %s", result)
    return result
