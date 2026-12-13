import ast
import io
import json
import struct
import tempfile
import unittest
from pathlib import Path
from subprocess import CompletedProcess
from unittest.mock import patch

from django.test import override_settings
from PIL import Image

from cya.deficiencies.photo_archive import PhotoArchiveUnavailable, archive_object_exists
from cya.deficiencies.photo_codec_worker import _content_kind, _decode
from cya.deficiencies.photo_processing import (
    MAX_UPLOAD_BYTES,
    PhotoProcessingUnavailable,
    PhotoRefusedByScan,
    PhotoRejected,
    accepted_content_kind,
    process_upload,
)
from cya.deficiencies.photo_archive import PhotoArchiveUnavailable, archive_object_exists
from cya.deficiencies.photo_scan import PhotoFlagged


class DecoderSocket:
    def __init__(self, reply):
        self.reply = bytearray(reply)
        self.sent = bytearray()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def settimeout(self, _timeout):
        pass

    def connect(self, path):
        self.path = path

    def sendall(self, data):
        self.sent.extend(data)

    def recv(self, count):
        data = self.reply[:count]
        del self.reply[:count]
        return bytes(data)


def response_frame(jpeg, width=640, height=480):
    header = json.dumps(
        {"status": "OK", "width": width, "height": height}, separators=(",", ":")
    ).encode("ascii")
    return struct.pack("!I", len(header)) + header + struct.pack("!I", len(jpeg)) + jpeg


