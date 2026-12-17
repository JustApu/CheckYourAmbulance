"""Bounded upload staging, malware scan and isolated image conversion (SPEC PHO-1–4), and the
unaltered, scanned PDF documents of property incidents (PHO-10)."""

import hashlib
import json
import os
import socket
import struct
import tempfile
import time
from pathlib import Path

MAX_UPLOAD_BYTES = 20_000_000
MAX_OUTPUT_BYTES = 20_000_000
MAX_RESPONSE_HEADER_BYTES = 256
MAX_PIXELS = 50_000_000
MAX_EDGE = 2048
DECODE_TIMEOUT_SECONDS = 15
PDF_SIGNATURE = b"%PDF-"


class PhotoRejected(Exception):
    """The uploaded bytes are disallowed or cannot be safely decoded."""

    status = 422
    code = "PHOTO_UNREADABLE"


class PhotoTooLarge(PhotoRejected):
    status = 413
    code = "PHOTO_TOO_LARGE"


class PhotoTypeNotAccepted(PhotoRejected):
    status = 415
    code = "PHOTO_TYPE_NOT_ACCEPTED"


class PhotoRefusedByScan(PhotoRejected):
    code = "PHOTO_REFUSED_BY_SCAN"


class PhotoTooManyPixels(PhotoRejected):
    status = 422
    code = "PHOTO_TOO_MANY_PIXELS"


class PhotoScanUnavailable(Exception):
    """No authoritative malware scanner result was received."""


class PhotoProcessingUnavailable(Exception):
    """The isolated decoder was unavailable or did not return a valid response."""


def is_pdf(prefix):
    """A PDF document is recognized by its content, never by its name or browser type."""
    return prefix.startswith(PDF_SIGNATURE)


def accepted_content_kind(prefix):
    """Identify allowed still-photo signatures; never trust filename or browser MIME type."""
    if prefix.startswith(b"\xff\xd8\xff"):
        return "JPEG"
    if prefix.startswith(b"\x89PNG\r\n\x1a\n"):
        return "PNG"
    # ISO BMFF major and compatible brands. HEVC image-sequence brands are deliberately refused.
    if len(prefix) >= 12 and prefix[4:8] == b"ftyp":
        brands = {prefix[8:12]}
        brands.update(prefix[i : i + 4] for i in range(16, min(len(prefix), 64), 4))
        if brands.intersection({b"avif", b"avis", b"hevc", b"hevx", b"hevm", b"hevs", b"msf1"}):
            return None
        if brands.intersection({b"heic", b"heix", b"heim", b"heis", b"mif1"}):
            return "HEIC"
    return None


def _read_exact(client, length, deadline):
    chunks = bytearray()
    while len(chunks) < length:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError("photo decoder timed out")
        client.settimeout(remaining)
        chunk = client.recv(min(64 * 1024, length - len(chunks)))
        if not chunk:
            raise PhotoProcessingUnavailable("photo decoder closed before completing its reply")
        chunks.extend(chunk)
    return bytes(chunks)


def _set_deadline_timeout(client, deadline):
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise TimeoutError("photo decoder timed out")
    client.settimeout(remaining)


def _jpeg_dimensions(image):
    """Read JPEG SOF dimensions without invoking a second image decoder."""
    if len(image) < 4 or image[:2] != b"\xff\xd8" or image[-2:] != b"\xff\xd9":
        raise PhotoProcessingUnavailable("photo decoder returned malformed JPEG bytes")
    offset = 2
    sof_markers = {0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF}
    while offset < len(image):
        if image[offset] != 0xFF:
            raise PhotoProcessingUnavailable("photo decoder returned malformed JPEG markers")
        while offset < len(image) and image[offset] == 0xFF:
            offset += 1
        if offset >= len(image):
            break
        marker = image[offset]
        offset += 1
        if marker in {0xD8, 0xD9, 0x01, *range(0xD0, 0xD8)}:
            continue
        if offset + 2 > len(image):
            break
        segment_length = int.from_bytes(image[offset : offset + 2], "big")
        if segment_length < 2 or offset + segment_length > len(image):
            raise PhotoProcessingUnavailable("photo decoder returned malformed JPEG segment")
        if marker in sof_markers:
            if segment_length < 8:
                raise PhotoProcessingUnavailable("photo decoder returned malformed JPEG frame")
            height = int.from_bytes(image[offset + 3 : offset + 5], "big")
            width = int.from_bytes(image[offset + 5 : offset + 7], "big")
            return width, height
        if marker == 0xDA:
            break
        offset += segment_length
    raise PhotoProcessingUnavailable("photo decoder returned JPEG without dimensions")


