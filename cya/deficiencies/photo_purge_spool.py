"""Durable, private single-database handoff files for photo purge (SPEC PHO-7 / FS-8)."""

import json
import os
import re
import secrets
import stat
import uuid
from pathlib import Path

MAX_SPOOL_BYTES = 32_768
_UUID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
_KINDS = {"purges", "acks", "restore-purges", "restore-cursor"}


class PhotoPurgeSpoolError(OSError):
    """The local purge handoff spool could not safely read or write a record."""


def _uuid(value):
    value = str(value)
    if not _UUID.fullmatch(value) or str(uuid.UUID(value)) != value:
        raise PhotoPurgeSpoolError("invalid spool identifier")
    return value


def _directory(path, *, create=False):
    path = Path(path)
    try:
        if create:
            path.mkdir(mode=0o700, parents=True, exist_ok=True)
        info = path.lstat()
        if stat.S_ISLNK(info.st_mode) or not stat.S_ISDIR(info.st_mode):
            raise PhotoPurgeSpoolError("spool path is not a real directory")
        if info.st_mode & 0o077:
            path.chmod(0o700)
        return path
    except OSError as exc:
        raise PhotoPurgeSpoolError("spool directory is unavailable") from exc


def _agency_dir(root, agency_id, kind, *, create=False):
    if kind not in _KINDS:
        raise PhotoPurgeSpoolError("unknown spool record kind")
    agency_id = _uuid(agency_id)
    root = _directory(root, create=create)
    agency_dir = _directory(root / agency_id, create=create)
    return _directory(agency_dir / kind, create=create)


def _canonical(payload):
    try:
        content = json.dumps(
            payload, ensure_ascii=True, allow_nan=False, separators=(",", ":"), sort_keys=True
        ).encode("ascii")
    except (TypeError, ValueError, UnicodeEncodeError) as exc:
        raise PhotoPurgeSpoolError("spool record is not canonical JSON") from exc
    if not 1 <= len(content) <= MAX_SPOOL_BYTES:
        raise PhotoPurgeSpoolError("spool record size is invalid")
    return content


def _read_path(path):
    try:
        descriptor = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
        with os.fdopen(descriptor, "rb", closefd=True) as source:
            info = os.fstat(source.fileno())
            if (
                not stat.S_ISREG(info.st_mode)
                or info.st_mode & 0o077
                or not 1 <= info.st_size <= MAX_SPOOL_BYTES
            ):
                raise PhotoPurgeSpoolError("spool record has invalid type or size")
            content = source.read(MAX_SPOOL_BYTES + 1)
            if len(content) != info.st_size:
                raise PhotoPurgeSpoolError("spool record changed while being read")
            return content
    except OSError as exc:
        raise PhotoPurgeSpoolError("spool record could not be read safely") from exc


