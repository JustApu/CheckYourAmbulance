"""Fail-closed ClamAV client for one bounded photo upload (SPEC PHO-3)."""

import socket
import struct
import time

MAX_UPLOAD_BYTES = 20_000_000
CHUNK_BYTES = 64 * 1024
MAX_REPLY_BYTES = 4096


class PhotoScanUnavailable(Exception):
    """No authoritative scanner result was received; callers must refuse the upload."""


class PhotoFlagged(Exception):
    """ClamAV identified the upload as malicious."""


def _set_remaining_timeout(client, deadline):
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise TimeoutError("malware scan timed out")
    client.settimeout(remaining)


def scan_upload(fileobj, *, socket_path, timeout=15):
    """Stream a seekable upload to local clamd using its NUL-framed INSTREAM protocol.

    No scanner error, unknown reply, timeout, or over-limit stream is treated as clean.
    The caller owns and deletes the temporary upload regardless of the result.
    """
    if not socket_path:
        raise PhotoScanUnavailable("scanner socket is not configured")

    try:
        original_position = fileobj.tell()
        fileobj.seek(0)
        deadline = time.monotonic() + timeout
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
            _set_remaining_timeout(client, deadline)
            client.connect(socket_path)
            _set_remaining_timeout(client, deadline)
            client.sendall(b"zINSTREAM\0")
            total = 0
            while chunk := fileobj.read(CHUNK_BYTES):
                total += len(chunk)
                if total > MAX_UPLOAD_BYTES:
                    raise PhotoScanUnavailable("upload exceeds scanner stream limit")
                _set_remaining_timeout(client, deadline)
                client.sendall(struct.pack("!I", len(chunk)))
                _set_remaining_timeout(client, deadline)
                client.sendall(chunk)
            _set_remaining_timeout(client, deadline)
            client.sendall(struct.pack("!I", 0))
            reply = bytearray()
            while len(reply) < MAX_REPLY_BYTES and b"\0" not in reply:
                _set_remaining_timeout(client, deadline)
                data = client.recv(min(1024, MAX_REPLY_BYTES - len(reply)))
                if not data:
                    break
                reply.extend(data)
        response = bytes(reply).split(b"\0", 1)[0].decode("ascii", errors="strict")
    except PhotoScanUnavailable:
        raise
    except (OSError, ValueError, UnicodeError, struct.error) as exc:
        raise PhotoScanUnavailable("scanner did not return a usable result") from exc
    finally:
        try:
            fileobj.seek(original_position)
        except (OSError, UnboundLocalError):
            pass

    command, separator, result = response.partition(":")
    if not separator or command != "stream":
        raise PhotoScanUnavailable("scanner returned an unknown result")
    result = result.strip()
    if result == "OK":
        return
    if result.endswith(" FOUND"):
        raise PhotoFlagged("upload was flagged by the malware scanner")
    raise PhotoScanUnavailable("scanner returned an unknown result")