def _decode_over_socket(source_path, socket_path):
    if not socket_path:
        raise PhotoProcessingUnavailable("photo decoder socket is not configured")
    size = source_path.stat().st_size
    if not 0 < size <= MAX_UPLOAD_BYTES:
        raise PhotoTooLarge("photo exceeds the upload size limit")
    deadline = time.monotonic() + DECODE_TIMEOUT_SECONDS
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError("photo decoder timed out")
            client.settimeout(remaining)
            client.connect(socket_path)
            _set_deadline_timeout(client, deadline)
            client.sendall(struct.pack("!I", size))
            with source_path.open("rb") as source:
                while chunk := source.read(64 * 1024):
                    _set_deadline_timeout(client, deadline)
                    client.sendall(chunk)
            header_size = struct.unpack("!I", _read_exact(client, 4, deadline))[0]
            if not 1 <= header_size <= MAX_RESPONSE_HEADER_BYTES:
                raise PhotoProcessingUnavailable("photo decoder returned an invalid header size")
            header_bytes = _read_exact(client, header_size, deadline)
            try:
                header = json.loads(header_bytes.decode("ascii"))
                output_size = struct.unpack("!I", _read_exact(client, 4, deadline))[0]
            except (UnicodeError, ValueError, TypeError, struct.error) as exc:
                raise PhotoProcessingUnavailable(
                    "photo decoder returned a malformed header"
                ) from exc
            if header == {"status": "REJECTED"} and output_size == 0:
                raise PhotoRejected("photo could not be decoded safely")
            if header == {"status": "TOO_MANY_PIXELS"} and output_size == 0:
                raise PhotoTooManyPixels("photo exceeds the pixel limit")
            if header == {"status": "TYPE_NOT_ACCEPTED"} and output_size == 0:
                raise PhotoTypeNotAccepted("photo format is not accepted")
            if (
                not isinstance(header, dict)
                or set(header) != {"status", "width", "height"}
                or header["status"] != "OK"
                or output_size > MAX_OUTPUT_BYTES
                or output_size < 4
            ):
                raise PhotoProcessingUnavailable("photo decoder returned an invalid result")
            width, height = header["width"], header["height"]
            if (
                isinstance(width, bool)
                or isinstance(height, bool)
                or not isinstance(width, int)
                or not isinstance(height, int)
                or not 1 <= width <= MAX_EDGE
                or not 1 <= height <= MAX_EDGE
            ):
                raise PhotoProcessingUnavailable("photo decoder returned invalid dimensions")
            jpeg = _read_exact(client, output_size, deadline)
            if _jpeg_dimensions(jpeg) != (width, height):
                raise PhotoProcessingUnavailable("photo decoder dimensions did not match its JPEG")
            return jpeg, width, height
    except (OSError, TimeoutError, struct.error) as exc:
        raise PhotoProcessingUnavailable("photo decoder is unavailable") from exc


