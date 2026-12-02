"""Generate app/resources/icon.png and icon.ico (multi-size) with Qt.

Usage:  python tools/make_icons.py

The .ico contains 16-256 px images (BMP for small sizes, PNG for 128/256), which
Windows Explorer, PyInstaller and Inno Setup all accept.
"""
from __future__ import annotations

import struct
import sys
from pathlib import Path

from PyQt5.QtCore import QBuffer, QByteArray, QIODevice, QPointF, QRectF, Qt
from PyQt5.QtGui import QColor, QGuiApplication, QImage, QPainter, QPainterPath, QPen

ROOT = Path(__file__).resolve().parent.parent
OUT_DIR = ROOT / "app" / "resources"
SIZES = (16, 24, 32, 48, 64, 128, 256)


def draw_icon(size: int) -> QImage:
    """Navy rounded square with a white calendar sheet and a green tick."""
    image = QImage(size, size, QImage.Format_ARGB32)
    image.fill(Qt.transparent)
    p = QPainter(image)
    p.setRenderHint(QPainter.Antialiasing)
    s = size / 256.0

    # background
    p.setPen(Qt.NoPen)
    p.setBrush(QColor("#1F3864"))
    p.drawRoundedRect(QRectF(8 * s, 8 * s, 240 * s, 240 * s), 44 * s, 44 * s)

    # calendar sheet
    sheet = QRectF(48 * s, 60 * s, 160 * s, 148 * s)
    p.setBrush(QColor("#FFFFFF"))
    p.drawRoundedRect(sheet, 16 * s, 16 * s)
    # orange top band
    band = QPainterPath()
    band.addRoundedRect(QRectF(48 * s, 60 * s, 160 * s, 44 * s), 16 * s, 16 * s)
    band.addRect(QRectF(48 * s, 84 * s, 160 * s, 20 * s))
    p.setBrush(QColor("#ED7D31"))
    p.drawPath(band.simplified())
    # rings
    p.setBrush(QColor("#D9E1F2"))
    for x in (88, 168):
        p.drawRoundedRect(QRectF((x - 8) * s, 44 * s, 16 * s, 36 * s), 8 * s, 8 * s)

    # tick
    if size >= 24:
        pen = QPen(QColor("#2E9E4F"), max(2.0, 20 * s), Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin)
        p.setPen(pen)
        p.setBrush(Qt.NoBrush)
        path = QPainterPath(QPointF(92 * s, 158 * s))
        path.lineTo(QPointF(118 * s, 182 * s))
        path.lineTo(QPointF(166 * s, 128 * s))
        p.drawPath(path)
    p.end()
    return image


def png_bytes(image: QImage) -> bytes:
    data = QByteArray()
    buffer = QBuffer(data)
    buffer.open(QIODevice.WriteOnly)
    image.save(buffer, "PNG")
    buffer.close()
    return bytes(data)


def bmp_bytes(image: QImage) -> bytes:
    """32-bit DIB (BITMAPINFOHEADER + BGRA bottom-up rows + empty AND mask)."""
    image = image.convertToFormat(QImage.Format_ARGB32)
    w, h = image.width(), image.height()
    header = struct.pack("<IiiHHIIiiII", 40, w, h * 2, 1, 32, 0, 0, 0, 0, 0, 0)
    rows = []
    for y in range(h - 1, -1, -1):
        ptr = image.constScanLine(y)
        ptr.setsize(w * 4)
        rows.append(bytes(ptr))  # little-endian ARGB32 == BGRA bytes
    mask_stride = ((w + 31) // 32) * 4
    mask = bytes(mask_stride * h)
    return header + b"".join(rows) + mask


def write_ico(path: Path, images: list[QImage]) -> None:
    blobs = [png_bytes(img) if img.width() >= 128 else bmp_bytes(img) for img in images]
    offset = 6 + 16 * len(images)
    directory = b""
    for img, blob in zip(images, blobs):
        w = img.width() if img.width() < 256 else 0
        h = img.height() if img.height() < 256 else 0
        directory += struct.pack("<BBBBHHII", w, h, 0, 0, 1, 32, len(blob), offset)
        offset += len(blob)
    path.write_bytes(struct.pack("<HHH", 0, 1, len(images)) + directory + b"".join(blobs))


def main() -> int:
    app = QGuiApplication.instance() or QGuiApplication(sys.argv)  # needed for painting
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    images = [draw_icon(size) for size in SIZES]
    app.processEvents()
    images[-1].save(str(OUT_DIR / "icon.png"), "PNG")
    write_ico(OUT_DIR / "icon.ico", images)
    print(f"Wrote {OUT_DIR / 'icon.png'} and {OUT_DIR / 'icon.ico'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
