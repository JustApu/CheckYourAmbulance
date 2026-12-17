"""Immutable off-host photo archive transport for application services.

Deletion remains isolated in cya.routing.photo_archive_deletion and requires a separate
operator-controlled credential.
"""

import hashlib
import os
import re
import subprocess
import tempfile
import uuid
from pathlib import Path

from django.conf import settings

from cya.deficiencies.photo_store import (
    EXTENSIONS,
    MAX_FILE_BYTES,
    PhotoStoreError,
    content_matches_kind,
)

ARCHIVE_TIMEOUT_SECONDS = 120
_SAFE_REMOTE = re.compile(r"^[A-Za-z0-9_.-]+:[A-Za-z0-9_./-]+$")


class PhotoArchiveUnavailable(Exception):
    """The off-host image could not be safely stored or fetched."""


def _uuid(value):
    try:
        parsed = uuid.UUID(str(value))
    except (ValueError, TypeError, AttributeError) as exc:
        raise PhotoArchiveUnavailable("invalid archive identity") from exc
    normalized = str(parsed)
    if normalized != str(value):
        raise PhotoArchiveUnavailable("invalid archive identity")
    return normalized


def _extension(kind):
    try:
        return EXTENSIONS[kind]
    except (KeyError, TypeError):
        raise PhotoArchiveUnavailable("unsupported archived file kind") from None


def _kind_of(object_id):
    """The stored_file kind an archive object name was made for, from its extension."""
    for kind, extension in EXTENSIONS.items():
        if object_id.endswith(f".{extension}"):
            return kind
    raise PhotoArchiveUnavailable("invalid archive object id")


def archive_object_id(organization_id, file_identifier, *, kind="JPEG"):
    """Return the non-secret immutable object name recorded in StoredFileEvent."""
    organization = _uuid(organization_id)
    file_id = _uuid(file_identifier)
    base = settings.CYA_PHOTO_ARCHIVE_REMOTE.rstrip("/")
    if (
        not base
        or not _SAFE_REMOTE.fullmatch(base)
        or any(part in {".", ".."} for part in base.split("/"))
    ):
        raise PhotoArchiveUnavailable("photo archive is not configured safely")
    return f"{base}/{organization}/{file_id}.{_extension(kind)}"


def _run(args):
    binary = str(settings.CYA_PHOTO_RCLONE_BINARY)
    config = str(settings.CYA_PHOTO_ARCHIVE_CONFIG)
    if not Path(binary).is_absolute() or not Path(config).is_absolute():
        raise PhotoArchiveUnavailable("photo archive command is not configured safely")
    try:
        subprocess.run(
            [binary, "--config", config, *args],
            check=True,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            cwd="/",
            env={"PATH": "/usr/bin:/bin", "HOME": "/var/lib/cya"},
            timeout=ARCHIVE_TIMEOUT_SECONDS,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise PhotoArchiveUnavailable("photo archive transfer failed") from exc


def _temporary_photo(content=None, *, kind="JPEG"):
    """Yield a private local path for a bounded file without leaving it on the server."""
    if content is not None and (
        not isinstance(content, bytes)
        or not 4 <= len(content) <= MAX_FILE_BYTES
        or not content_matches_kind(content, kind)
    ):
        raise PhotoArchiveUnavailable("invalid archived photo bytes")
    return tempfile.TemporaryDirectory(prefix="cya-photo-archive-")


def archive_file(organization_id, file_identifier, content, expected_sha256, *, kind="JPEG"):
    """Write one immutable object and read it back before reporting archive success."""
    object_id = archive_object_id(organization_id, file_identifier, kind=kind)
    if hashlib.sha256(content).hexdigest() != expected_sha256:
        raise PhotoStoreError("server photo hash does not match its metadata")
    try:
        with _temporary_photo(content, kind=kind) as temporary:
            path = Path(temporary, f"photo.{_extension(kind)}")
            descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(descriptor, "wb") as target:
                target.write(content)
                target.flush()
                os.fsync(target.fileno())
            try:
                _run(["copyto", "--immutable", str(path), object_id])
            except PhotoArchiveUnavailable as transfer_error:
                # A prior upload may have succeeded even if its agency receipt did not. The retry
                # uses a new temp file (and mtime), so rclone --immutable can reject the existing
                # object. Accept that case only after downloading and verifying the exact bytes.
                try:
                    restored = fetch_archive_file(object_id, expected_sha256)
                except PhotoArchiveUnavailable as fetch_error:
                    raise transfer_error from fetch_error
                if restored != content:
                    raise PhotoArchiveUnavailable(
                        "existing archived photo did not match the uploaded bytes"
                    ) from transfer_error
                return object_id
            restored = fetch_archive_file(object_id, expected_sha256)
            if restored != content:
                raise PhotoArchiveUnavailable("archived photo did not match the uploaded bytes")
    except OSError as exc:
        raise PhotoArchiveUnavailable("photo archive temporary storage is unavailable") from exc
    return object_id


def fetch_archive_file(object_id, expected_sha256):
    """Download into private temporary storage and verify type, size and SHA-256. The kind
    (JPEG or PDF) follows from the object name's extension, which archive_object_id chose."""
    if not isinstance(object_id, str) or not _SAFE_REMOTE.fullmatch(object_id):
        raise PhotoArchiveUnavailable("invalid archive object id")
    if any(part in {".", ".."} for part in object_id.split("/")):
        raise PhotoArchiveUnavailable("invalid archive object id")
    kind = _kind_of(object_id)
    if not isinstance(expected_sha256, str) or not re.fullmatch(r"[0-9a-f]{64}", expected_sha256):
        raise PhotoArchiveUnavailable("invalid archive digest")
    try:
        with _temporary_photo(kind=kind) as temporary:
            path = Path(temporary, f"photo.{_extension(kind)}")
            _run(["copyto", "--immutable", object_id, str(path)])
            try:
                info = path.lstat()
                if (
                    not path.is_file()
                    or path.is_symlink()
                    or not 0 < info.st_size <= MAX_FILE_BYTES
                ):
                    raise PhotoArchiveUnavailable("archive returned an invalid image")
                with path.open("rb") as source:
                    content = source.read(MAX_FILE_BYTES + 1)
            except OSError as exc:
                raise PhotoArchiveUnavailable("archive download is incomplete") from exc
    except OSError as exc:
        raise PhotoArchiveUnavailable("photo archive temporary storage is unavailable") from exc
    if (
        len(content) != info.st_size
        or not content_matches_kind(content, kind)
        or hashlib.sha256(content).hexdigest() != expected_sha256
    ):
        raise PhotoArchiveUnavailable("archive image failed integrity checks")
    return content