def process_upload(source, *, scanner_socket, decoder_socket, temp_root=None, scanner=None):
    """Return a metadata-free JPEG and dimensions, or refuse without storing anything.

    The request upload is copied in bounded chunks to a private temporary directory, scanned
    before it is sent to the systemd-confined decoder. The original temporary file is removed on
    every exit path.
    """
    from cya.deficiencies.photo_scan import (
        PhotoFlagged,
        scan_upload,
    )
    from cya.deficiencies.photo_scan import (
        PhotoScanUnavailable as ScannerFailure,
    )

    scan = scanner or scan_upload
    try:
        original_position = source.tell()
        source.seek(0)
        with tempfile.TemporaryDirectory(prefix="cya-photo-", dir=temp_root) as scratch:
            source_path = _stage(source, scratch)
            with source_path.open("rb") as staged:
                prefix = staged.read(64)
                kind = accepted_content_kind(prefix)
                if kind is None:
                    raise PhotoTypeNotAccepted("unsupported photo format")
                staged.seek(0)
                scan(staged, socket_path=scanner_socket)
            return _decode_over_socket(source_path, decoder_socket)
    except PhotoFlagged as exc:
        raise PhotoRefusedByScan("photo was refused by the malware scanner") from exc
    except ScannerFailure as exc:
        raise PhotoScanUnavailable("malware scanner did not confirm a clean result") from exc
    except PhotoProcessingUnavailable:
        raise
    except PhotoRejected:
        raise
    except OSError as exc:
        raise PhotoProcessingUnavailable("photo staging is unavailable") from exc
    except (ValueError, TypeError) as exc:
        raise PhotoRejected("photo upload could not be processed") from exc
    finally:
        try:
            source.seek(original_position)
        except (OSError, UnboundLocalError):
            pass


def _stage(source, scratch):
    """Copy the upload in bounded chunks to a private file in ``scratch``."""
    source_path = Path(scratch, "upload.bin")
    with source_path.open("xb") as target:
        os.chmod(source_path, 0o600)
        total = 0
        while chunk := source.read(64 * 1024):
            total += len(chunk)
            if total > MAX_UPLOAD_BYTES:
                raise PhotoTooLarge("photo exceeds the upload size limit")
            target.write(chunk)
    return source_path


def stage_document(source, *, scanner_socket, temp_root=None, scanner=None):
    """Return a PDF document's bytes unaltered, or refuse without storing anything (PHO-10).

    The upload is staged in bounded chunks to a private temporary directory, recognized by its
    ``%PDF-`` signature and scanned, failing closed, as a photo is (PHO-3). It is not decoded
    or converted. The temporary copy is removed on every exit path.
    """
    from cya.deficiencies.photo_scan import (
        PhotoFlagged,
        scan_upload,
    )
    from cya.deficiencies.photo_scan import (
        PhotoScanUnavailable as ScannerFailure,
    )

    scan = scanner or scan_upload
    try:
        original_position = source.tell()
        source.seek(0)
        with tempfile.TemporaryDirectory(prefix="cya-document-", dir=temp_root) as scratch:
            source_path = _stage(source, scratch)
            with source_path.open("rb") as staged:
                if not is_pdf(staged.read(len(PDF_SIGNATURE))):
                    raise PhotoTypeNotAccepted("unsupported document format")
                staged.seek(0)
                scan(staged, socket_path=scanner_socket)
                staged.seek(0)
                content = staged.read(MAX_UPLOAD_BYTES + 1)
            if not 0 < len(content) <= MAX_UPLOAD_BYTES:
                raise PhotoTooLarge("document exceeds the upload size limit")
            return content
    except PhotoFlagged as exc:
        raise PhotoRefusedByScan("document was refused by the malware scanner") from exc
    except ScannerFailure as exc:
        raise PhotoScanUnavailable("malware scanner did not confirm a clean result") from exc
    except PhotoRejected:
        raise
    except OSError as exc:
        raise PhotoProcessingUnavailable("document staging is unavailable") from exc
    except (ValueError, TypeError) as exc:
        raise PhotoRejected("document upload could not be processed") from exc
    finally:
        try:
            source.seek(original_position)
        except (OSError, UnboundLocalError):
            pass


def original_upload_sha256(source):
    """Hash the original stream for idempotency without loading it into memory."""
    try:
        original_position = source.tell()
        source.seek(0)
        total = 0
        result = hashlib.sha256()
        while chunk := source.read(64 * 1024):
            total += len(chunk)
            if total > MAX_UPLOAD_BYTES:
                raise PhotoTooLarge("photo exceeds the upload size limit")
            result.update(chunk)
        if total == 0:
            raise PhotoTypeNotAccepted("photo is empty")
        return result.hexdigest()
    except PhotoRejected:
        raise
    except (OSError, ValueError, TypeError) as exc:
        raise PhotoRejected("photo upload could not be read") from exc
    finally:
        try:
            source.seek(original_position)
        except (OSError, UnboundLocalError):
            pass
