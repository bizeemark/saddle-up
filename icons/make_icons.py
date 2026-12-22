#!/usr/bin/env python3
"""Builds the Saddle Up PNG icons from icons/source/saddle-up-horseshoe.webp.

Cuts the round badge out of its white background (transparent corners; trims the faint JPEG/WebP rim), then writes
icons/hicolor/<N>x<N>/apps/saddle-up.png for each size KDE uses.
Run with the project's venv:  QT_QPA_PLATFORM=offscreen .venv/bin/python icons/make_icons.py
"""
import os
import sys

from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QGuiApplication, QImage, QPainter, QPainterPath

HERE = os.path.dirname(os.path.abspath(__file__))
SRC = os.path.join(HERE, "source", "saddle-up-horseshoe.webp")
SIZES = (16, 22, 24, 32, 48, 64, 128, 256, 512)
# At these sizes the leather rim and stitching take room from the horseshoe, so zoom in on the
# middle of the badge (keeping a sliver of rim) before scaling down
ZOOM = {16: 0.90, 22: 0.90, 24: 0.90, 32: 0.93}


def badge_bounds(img: QImage) -> tuple[int, int, int, int]:
    """Left, top, right, bottom of the non-white area (the badge)."""
    w, h = img.width(), img.height()

    def dark(x, y):
        c = img.pixelColor(x, y)
        return c.red() + c.green() + c.blue() < 3 * 235

    y = h // 2
    left = next(x for x in range(w) if dark(x, y))
    right = next(x for x in range(w - 1, -1, -1) if dark(x, y))
    x = w // 2
    top = next(y for y in range(h) if dark(x, y))
    bottom = next(y for y in range(h - 1, -1, -1) if dark(x, y))
    return left, top, right, bottom


def cut_out(img: QImage) -> QImage:
    left, top, right, bottom = badge_bounds(img)
    d = max(right - left, bottom - top) + 1
    cx, cy = (left + right) / 2, (top + bottom) / 2
    out = QImage(d, d, QImage.Format.Format_ARGB32_Premultiplied)
    out.fill(Qt.GlobalColor.transparent)
    p = QPainter(out)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
    inset = d * 0.004                      # trims the pale anti-aliased rim of the JPEG
    clip = QPainterPath()
    clip.addEllipse(QRectF(inset, inset, d - 2 * inset, d - 2 * inset))
    p.setClipPath(clip)
    p.drawImage(QRectF(0, 0, d, d), img, QRectF(cx - d / 2, cy - d / 2, d, d))
    p.end()
    return out


def scaled(img: QImage, size: int) -> QImage:
    """Halve repeatedly, then a last smooth step, for a sharp, clean downscale."""
    while img.width() >= size * 2:
        img = img.scaled(img.width() // 2, img.height() // 2,
                         Qt.AspectRatioMode.IgnoreAspectRatio,
                         Qt.TransformationMode.SmoothTransformation)
    return img.scaled(size, size, Qt.AspectRatioMode.IgnoreAspectRatio,
                      Qt.TransformationMode.SmoothTransformation)


def zoomed(badge: QImage, keep: float) -> QImage:
    """The middle `keep` fraction of the badge, masked back to a circle."""
    d = badge.width()
    k = round(d * keep)
    out = QImage(k, k, QImage.Format.Format_ARGB32_Premultiplied)
    out.fill(Qt.GlobalColor.transparent)
    p = QPainter(out)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    clip = QPainterPath()
    clip.addEllipse(QRectF(0, 0, k, k))
    p.setClipPath(clip)
    p.drawImage(0, 0, badge, (d - k) // 2, (d - k) // 2, k, k)
    p.end()
    return out


def main() -> int:
    QGuiApplication(sys.argv[:1])
    src = QImage(SRC)
    if src.isNull():
        print(f"can't read {SRC}", file=sys.stderr)
        return 1
    badge = cut_out(src.convertToFormat(QImage.Format.Format_ARGB32))
    for size in SIZES:
        folder = os.path.join(HERE, "hicolor", f"{size}x{size}", "apps")
        os.makedirs(folder, exist_ok=True)
        scaled(zoomed(badge, ZOOM[size]) if size in ZOOM else badge, size).save(os.path.join(folder, "saddle-up.png"))
    print("badge", badge.width(), "px; sizes", ", ".join(map(str, SIZES)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
