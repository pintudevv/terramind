"""Exceptions shared by the discovery sources.

Four small classes rather than one, because the discovery CLI reports each
source separately: "AppEEARS was unreachable" and "CMR returned no hits" need
different words in the report, and a caller may reasonably retry one and not
the other.
"""

from __future__ import annotations


class DiscoveryError(RuntimeError):
    """Base class for a failed discovery request."""


class CMRError(DiscoveryError):
    """A CMR granule search or count failed."""


class PowerError(DiscoveryError):
    """A NASA POWER request failed or returned an unusable payload."""


class AppEEARSError(DiscoveryError):
    """An AppEEARS product or task request failed."""


class AppEEARSTaskError(AppEEARSError):
    """An AppEEARS extraction task was rejected or could not be tracked."""


class AppEEARSTransientError(AppEEARSTaskError):
    """A retryable AppEEARS transport or server-side failure.

    Kept separate so polling and downloading can retry this class while never
    retrying a rejected request. Retrying ``POST /api/task`` blindly would
    submit duplicate extraction jobs.
    """


class AppEEARSLoginError(AppEEARSTaskError):
    """AppEEARS rejected the credentials or the bearer token.

    The message never contains a password or a token value.
    """


class AppEEARSTaskFailedError(AppEEARSTaskError):
    """The extraction task itself finished in ``error`` state or produced no files.

    This is deliberately not a ``status == "error"`` string comparison at the
    call site: a task that reports ``done`` but carries an empty summary has
    also failed to produce data, and both must stop the pipeline.
    """

    def __init__(self, message: str, *, task_id: str, status: str, empty: bool = False) -> None:
        super().__init__(message)
        self.task_id = task_id
        self.status = status
        self.empty = empty


class AppEEARSDownloadError(AppEEARSTaskError):
    """A bundle file could not be transferred, or failed integrity checks."""
