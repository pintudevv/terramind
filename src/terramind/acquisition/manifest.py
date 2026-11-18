"""Write discovery manifests to disk, atomically.

Why atomic?
-----------
A manifest is evidence. Half-written evidence is worse than none: the file
parses as JSON right up to the truncation point, so a consumer can read a
"successful" search that actually stopped halfway. Writing to a temporary
file in the same directory and then renaming it into place makes the final
name appear only when the bytes are complete.

Why a filename with a timestamp in it?
--------------------------------------
Manifests are never overwritten. Yesterday's answer and today's answer are
both useful, and the difference between them is real information about how
NASA's catalogue is changing.
"""

from __future__ import annotations

import json
import os
import re
import tempfile
from datetime import datetime
from pathlib import Path
from typing import Any, Final

from terramind.acquisition.config import REPO_ROOT
from terramind.acquisition.models import SearchManifest

#: Default output directory, mirroring ``storage.manifests`` in ``data.yaml``.
DEFAULT_MANIFEST_DIR: Final[Path] = REPO_ROOT / "data" / "interim" / "manifests"

#: Anything that is not a letter, digit, dash or dot becomes a dash.
_UNSAFE = re.compile(r"[^A-Za-z0-9.-]+")


def _slug(value: str) -> str:
    """Make a value safe for a Windows and POSIX filename alike."""
    slug = _UNSAFE.sub("-", value.strip()).strip("-.")
    return slug or "unknown"


def _timestamp_slug(generated_at: str) -> str:
    """Turn an ISO-8601 instant into ``YYYYMMDDTHHMMSSZ``.

    Falls back to a sanitised copy of the raw string if it does not parse,
    which keeps the filename unique even for an unusual timestamp.
    """
    try:
        moment = datetime.fromisoformat(generated_at)
    except ValueError:
        return _slug(generated_at)
    return moment.strftime("%Y%m%dT%H%M%SZ")


def manifest_filename(manifest: SearchManifest) -> str:
    """Deterministic filename for a manifest: source, dataset, instant."""
    return (
        f"{_slug(manifest.source)}__{_slug(manifest.dataset_key)}"
        f"__{_timestamp_slug(manifest.generated_at)}.json"
    )


def write_json_atomic(payload: Any, path: Path) -> Path:
    """Write ``payload`` to ``path`` as indented JSON, atomically.

    Shared by the search manifests and by the acquisition record, so both use
    one proven implementation of "complete or absent, never half a file".

    Parameters
    ----------
    payload:
        Any JSON-serialisable object.
    path:
        Exact destination file. Its parent directory is created if missing.

    Raises
    ------
    OSError
        If the directory cannot be created or the file cannot be written.
    TypeError
        If ``payload`` is not JSON-serialisable.
    """
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(payload, indent=2, ensure_ascii=False) + "\n"

    # ``delete=False`` keeps the file after the handle closes; Windows refuses
    # to replace a file that is still open, so the rename happens after the
    # ``with`` block has closed it.
    temp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            newline="\n",
            dir=path.parent,
            prefix=f".{path.name}-",
            suffix=".tmp",
            delete=False,
        ) as handle:
            temp_path = Path(handle.name)
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp_path, path)
    except BaseException:
        if temp_path is not None:
            temp_path.unlink(missing_ok=True)
        raise

    return path


def write_manifest(
    manifest: SearchManifest,
    directory: Path | None = None,
) -> Path:
    """Serialise ``manifest`` as indented JSON and return the written path.

    Parameters
    ----------
    manifest:
        The record to persist.
    directory:
        Output directory. Created if missing. Defaults to
        :data:`DEFAULT_MANIFEST_DIR`.

    Raises
    ------
    OSError
        If the directory cannot be created or the file cannot be written.
    """
    target_dir = DEFAULT_MANIFEST_DIR if directory is None else directory
    return write_json_atomic(manifest.to_dict(), target_dir / manifest_filename(manifest))
