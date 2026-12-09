"""Exceptions shared by discovery and acquisition.

Separate small classes rather than one, because each CLI reports its failures
separately: "AppEEARS was unreachable" and "CMR returned no hits" need different
words in the report, and a caller may reasonably retry one and not the other.

The download family is split on the same principle. A 403 is a credentials
problem that retrying cannot fix; a dropped connection is worth another attempt
because the transfer can resume from the bytes already on disk.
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


class DownloadError(RuntimeError):
    """A file could not be transferred, or failed a size/integrity check.

    Covers the direct-download path (SMAP granules) rather than the AppEEARS
    bundle path, which has its own subclass above. Subclasses ``RuntimeError``
    because it is not a discovery failure: the catalogue answered correctly and
    the bytes did not arrive.
    """


class DownloadTransientError(DownloadError):
    """A retryable transport or server-side failure.

    Dropped connections, timeouts and 5xx responses belong here. The partial
    ``.part`` file is deliberately kept on disk so the next attempt can resume
    with an HTTP Range request instead of starting from zero.
    """


class DownloadAuthError(DownloadError):
    """The server refused the credentials (HTTP 401) or the grant (HTTP 403).

    Retrying cannot fix this, so it is a distinct class: the download loop
    stops immediately and the message never includes a token or a password.
    """


class SmapSelectionError(DiscoveryError):
    """The discovered SMAP granules are not the approved daily sample.

    Raised for a duplicate granule, two granules claiming the same calendar
    day, a filename that does not parse, or a selection whose size is not the
    one the plan approved. Stopping here is cheaper than downloading the wrong
    13 GiB.
    """
