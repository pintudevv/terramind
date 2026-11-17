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
