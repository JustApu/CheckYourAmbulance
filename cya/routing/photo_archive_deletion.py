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


def delete_archive_object(agency_id, file_identifier, *, kind="JPEG"):
    """Permanently delete one deterministic object and verify all B2 versions are gone.

    ``kind`` is the stored file's kind, from the purge marker: a JPEG photo, or an incident's
    PDF document (PHO-10), whose object ends ``.pdf``.
    """
    try:
        object_id = archive_object_id(agency_id, file_identifier, kind=kind)
    except PhotoArchiveUnavailable as exc:
        raise PhotoArchiveDeleteUnavailable("archive object identity is invalid") from exc

    parent, filename = object_id.rsplit("/", 1)
    stem, suffix = filename.rsplit(".", 1)
    old_version = re.compile(
        rf"{re.escape(stem)}-v\d{{4}}-\d{{2}}-\d{{2}}-\d{{6}}-\d{{3}}\.{re.escape(suffix)}"
    )

    def exists():
        # B2 has no real directories: rclone answers `lsjson --stat` for a missing (or hidden)
        # object with return code 0 and a directory entry. Only a file entry with this exact
        # name means the object is present.
        result = _run(["lsjson", "--stat", object_id])
        if result.returncode == 4:  # rclone's documented File not found result
            return False
        if result.returncode != 0:
            raise PhotoArchiveDeleteUnavailable("archive object status could not be verified")
        try:
            entry = json.loads(result.stdout)
        except (TypeError, ValueError) as exc:
            raise PhotoArchiveDeleteUnavailable(
                "archive object status response was invalid"
            ) from exc
        if not isinstance(entry, dict) or not isinstance(entry.get("IsDir"), bool):
            raise PhotoArchiveDeleteUnavailable("archive object status response was invalid")
        if entry["IsDir"]:
            return False
        if entry.get("Name") != filename:
            raise PhotoArchiveDeleteUnavailable("archive object status response was invalid")
        return True

    def remaining_versions():
        result = _run(["--b2-versions", "lsjson", parent])
        if result.returncode != 0:
            raise PhotoArchiveDeleteUnavailable("archive versions could not be verified")
        try:
            entries = json.loads(result.stdout)
        except (TypeError, ValueError) as exc:
            raise PhotoArchiveDeleteUnavailable("archive versions response was invalid") from exc
        if not isinstance(entries, list):
            raise PhotoArchiveDeleteUnavailable("archive versions response was invalid")
        return [
            entry["Name"]
            for entry in entries
            if isinstance(entry, dict)
            and isinstance(entry.get("Name"), str)
            and (entry["Name"] == filename or old_version.fullmatch(entry["Name"]))
        ]

    present = exists()
    if present:
        result = _run(["deletefile", object_id])
        if result.returncode != 0:
            raise PhotoArchiveDeleteUnavailable("archive object deletion failed")

    # B2 keeps earlier versions when a file is hidden, or deleted without a hard delete (the
    # archive key can hide a file but never remove a version). `rclone cleanup` on a single
    # file does nothing, so delete each version of this exact object by its version name.
    versions = remaining_versions()
    for name in versions:
        result = _run(["--b2-versions", "deletefile", f"{parent}/{name}"])
        if result.returncode != 0:
            raise PhotoArchiveDeleteUnavailable("archive object version could not be removed")
    if exists():
        raise PhotoArchiveDeleteUnavailable("archive object remains after deletion")
    if remaining_versions():
        raise PhotoArchiveDeleteUnavailable("archive object versions remain after deletion")
    return "deleted" if present or versions else "already_absent"
