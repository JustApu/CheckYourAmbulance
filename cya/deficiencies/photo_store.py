"""Private, immutable per-agency files: photos and, for property incidents, PDF documents
(SPEC §17.10 FS-2/3, PHO-10)."""

import hashlib
import os
import re
import secrets
import stat
import uuid
from dataclasses import dataclass
from pathlib import Path

MAX_FILE_BYTES = 20_000_000
_HEX_UUID = re.compile(r"^[0-9a-f]{32}$")
# stored_file.kind -> the file-store extension. Only these kinds are stored (PHO-1, PHO-10).
EXTENSIONS = {"JPEG": "jpg", "PDF": "pdf"}
_KIND_BY_EXTENSION = {extension: kind for kind, extension in EXTENSIONS.items()}
_STORED_NAME = re.compile(r"([0-9a-f]{32})\.(jpg|pdf)")


class PhotoStoreError(OSError):
    """The private file store could not safely complete an operation."""


@dataclass(frozen=True)
class PhotoSweepReport:
    orphaned_removed: int = 0
    purged_removed: int = 0

    @property
    def removed(self):
        return self.orphaned_removed + self.purged_removed


def _identifier(value):
    try:
        parsed = uuid.UUID(str(value))
    except (ValueError, TypeError, AttributeError) as exc:
        raise PhotoStoreError("invalid file-store identifier") from exc
    normalized = parsed.hex
    if not _HEX_UUID.fullmatch(normalized):
        raise PhotoStoreError("invalid file-store identifier")
    return normalized


def _agency_directory(root, organization_id, *, create=False, allow_missing=False):
    root = Path(root)
    if not root.is_absolute():
        raise PhotoStoreError("photo store root must be absolute")
    organization = _identifier(organization_id)
    try:
        if create:
            root.mkdir(mode=0o700, parents=True, exist_ok=True)
        root_info = root.lstat()
        if stat.S_ISLNK(root_info.st_mode) or not stat.S_ISDIR(root_info.st_mode):
            raise PhotoStoreError("photo store root is not a private directory")
        if root_info.st_mode & 0o077:
            root.chmod(0o700)
        directory = root / organization
        if create:
            directory.mkdir(mode=0o700, exist_ok=True)
        info = directory.lstat()
        if stat.S_ISLNK(info.st_mode) or not stat.S_ISDIR(info.st_mode):
            raise PhotoStoreError("agency photo directory is not a directory")
        if info.st_mode & 0o077:
            directory.chmod(0o700)
        return directory
    except PhotoStoreError:
        raise
    except FileNotFoundError:
        if create:
            raise PhotoStoreError("agency photo directory could not be created") from None
        if allow_missing:
            return None
        raise PhotoStoreError("agency photo directory does not exist") from None
    except OSError as exc:
        raise PhotoStoreError("private photo directory is unavailable") from exc


def _extension(kind):
    try:
        return EXTENSIONS[kind]
    except (KeyError, TypeError):
        raise PhotoStoreError("unsupported stored file kind") from None


def content_matches_kind(content, kind):
    """Whether ``content`` has the framing of ``kind``: a processed JPEG starts and ends with
    its markers; a PDF document is kept unaltered and starts with ``%PDF-`` (PHO-10)."""
    if kind == "JPEG":
        return content.startswith(b"\xff\xd8\xff") and content.endswith(b"\xff\xd9")
    if kind == "PDF":
        return content.startswith(b"%PDF-")
    return False


def _fsync_directory(path):
    descriptor = os.open(path, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def write_file(root, organization_id, file_identifier, content, *, kind="JPEG"):
    """Create one immutable file of ``kind`` by fsynced temp write and no-overwrite link."""
    file_id = _identifier(file_identifier)
    extension = _extension(kind)
    if (
        not isinstance(content, bytes)
        or not 4 <= len(content) <= MAX_FILE_BYTES
        or not content_matches_kind(content, kind)
    ):
        raise PhotoStoreError("invalid processed file size")
    directory = _agency_directory(root, organization_id, create=True)
    destination = directory / f"{file_id}.{extension}"
    temporary = directory / f".{file_id}.{secrets.token_hex(16)}.tmp"
    descriptor = None
    try:
        descriptor = os.open(
            temporary,
            os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0),
            0o600,
        )
        with os.fdopen(descriptor, "wb", closefd=True) as output:
            descriptor = None
            output.write(content)
            output.flush()
            os.fsync(output.fileno())
        os.link(temporary, destination, follow_symlinks=False)
        temporary.unlink()
        _fsync_directory(directory)
    except FileExistsError as exc:
        raise PhotoStoreError("file identifier already exists") from exc
    except OSError as exc:
        raise PhotoStoreError("private photo write failed") from exc
    finally:
        if descriptor is not None:
            os.close(descriptor)
        try:
            temporary.unlink()
        except FileNotFoundError:
            pass
    return hashlib.sha256(content).hexdigest(), len(content)


