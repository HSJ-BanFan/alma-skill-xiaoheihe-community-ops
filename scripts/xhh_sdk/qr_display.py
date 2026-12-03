"""Local short-lived QR images. Encoding and PNG output need only Python."""
from __future__ import annotations

import os
from pathlib import Path
import struct
import sys
import tempfile
import zlib

from .qrcodegen import QrCode, DataTooLongError
from .web_auth import WebAuthError


def _matrix(content):
    try:
        return QrCode.encode_binary(content.encode("utf-8"), QrCode.Ecc.MEDIUM)
    except (DataTooLongError, UnicodeError):
        raise WebAuthError("web_qr_content_too_large") from None


def png_bytes(content: str, *, scale: int = 6) -> bytes:
    qr = _matrix(content)
    size = (qr.get_size() + 8) * scale
    rows = bytearray()
    for y in range(size):
        rows.append(0)
        for x in range(size):
            rows.append(0 if qr.get_module(x // scale - 4, y // scale - 4) else 255)

    def chunk(name, data):
        return struct.pack(">I", len(data)) + name + data + struct.pack(">I", zlib.crc32(name + data))

    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", size, size, 8, 0, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(bytes(rows))) + chunk(b"IEND", b""))


class QrDisplay:
    """Clean up only the inode created in this instance's exclusive private directory."""

    def __init__(self, mode="png", *, stream=None):
        if mode not in {"png", "terminal"}:
            raise WebAuthError("web_qr_display_invalid")
        self.mode = mode
        self.stream = stream or sys.stderr
        self.directory = None
        self.path = None
        self.inode = None

    def __enter__(self):
        return self

    def show(self, challenge):
        if self.mode == "terminal":
            qr = _matrix(challenge.qr_url)
            for y in range(-4, qr.get_size() + 4):
                print("".join("██" if qr.get_module(x, y) else "  "
                              for x in range(-4, qr.get_size() + 4)), file=self.stream)
            return
        image = png_bytes(challenge.qr_url)
        try:
            self.directory = Path(tempfile.mkdtemp(prefix="xhh-web-qr-"))
            self.directory.chmod(0o700)
            if os.name == "nt":
                from .accounts import _restrict_directory
                _restrict_directory(self.directory)
            self.path = self.directory / "challenge.png"
            flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0)
            flags |= getattr(os, "O_NOFOLLOW", 0)
            with os.fdopen(os.open(self.path, flags, 0o600), "wb") as stream:
                self.inode = os.fstat(stream.fileno()).st_ino
                stream.write(image)
                stream.flush()
            print(f"QR image: {self.path}\nScan with the 小黑盒 App and confirm. "
                  "The private image is removed when this command exits.", file=self.stream)
        except OSError:
            raise WebAuthError("web_qr_image_unavailable") from None

    def __exit__(self, *_):
        if self.path is not None and self.inode is not None:
            try:
                info = self.path.lstat()
                if not self.path.is_symlink() and info.st_ino == self.inode:
                    self.path.unlink()
            except FileNotFoundError:
                pass
            except OSError:
                raise WebAuthError("web_qr_cleanup_failed") from None
        if self.directory is not None:
            try:
                self.directory.rmdir()
            except OSError:
                # A caller's unrelated file or a replacement inode must survive.
                if not self.directory.exists() or any(self.directory.iterdir()):
                    return
                raise WebAuthError("web_qr_cleanup_failed") from None
