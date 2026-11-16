#!/usr/bin/env python
"""Verify NASA Earthdata authentication and DAAC reachability. Downloads nothing.

What this script does, in order
-------------------------------
1. Loads credentials from ``.env`` (and reports which mechanism would be used).
2. Authenticates against NASA Earthdata Login (EDL) via
   :func:`terramind.acquisition.auth.authenticate`.
3. Probes the three archive endpoints TerraMind will need, over plain HTTPS,
   without sending any request body, credentials, or reading any response body
   -- so no file is downloaded and no quota is consumed.

Why step 3 is reported separately from step 2
---------------------------------------------
These answer different questions:

* "Authenticated" means EDL accepted the username/password (or token) and
  issued a session. It says nothing about a specific archive.
* "Reachable" means the host answered on port 443 and returned an HTTP status.
  It says nothing about whether the account is authorised, because the probe is
  **unauthenticated**. An HTTP 401 here is the *expected, healthy* answer for a
  protected archive: the server is alive and correctly refusing anonymous
  access.

So a green authentication result plus a 401 from NSIDC is a good outcome, not a
failure. Conflating the two is a classic way to "verify" a pipeline that will
fail on its first real download.

Usage
-----
    .\\.venv\\Scripts\\python.exe scripts\\check_auth.py
    .\\.venv\\Scripts\\python.exe scripts\\check_auth.py --skip-reachability
"""

from __future__ import annotations

import argparse
import logging
from dataclasses import dataclass
from pathlib import Path

import requests

from terramind.acquisition.auth import (
    DEFAULT_ENV_FILE,
    USERNAME_ENV_VAR,
    AuthError,
    authenticate,
    credential_source,
    load_env_file,
    netrc_available,
)

EXIT_OK = 0
EXIT_AUTH_FAILED = 1

HTTP_TIMEOUT_SECONDS = 20.0


@dataclass(frozen=True, slots=True)
class DaacEndpoint:
    """A root URL of an NASA DAAC that TerraMind will read from."""

    key: str
    label: str
    url: str
    datasets: str


# Root data URLs, not granule URLs. Each matches the *provider* of the
# corresponding collection pinned in configs/data.yaml:
#   GPM_3IMERGDF  -> C2723754864-GES_DISC   (GES DISC, on-prem)
#   SPL4SMGP      -> C3480440870-NSIDC_CPRD (NSIDC, Earthdata Cloud/"CPRD")
#   MOD13Q1       -> C1748066515-LPCLOUD    (LP DAAC, cloud; MODIS v061 is
#                                            requested through AppEEARS anyway)
# The NSIDC entry deliberately uses the cloud host: the collection's provider
# is NSIDC_CPRD, and the legacy on-prem data pool (n5eil01u.ecs.nsidc.org) is
# being retired.
ENDPOINTS: tuple[DaacEndpoint, ...] = (
    DaacEndpoint(
        key="ges_disc",
        label="NASA GES DISC",
        url="https://gpm1.gesdisc.eosdis.nasa.gov/data/",
        datasets="IMERG Final precipitation (GPM_3IMERGDF v07)",
    ),
    DaacEndpoint(
        key="nsidc",
        label="NASA NSIDC DAAC (cloud)",
        url="https://data.nsidc.earthdatacloud.nasa.gov/",
        datasets="SMAP L4 soil moisture (SPL4SMGP v008)",
    ),
    DaacEndpoint(
        key="lp_daac",
        label="NASA LP DAAC",
        url="https://e4ftl01.cr.usgs.gov/",
        datasets="MODIS MOD13Q1 v061 (acquired via AppEEARS)",
    ),
)

_VERDICT_LABELS = {
    "ok": "REACHABLE",
    "auth_gated": "REACHABLE (login required)",
    "path": "REACHABLE (no directory listing)",
    "http_error": "REACHABLE (unexpected status)",
    "unreachable": "UNREACHABLE",
}


@dataclass(frozen=True, slots=True)
class Probe:
    endpoint: DaacEndpoint
    status: int | None
    verdict: str
    detail: str

    @property
    def label(self) -> str:
        return _VERDICT_LABELS[self.verdict]