class PhotoProcessingTests(unittest.TestCase):
    def test_archive_object_status_uses_read_only_rclone_config(self):
        with (
            override_settings(
                CYA_PHOTO_ARCHIVE_REMOTE="photos:bucket/prefix",
                CYA_PHOTO_ARCHIVE_CONFIG="/etc/cya/read-only.conf",
                CYA_PHOTO_RCLONE_BINARY="/usr/bin/rclone",
            ),
            patch(
                "cya.deficiencies.photo_archive.subprocess.run",
                return_value=CompletedProcess([], 0),
            ) as run,
        ):
            self.assertTrue(
                archive_object_exists(
                    "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa",
                    "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb",
                )
            )
        args = run.call_args.args[0]
        object_id = (
            "photos:bucket/prefix/aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa/"
            "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb.jpg"
        )
        self.assertEqual(args[-3:], ["lsjson", "--stat", object_id])
        self.assertEqual(args[1:3], ["--config", "/etc/cya/read-only.conf"])

    def test_archive_object_status_only_treats_not_found_as_absent(self):
        with (
            override_settings(
                CYA_PHOTO_ARCHIVE_REMOTE="photos:bucket/prefix",
                CYA_PHOTO_ARCHIVE_CONFIG="/etc/cya/read-only.conf",
                CYA_PHOTO_RCLONE_BINARY="/usr/bin/rclone",
            ),
            patch(
                "cya.deficiencies.photo_archive.subprocess.run",
                return_value=CompletedProcess([], 4),
            ),
        ):
            self.assertFalse(
                archive_object_exists(
                    "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa",
                    "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb",
                )
            )

    def test_archive_object_status_fails_closed_on_unknown_result(self):
        with (
            override_settings(
                CYA_PHOTO_ARCHIVE_REMOTE="photos:bucket/prefix",
                CYA_PHOTO_ARCHIVE_CONFIG="/etc/cya/read-only.conf",
                CYA_PHOTO_RCLONE_BINARY="/usr/bin/rclone",
            ),
            patch(
                "cya.deficiencies.photo_archive.subprocess.run",
                return_value=CompletedProcess([], 5),
            ),
        ):
            with self.assertRaises(PhotoArchiveUnavailable):
                archive_object_exists(
                    "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa",
                    "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb",
                )

    def test_mpo_signature_is_jpeg_and_only_primary_image_is_decoded(self):
        first = Image.new("RGB", (32, 24), "red")
        second = Image.new("RGB", (16, 12), "blue")
        encoded = io.BytesIO()
        first.save(encoded, format="MPO", save_all=True, append_images=[second])
        mpo = encoded.getvalue()

        self.assertEqual(_content_kind(mpo[:64]), "JPEG")
        with Image.open(io.BytesIO(mpo)) as image:
            self.assertEqual(image.format, "MPO")
            self.assertEqual(image.n_frames, 2)
        jpeg, width, height = _decode(mpo)
        self.assertTrue(jpeg.startswith(b"\xff\xd8\xff"))
        self.assertEqual((width, height), first.size)

    def test_heif_decoder_uses_one_decode_thread(self):
        encoded = io.BytesIO()
        Image.new("RGB", (8, 8), "red").save(encoded, format="JPEG")

        with patch("pillow_heif.register_heif_opener") as register:
            _decode(encoded.getvalue())

        register.assert_called_once_with(decode_threads=1)
    def test_pillow_heif_import_stays_inside_standalone_decoder(self):
        repository = Path(__file__).resolve().parents[3]
        allowed = Path("cya/deficiencies/photo_codec_worker.py")
        for source in (repository / "cya").rglob("*.py"):
            relative = source.relative_to(repository)
            tree = ast.parse(source.read_text(encoding="utf-8"), filename=str(relative))
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    modules = [alias.name for alias in node.names]
                elif isinstance(node, ast.ImportFrom):
                    modules = [node.module or ""]
                else:
                    continue
                if any(
                    name == "pillow_heif" or name.startswith("pillow_heif.") for name in modules
                ):
                    self.assertEqual(relative, allowed)
        decoder = ast.parse(
            (repository / allowed).read_text(encoding="utf-8"), filename=str(allowed)
        )
        for node in ast.walk(decoder):
            if isinstance(node, ast.Import):
                modules = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom):
                modules = [node.module or ""]
            else:
                continue
            self.assertFalse(any(name == "cya" or name.startswith("cya.") for name in modules))

    def test_content_sniff_accepts_only_still_photo_signatures(self):
        self.assertEqual(accepted_content_kind(b"\xff\xd8\xffrest"), "JPEG")
        self.assertEqual(accepted_content_kind(b"\x89PNG\r\n\x1a\nrest"), "PNG")
        self.assertEqual(accepted_content_kind(b"\x00\x00\x00\x18ftypheic"), "HEIC")
        self.assertEqual(accepted_content_kind(b"\x00\x00\x00\x18ftypheim"), "HEIC")
        self.assertIsNone(accepted_content_kind(b"\x00\x00\x00\x18ftypavif"))
        self.assertIsNone(accepted_content_kind(b"\x00\x00\x00\x18ftypavis"))
        self.assertIsNone(accepted_content_kind(b"\x00\x00\x00\x18ftyphevc"))
        self.assertIsNone(accepted_content_kind(b"\x00\x00\x00\x18ftyphevm"))
        self.assertIsNone(accepted_content_kind(b"\x00\x00\x00\x18ftypavif"))
        self.assertIsNone(accepted_content_kind(b"not an image"))

    def test_oversized_upload_is_rejected_before_scanning(self):
        source = io.BytesIO(b"\xff\xd8\xff" + b"x" * MAX_UPLOAD_BYTES)
        with tempfile.TemporaryDirectory() as temp:
            with self.assertRaises(PhotoRejected):
                process_upload(
                    source,
                    scanner_socket="clamd",
                    decoder_socket="decoder",
                    temp_root=temp,
                    scanner=lambda *_args, **_kwargs: self.fail("oversize file was scanned"),
                )
            self.assertEqual(list(Path(temp).iterdir()), [])

    def test_staging_filesystem_errors_are_retryable(self):
        source = io.BytesIO(b"\xff\xd8\xffsynthetic")
        with tempfile.TemporaryDirectory() as temp:
            with self.assertRaises(PhotoProcessingUnavailable):
                process_upload(
                    source,
                    scanner_socket="clamd",
                    decoder_socket="decoder",
                    temp_root=Path(temp, "missing"),
                )

    def test_bad_signature_is_rejected_before_scanning_or_decoding(self):
        source = io.BytesIO(b"MZ executable")
        with tempfile.TemporaryDirectory() as temp:
            with patch("cya.deficiencies.photo_processing.socket.socket") as start_worker:
                with self.assertRaises(PhotoRejected):
                    process_upload(
                        source,
                        scanner_socket="clamd",
                        decoder_socket="decoder",
                        temp_root=temp,
                        scanner=lambda *_args, **_kwargs: self.fail("bad file was scanned"),
                    )
            start_worker.assert_not_called()
            self.assertEqual(list(Path(temp).iterdir()), [])

    def test_flagged_upload_is_refused_before_decoder_connect(self):
        source = io.BytesIO(b"\xff\xd8\xffsynthetic")

        def flagged(*_args, **_kwargs):
            raise PhotoFlagged("synthetic scanner finding")

        with tempfile.TemporaryDirectory() as temp:
            with patch("cya.deficiencies.photo_processing.socket.socket") as start_worker:
                with self.assertRaises(PhotoRefusedByScan):
                    process_upload(
                        source,
                        scanner_socket="clamd",
                        decoder_socket="decoder",
                        temp_root=temp,
                        scanner=flagged,
                    )
            start_worker.assert_not_called()
            self.assertEqual(list(Path(temp).iterdir()), [])

    def test_clean_upload_is_scanned_before_isolated_conversion_and_cleaned(self):
        source = io.BytesIO(b"\xff\xd8\xffinput")
        order = []
        jpeg = (
            b"\xff\xd8"
            b"\xff\xc0\x00\x11\x08\x01\xe0\x02\x80\x03"
            b"\x01\x11\x00\x02\x11\x00\x03\x11\x00"
            b"\xff\xd9"
        )
        decoder = DecoderSocket(response_frame(jpeg))

        def clean_scan(fileobj, *, socket_path):
            order.append("scan")
            self.assertEqual(socket_path, "clamd")
            self.assertEqual(fileobj.read(), b"\xff\xd8\xffinput")

        with tempfile.TemporaryDirectory() as temp:
            with patch("cya.deficiencies.photo_processing.socket.socket", return_value=decoder):
                result = process_upload(
                    source,
                    scanner_socket="clamd",
                    decoder_socket="/run/cya-photo-decode.sock",
                    temp_root=temp,
                    scanner=clean_scan,
                )
            self.assertEqual(result, (jpeg, 640, 480))
            self.assertEqual(order, ["scan"])
            self.assertEqual(decoder.path, "/run/cya-photo-decode.sock")
            self.assertEqual(
                bytes(decoder.sent),
                struct.pack("!I", 8) + b"\xff\xd8\xffinput",
            )
            self.assertEqual(list(Path(temp).iterdir()), [])
        self.assertEqual(source.tell(), 0)

    def test_decoder_refusal_is_not_treated_as_success(self):
        source = io.BytesIO(b"\xff\xd8\xffinput")
        with tempfile.TemporaryDirectory() as temp:
            with patch(
                "cya.deficiencies.photo_processing.socket.socket",
                side_effect=OSError("socket missing"),
            ):
                with self.assertRaises(PhotoProcessingUnavailable):
                    process_upload(
                        source,
                        scanner_socket="clamd",
                        decoder_socket="/run/cya-photo-decode.sock",
                        temp_root=temp,
                        scanner=lambda *_args, **_kwargs: None,
                    )
            self.assertEqual(list(Path(temp).iterdir()), [])


if __name__ == "__main__":
    unittest.main()