def _fsync_dir(path):
    descriptor = os.open(path, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def write_record(root, kind, agency_id, operation_id, payload):
    """Atomically create a spool record; an existing identical record is a safe replay."""
    operation_id = _uuid(operation_id)
    directory = _agency_dir(root, agency_id, kind, create=True)
    destination = directory / f"{operation_id}.json"
    content = _canonical(payload)
    temporary = directory / f".{operation_id}.{secrets.token_hex(16)}.tmp"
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
        try:
            os.link(temporary, destination, follow_symlinks=False)
        except FileExistsError:
            if _read_path(destination) != content:
                raise PhotoPurgeSpoolError(
                    "existing spool record conflicts with this operation"
                ) from None
        temporary.unlink()
        _fsync_dir(directory)
    except OSError as exc:
        raise PhotoPurgeSpoolError("spool record could not be committed") from exc
    finally:
        if descriptor is not None:
            os.close(descriptor)
        try:
            temporary.unlink()
        except FileNotFoundError:
            pass
    return destination


def replace_record(root, kind, agency_id, operation_id, payload):
    """Atomically replace one private cursor or state record."""
    operation_id = _uuid(operation_id)
    directory = _agency_dir(root, agency_id, kind, create=True)
    destination = directory / f"{operation_id}.json"
    content = _canonical(payload)
    temporary = directory / f".{operation_id}.{secrets.token_hex(16)}.tmp"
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
        os.replace(temporary, destination)
        _fsync_dir(directory)
    except OSError as exc:
        raise PhotoPurgeSpoolError("spool state could not be committed") from exc
    finally:
        if descriptor is not None:
            os.close(descriptor)
        try:
            temporary.unlink()
        except FileNotFoundError:
            pass
    return destination


def read_record(root, kind, agency_id, operation_id):
    operation_id = _uuid(operation_id)
    directory = _agency_dir(root, agency_id, kind)
    content = _read_path(directory / f"{operation_id}.json")
    try:
        value = json.loads(content)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise PhotoPurgeSpoolError("spool record is malformed") from exc
    if not isinstance(value, dict):
        raise PhotoPurgeSpoolError("spool record must be a JSON object")
    return value


def remove_record(root, kind, agency_id, operation_id, *, missing_ok=False):
    operation_id = _uuid(operation_id)
    if missing_ok:
        root_path = Path(root)
        try:
            root_path.lstat()
        except FileNotFoundError:
            return False
        root_path = _directory(root_path)
        agency_path = root_path / _uuid(agency_id)
        try:
            agency_path.lstat()
        except FileNotFoundError:
            return False
        agency_path = _directory(agency_path)
        if kind not in _KINDS:
            raise PhotoPurgeSpoolError("unknown spool record kind")
        directory = agency_path / kind
        try:
            directory.lstat()
        except FileNotFoundError:
            return False
        directory = _directory(directory)
    else:
        directory = _agency_dir(root, agency_id, kind)
    path = directory / f"{operation_id}.json"
    try:
        info = path.lstat()
        if not stat.S_ISREG(info.st_mode):
            raise PhotoPurgeSpoolError("spool record is not a regular file")
        path.unlink()
        _fsync_dir(directory)
        return True
    except FileNotFoundError:
        return False
    except OSError as exc:
        raise PhotoPurgeSpoolError("spool record could not be removed") from exc


def pending_purges(root, *, limit=100):
    """Yield at most `limit` (agency UUID, operation UUID, path) purge spool entries."""
    if not 1 <= limit <= 1000:
        raise ValueError("spool page limit must be from 1 through 1000")
    try:
        root = _directory(root)
    except PhotoPurgeSpoolError as exc:
        if not Path(root).exists():
            return
        raise exc
    found = 0
    try:
        for agency_entry in os.scandir(root):
            if not _UUID.fullmatch(agency_entry.name):
                continue
            if not agency_entry.is_dir(follow_symlinks=False):
                raise PhotoPurgeSpoolError("agency spool entry is not a real directory")
            purge_dir = Path(agency_entry.path) / "purges"
            try:
                _directory(purge_dir)
            except PhotoPurgeSpoolError:
                if not purge_dir.is_symlink() and not purge_dir.exists():
                    continue
                raise
            for entry in os.scandir(purge_dir):
                if not entry.name.endswith(".json"):
                    continue
                operation_id = entry.name[:-5]
                if not _UUID.fullmatch(operation_id) or not entry.is_file(follow_symlinks=False):
                    continue
                yield agency_entry.name, operation_id, Path(entry.path)
                found += 1
                if found >= limit:
                    return
    except OSError as exc:
        raise PhotoPurgeSpoolError("purge spool scan failed") from exc


def pending_records(root, kind, agency_id, *, limit=100):
    """List a bounded page of safe records for one agency and handoff stage."""
    if not 1 <= limit <= 10000:
        raise ValueError("spool page limit must be from 1 through 10000")
    if kind not in _KINDS:
        raise PhotoPurgeSpoolError("unknown spool record kind")
    agency_id = _uuid(agency_id)
    root = Path(root)
    if not root.exists() and not root.is_symlink():
        return []
    _directory(root)
    agency_dir = root / agency_id
    if not agency_dir.exists() and not agency_dir.is_symlink():
        return []
    _directory(agency_dir)
    directory = agency_dir / kind
    if not directory.exists() and not directory.is_symlink():
        return []
    _directory(directory)
    results = []
    try:
        for entry in os.scandir(directory):
            if not entry.name.endswith(".json"):
                continue
            operation_id = entry.name[:-5]
            if not _UUID.fullmatch(operation_id):
                continue
            if not entry.is_file(follow_symlinks=False):
                raise PhotoPurgeSpoolError("spool entry is not a regular file")
            results.append((agency_id, operation_id, Path(entry.path)))
            if len(results) >= limit:
                break
    except OSError as exc:
        raise PhotoPurgeSpoolError("spool scan failed") from exc
    return results