def probe(endpoint: DaacEndpoint, timeout: float) -> Probe:
    """Send one bodiless HTTPS request and classify the answer.

    ``stream=True`` plus an immediate ``close()`` means the response body is
    never read into memory or written to disk, so this cannot accidentally turn
    into a download.
    """
    try:
        response = requests.get(
            endpoint.url,
            timeout=timeout,
            stream=True,
            allow_redirects=True,
            # A descriptive UA keeps NASA's access logs readable and is polite.
            headers={"User-Agent": "terramind-auth-check/0.1 (Phase 1)"},
        )
    except requests.RequestException as exc:
        # Exception text is a network diagnostic (DNS, TLS, timeout profiler),
        # never a credential.
        return Probe(endpoint, None, "unreachable", f"{type(exc).__name__}: {exc}")

    status = response.status_code
    response.close()

    if 200 <= status < 300:
        return Probe(endpoint, status, "ok", "archive answered anonymously")
    if status in (401, 403):
        return Probe(
            endpoint,
            status,
            "auth_gated",
            "protected archive refusing anonymous access - expected, not an error",
        )
    if status in (404, 405):
        return Probe(
            endpoint,
            status,
            "path",
            "host is alive but does not serve a listing at this path - expected for this DAAC",
        )
    if status >= 500:
        return Probe(
            endpoint, status, "http_error", "archive reachable but reporting a server error"
        )
    return Probe(endpoint, status, "http_error", f"unexpected HTTP {status}")


def _print_credentials_section(env_file: Path) -> None:
    print("1. Credential source")
    print(f"   .env file       : {env_file} ({'found' if env_file.is_file() else 'not present'})")
    print(f"   netrc file      : {'found' if netrc_available() else 'not found'}")
    source = credential_source()
    print(f"   will use        : {source if source else 'NOTHING AVAILABLE'}")
    print()


def _print_probe_section(probes: list[Probe]) -> None:
    print("3. Archive reachability (unauthenticated probes, no data downloaded)")
    width = max(len(p.endpoint.label) for p in probes)
    for result in probes:
        status = "-" if result.status is None else str(result.status)
        print(f"   {result.endpoint.label:<{width}}  {result.label:<28} HTTP {status}")
        print(f"   {'':<{width}}  {result.endpoint.datasets}")
        print(f"   {'':<{width}}  {result.detail}")
    print()
    print("   NOTE: reachability proves the host answers on HTTPS. It does not prove")
    print("   that your Earthdata account is authorised for a protected archive, and")
    print("   an HTTP 401 above is the normal answer for anonymous probes.")
    print()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Verify NASA Earthdata authentication and archive reachability "
        "without downloading any data."
    )
    parser.add_argument(
        "--env-file",
        type=Path,
        default=DEFAULT_ENV_FILE,
        help=f"path to the .env file (default: {DEFAULT_ENV_FILE})",
    )
    parser.add_argument(
        "--persist",
        action="store_true",
        help="also write the credentials to ~/.netrc (off by default)",
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=HTTP_TIMEOUT_SECONDS,
        help=f"per-request timeout in seconds (default: {HTTP_TIMEOUT_SECONDS:g})",
    )
    parser.add_argument(
        "--skip-reachability",
        action="store_true",
        help="only check Earthdata Login authentication, skip the DAAC probes",
    )
    args = parser.parse_args(argv)

    logging.basicConfig(
        level=logging.INFO,
        format="%(levelname)s %(name)s: %(message)s",
    )

    print("=" * 78)
    print("TerraMind AI - NASA Earthdata authentication check (Phase 1)")
    print("This script authenticates and probes endpoints. It downloads no data.")
    print("=" * 78)
    print()

    load_env_file(args.env_file)
    _print_credentials_section(args.env_file)

    print("2. Earthdata Login (EDL)")
    try:
        result = authenticate(persist=args.persist, env_file=args.env_file)
    except AuthError as exc:
        print("   AUTHENTICATION FAILED")
        print()
        for line in str(exc).splitlines():
            print(f"   {line}")
        print()
        print(f"Hint: copy .env.example to .env and set {USERNAME_ENV_VAR} and the")
        print("      matching password for your account at https://urs.earthdata.nasa.gov/")
        print()
        print("RESULT: not authenticated.")
        return EXIT_AUTH_FAILED

    print(f"   AUTHENTICATION SUCCEEDED - {result}")
    print()

    if args.skip_reachability:
        print("3. Archive reachability - skipped on request.")
        print()
    else:
        probes = [probe(endpoint, args.timeout) for endpoint in ENDPOINTS]
        _print_probe_section(probes)

    print("RESULT: authenticated against NASA Earthdata Login.")
    print("Next phase will discover and download the specific granules.")
    return EXIT_OK


if __name__ == "__main__":
    raise SystemExit(main())
