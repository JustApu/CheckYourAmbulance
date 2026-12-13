import io
import struct
import unittest
from unittest.mock import patch

from cya.deficiencies.photo_scan import (
    PhotoFlagged,
    PhotoScanUnavailable,
    scan_upload,
)


class ClamSocket:
    def __init__(self, reply=b"stream: OK\0"):
        self.reply = reply
        self.sent = []
        self.timeout = None
        self.path = None

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def settimeout(self, timeout):
        self.timeout = timeout

    def connect(self, path):
        self.path = path

    def sendall(self, data):
        self.sent.append(data)

    def recv(self, _size):
        reply, self.reply = self.reply, b""
        return reply


class PhotoScanTests(unittest.TestCase):
    def test_clean_upload_uses_bounded_instream_and_restores_file_position(self):
        sock = ClamSocket()
        source = io.BytesIO(b"header-and-image")
        source.seek(3)
        with patch("cya.deficiencies.photo_scan.socket.socket", return_value=sock):
            scan_upload(source, socket_path="/run/clamav/clamd.ctl")

        self.assertEqual(source.tell(), 3)
        self.assertEqual(sock.path, "/run/clamav/clamd.ctl")
        self.assertGreater(sock.timeout, 0)
        self.assertLessEqual(sock.timeout, 15)
        self.assertEqual(
            b"".join(sock.sent),
            b"zINSTREAM\0" + struct.pack("!I", 16) + b"header-and-image" + struct.pack("!I", 0),
        )

    def test_flagged_file_is_not_reported_clean(self):
        sock = ClamSocket(b"stream: Eicar-Test-Signature FOUND\0")
        with patch("cya.deficiencies.photo_scan.socket.socket", return_value=sock):
            with self.assertRaises(PhotoFlagged):
                scan_upload(io.BytesIO(b"bad"), socket_path="clamd")

    def test_unknown_reply_fails_closed(self):
        sock = ClamSocket(b"stream: ERROR\0")
        with patch("cya.deficiencies.photo_scan.socket.socket", return_value=sock):
            with self.assertRaises(PhotoScanUnavailable):
                scan_upload(io.BytesIO(b"file"), socket_path="clamd")

    def test_missing_scanner_configuration_fails_closed(self):
        with patch("cya.deficiencies.photo_scan.socket.socket") as make_socket:
            with self.assertRaises(PhotoScanUnavailable):
                scan_upload(io.BytesIO(b"file"), socket_path="")
        make_socket.assert_not_called()


if __name__ == "__main__":
    unittest.main()
