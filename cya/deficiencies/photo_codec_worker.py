"""One-request stdin/stdout protocol for the systemd-confined photo decoder service."""

import json
import struct
import sys

MAX_UPLOAD_BYTES = 20_000_000
MAX_PIXELS = 50_000_000
MAX_EDGE = 2048
MAX_OUTPUT_BYTES = 20_000_000


class TooManyPixels(Exception):
    """A still image exceeds the approved decoded-pixel budget."""


class UnsupportedPhoto(Exception):
    """The bytes do not represent an approved still-photo format."""


def _read_exact(stream, length):
    result = bytearray()
    while len(result) < length:
        chunk = stream.read(min(64 * 1024, length - len(result)))
        if not chunk:
            raise EOFError("incomplete request frame")
        result.extend(chunk)
    return bytes(result)


def _content_kind(prefix):
    if prefix.startswith(b"\xff\xd8\xff"):
        return "JPEG"
    if prefix.startswith(b"\x89PNG\r\n\x1a\n"):
        return "PNG"
    if len(prefix) >= 12 and prefix[4:8] == b"ftyp":
        brands = {prefix[8:12]}
        brands.update(prefix[i : i + 4] for i in range(16, min(len(prefix), 64), 4))
        if brands.intersection({b"avif", b"avis", b"hevc", b"hevx", b"hevm", b"hevs", b"msf1"}):
            return None
        if brands.intersection({b"heic", b"heix", b"heim", b"heis", b"mif1"}):
            return "HEIC"
    return None


def _decode(data):
    import io
    import warnings

    from PIL import Image, ImageCms, ImageOps
    from pillow_heif import register_heif_opener

    kind = _content_kind(data[:64])
    if kind is None:
        raise ValueError("unsupported content")
    register_heif_opener(decode_threads=1)
    Image.MAX_IMAGE_PIXELS = MAX_PIXELS
    formats = ("JPEG", "PNG", "HEIF")
    expected_format = {"JPEG": "JPEG", "PNG": "PNG", "HEIC": "HEIF"}[kind]
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            with Image.open(io.BytesIO(data), formats=formats) as image:
                jpeg_mpo = kind == "JPEG" and image.format == "MPO"
                if image.format != expected_format and not jpeg_mpo:
                    raise UnsupportedPhoto
                if jpeg_mpo:
                    # MPF JPEGs may contain previews/depth maps; only the primary JPEG is a photo.
                    image.seek(0)
                elif getattr(image, "n_frames", 1) != 1 or getattr(image, "is_animated", False):
                    raise UnsupportedPhoto
                width, height = image.size
                if width < 1 or height < 1 or width * height > MAX_PIXELS:
                    raise TooManyPixels
                if kind == "JPEG":
                    image.draft("RGB", (MAX_EDGE, MAX_EDGE))
                image.load()

                # libheif applies the HEIF irot property. EXIF transpose could rotate it twice.
                oriented = ImageOps.exif_transpose(image) if kind != "HEIC" else image.copy()
                oriented.thumbnail((MAX_EDGE, MAX_EDGE), Image.Resampling.LANCZOS)

                alpha = (
                    oriented.convert("RGBA").getchannel("A")
                    if "A" in oriented.getbands() or "transparency" in oriented.info
                    else None
                )
                color = oriented.convert("RGB")
                profile = oriented.info.get("icc_profile")
                # pillow-heif/libheif decodes HEIF into sRGB by default; do not apply the carried
                # source ICC/NCLX metadata a second time. Pillow leaves JPEG/PNG samples in their
                # embedded ICC space, so convert those explicitly before dropping the profile.
                if profile and kind != "HEIC":
                    try:
                        color = ImageCms.profileToProfile(
                            color,
                            ImageCms.ImageCmsProfile(io.BytesIO(profile)),
                            ImageCms.createProfile("sRGB"),
                            outputMode="RGB",
                            renderingIntent=0,
                        )
                    except (ImageCms.PyCMSError, OSError, ValueError):
                        # Invalid source profiles fall back to the decoded RGB samples. The
                        # decoder's stderr is discarded by systemd, so no profile data is logged.
                        pass
                if alpha is not None:
                    rgba = Image.merge("RGBA", (*color.split(), alpha))
                    background = Image.new("RGBA", rgba.size, (255, 255, 255, 255))
                    background.alpha_composite(rgba)
                    color = background.convert("RGB")

                # Rebuilding from pixels drops EXIF, GPS, ICC, XMP, comments and decoder metadata.
                clean = Image.frombytes("RGB", color.size, color.tobytes())
                output = io.BytesIO()
                clean.save(output, format="JPEG", quality=90, optimize=True)
                jpeg = output.getvalue()
                if len(jpeg) > MAX_OUTPUT_BYTES:
                    raise ValueError("encoded size limit")
                return jpeg, clean.width, clean.height
    except (Image.DecompressionBombError, Image.DecompressionBombWarning) as exc:
        raise TooManyPixels from exc


def _write_reply(status, jpeg=b"", width=None, height=None):
    header = {"status": status}
    if status == "OK":
        header.update(width=width, height=height)
    encoded = json.dumps(header, separators=(",", ":")).encode("ascii")
    sys.stdout.buffer.write(struct.pack("!I", len(encoded)))
    sys.stdout.buffer.write(encoded)
    sys.stdout.buffer.write(struct.pack("!I", len(jpeg)))
    if jpeg:
        sys.stdout.buffer.write(jpeg)
    sys.stdout.buffer.flush()


def main():
    try:
        size = struct.unpack("!I", _read_exact(sys.stdin.buffer, 4))[0]
        if not 0 < size <= MAX_UPLOAD_BYTES:
            _write_reply("REJECTED")
            return 0
        data = _read_exact(sys.stdin.buffer, size)
        jpeg, width, height = _decode(data)
        _write_reply("OK", jpeg, width, height)
    except TooManyPixels:
        _write_reply("TOO_MANY_PIXELS")
    except UnsupportedPhoto:
        _write_reply("TYPE_NOT_ACCEPTED")
    except Exception:
        # No file paths, input bytes or native parser diagnostics cross the process boundary.
        try:
            _write_reply("REJECTED")
        except OSError:
            return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
