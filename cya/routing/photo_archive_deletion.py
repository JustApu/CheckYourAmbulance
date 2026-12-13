"""Operator-only deletion from the photo archive, using a separate delete credential."""

import json
import re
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
    """Permanently delete one deterministic object and verify all B2 versions are gone."""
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

    def versions_remain():
        parent, filename = object_id.rsplit("/", 1)
        stem, suffix = filename.rsplit(".", 1)
        old_version = re.compile(
            rf"{re.escape(stem)}-v\d{{4}}-\d{{2}}-\d{{2}}-\d{{6}}-\d{{3}}\.{re.escape(suffix)}"
        )
        result = _run(["--b2-versions", "lsjson", parent])
        if result.returncode != 0:
            raise PhotoArchiveDeleteUnavailable("archive versions could not be verified")
        try:
            entries = json.loads(result.stdout)
        except (TypeError, ValueError) as exc:
            raise PhotoArchiveDeleteUnavailable("archive versions response was invalid") from exc
        if not isinstance(entries, list):
            raise PhotoArchiveDeleteUnavailable("archive versions response was invalid")
        return any(
            isinstance(entry, dict)
            and isinstance(entry.get("Name"), str)
            and (entry["Name"] == filename or old_version.fullmatch(entry["Name"]))
            for entry in entries
        )

    present = exists()
    if present:
        result = _run(["deletefile", object_id])
        if result.returncode != 0:
            raise PhotoArchiveDeleteUnavailable("archive object deletion failed")

    # B2 can retain old versions behind a hide marker. Cleanup is scoped to this exact object path.
    result = _run(["cleanup", object_id])
    if result.returncode != 0:
        raise PhotoArchiveDeleteUnavailable("archive old versions could not be removed")
    if exists():
        raise PhotoArchiveDeleteUnavailable("archive object remains after deletion")
    if versions_remain():
        raise PhotoArchiveDeleteUnavailable("archive object versions remain after deletion")
    return "deleted" if present else "already_absent"
