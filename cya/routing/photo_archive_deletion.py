"""Operator-only deletion from the photo archive, using a separate delete credential."""

import subprocess
from pathlib import Path

from django.conf import settings

from cya.deficiencies.photo_archive import (
    ARCHIVE_TIMEOUT_SECONDS,
    PhotoArchiveUnavailable,
    archive_object_id,
)


class PhotoArchiveDeleteUnavailable(RuntimeError):
    """Archive deletion failed or its outcome could not be safely established."""


def _run(args):
    config = settings.CYA_PHOTO_ARCHIVE_DELETE_CONFIG
    binary = settings.CYA_PHOTO_RCLONE_BINARY
    if not config or not Path(config).is_absolute() or not Path(binary).is_absolute():
        raise PhotoArchiveDeleteUnavailable("operator archive-delete config is not available")
    try:
        return subprocess.run(
            [str(binary), "--config", str(config), *args],
            check=False,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            cwd="/",
            env={"PATH": "/usr/bin:/bin", "HOME": "/var/lib/cya-archive-operator"},
            timeout=ARCHIVE_TIMEOUT_SECONDS,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise PhotoArchiveDeleteUnavailable("archive command failed") from exc


def delete_archive_object(agency_id, file_identifier):
    """Delete one deterministic object and verify absence; tolerate a prior successful deletion."""
    try:
        object_id = archive_object_id(agency_id, file_identifier)
    except PhotoArchiveUnavailable as exc:
        raise PhotoArchiveDeleteUnavailable("archive object identity is invalid") from exc

    def exists():
        result = _run(["lsjson", "--stat", object_id])
        if result.returncode == 4:  # rclone's documented File not found result
            return False
        if result.returncode != 0:
            raise PhotoArchiveDeleteUnavailable("archive object status could not be verified")
        return True

    if not exists():
        return "already_absent"
    result = _run(["deletefile", object_id])
    if result.returncode != 0:
        raise PhotoArchiveDeleteUnavailable("archive object deletion failed")
    if exists():
        raise PhotoArchiveDeleteUnavailable("archive object remains after deletion")
    return "deleted"