def read_file(root, organization_id, file_identifier, *, kind="JPEG"):
    """Read a bounded regular file without following symlinks and verify its digest."""
    file_id = _identifier(file_identifier)
    extension = _extension(kind)
    directory = _agency_directory(root, organization_id)
    path = directory / f"{file_id}.{extension}"
    try:
        descriptor = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
        with os.fdopen(descriptor, "rb", closefd=True) as source:
            info = os.fstat(source.fileno())
            if not stat.S_ISREG(info.st_mode) or not 0 < info.st_size <= MAX_FILE_BYTES:
                raise PhotoStoreError("stored photo has invalid type or size")
            content = source.read(MAX_FILE_BYTES + 1)
            if len(content) != info.st_size:
                raise PhotoStoreError("stored photo changed during read")
            return content, hashlib.sha256(content).hexdigest()
    except FileNotFoundError:
        raise PhotoStoreError("stored photo is unavailable") from None
    except OSError as exc:
        raise PhotoStoreError("private photo read failed") from exc


def delete_file(root, organization_id, file_identifier, *, kind="JPEG"):
    """Delete only the file selected by a validated opaque identifier."""
    file_id = _identifier(file_identifier)
    extension = _extension(kind)
    directory = _agency_directory(root, organization_id, allow_missing=True)
    if directory is None:
        return False
    path = directory / f"{file_id}.{extension}"
    try:
        info = path.lstat()
        if not stat.S_ISREG(info.st_mode):
            raise PhotoStoreError("stored photo is not a regular file")
        path.unlink()
        _fsync_directory(directory)
        return True
    except FileNotFoundError:
        return False
    except OSError as exc:
        raise PhotoStoreError("private photo deletion failed") from exc


def sweep_orphan_files(
    root, organization_id, known_file_ids, *, older_than, limit=100, purge_cleanup_file_ids=()
):
    """Delete old orphans and files with a recorded, acknowledged purge cleanup."""
    if not 1 <= limit <= 1000:
        raise ValueError("orphan sweep limit must be from 1 through 1000")
    directory = _agency_directory(root, organization_id, allow_missing=True)
    if directory is None:
        return PhotoSweepReport()
    known = {_identifier(value) for value in known_file_ids}
    purge_cleanup = {_identifier(value) for value in purge_cleanup_file_ids}
    cutoff = older_than.timestamp() if hasattr(older_than, "timestamp") else float(older_than)
    orphaned_removed = 0
    purged_removed = 0
    inspected = 0
    try:
        for entry in directory.iterdir():
            match = _STORED_NAME.fullmatch(entry.name)
            if match is None:
                continue
            file_id = match.group(1)
            is_purge_cleanup = file_id in purge_cleanup
            if file_id in known and not is_purge_cleanup:
                continue
            info = entry.lstat()
            if not stat.S_ISREG(info.st_mode):
                raise PhotoStoreError("photo cleanup candidate is not a regular file")
            if not is_purge_cleanup and info.st_mtime > cutoff:
                continue
            if inspected >= limit:
                break
            inspected += 1
            delete_file(
                root,
                organization_id,
                str(uuid.UUID(hex=file_id)),
                kind=_KIND_BY_EXTENSION[match.group(2)],
            )
            if is_purge_cleanup:
                purged_removed += 1
            else:
                orphaned_removed += 1
        if inspected:
            _fsync_directory(directory)
        return PhotoSweepReport(orphaned_removed, purged_removed)
    except OSError as exc:
        raise PhotoStoreError("photo cleanup sweep failed") from exc
