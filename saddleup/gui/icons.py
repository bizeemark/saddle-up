"""Icons from the desktop's icon theme, on KDE and GNOME alike.

The app asks for freedesktop/Breeze icon names. GNOME's Adwaita theme has dropped many of
them and keeps most of the rest only as "-symbolic" icons, which Qt doesn't look for (GTK
does). So theme_icon() tries the name, then GNOME's nearest equivalents, then the
"-symbolic" versions of both. Symbolic icons are drawn in one dark grey, so they are
recoloured to the window's text colour at paint time, the way GTK does, which keeps them
visible in dark mode and greyed out on disabled buttons.

On GNOME the symbolic versions come first: with Adwaita's old full-colour icons installed
too (the adwaita-icon-theme-legacy package), the window would otherwise mix both kinds.
"""

from __future__ import annotations

import os

from PySide6.QtCore import QRect, QSize
from PySide6.QtGui import QGuiApplication, QIcon, QIconEngine, QPainter, QPalette, QPixmap
from PySide6.QtWidgets import QApplication, QProxyStyle, QStyle

# Name the app asks for -> other names to try, nearest first (mostly what Adwaita has)
ALTERNATIVES: dict[str, tuple[str, ...]] = {
    "network-connect": ("network-transmit-receive", "network-wired"),
    "view-list-text": ("text-x-generic", "view-list"),
    "dialog-ok-apply": ("object-select", "emblem-ok", "dialog-ok"),
    "document-import": ("document-open",),
    "document-export": ("document-save", "document-send"),
    "flatpak-discover": ("system-software-install", "package-x-generic"),
    "application-menu": ("open-menu",),
    "folder-network": ("folder-remote",),
    "folder-cloud": ("folder-remote", "folder-network"),
    "folder-gdrive": ("folder-cloud", "folder-remote", "folder-network"),
    "folder-dropbox": ("folder-cloud", "folder-remote", "folder-network"),
    "im-google": ("dialog-password",),
}


def is_gnome(environ=os.environ) -> bool:
    """Whether this is a GNOME session (also Ubuntu's "ubuntu:GNOME" and the like)."""
    return "gnome" in (d.strip().lower()
                       for d in environ.get("XDG_CURRENT_DESKTOP", "").split(":"))


class _PlainButtonsStyle(QProxyStyle):
    """The default style, without Qt's own icons on OK, Cancel and the like: GNOME's
    dialog buttons have none, and Qt would take full-colour ones."""

    def styleHint(self, hint, option=None, widget=None, returnData=None):
        if hint == QStyle.StyleHint.SH_DialogButtonBox_ButtonsHaveIcons:
            return 0
        return super().styleHint(hint, option, widget, returnData)


def use_desktop_style(app: QApplication) -> None:
    """Fit dialog buttons to GNOME; other desktops keep their own style untouched."""
    if is_gnome():
        app.setStyle(_PlainButtonsStyle())


class _TintedEngine(QIconEngine):
    """Draws a symbolic icon in the palette's text colour (greyed out when disabled)."""

    def __init__(self, base: QIcon):
        super().__init__()
        self.base = base

    def clone(self) -> QIconEngine:
        return _TintedEngine(self.base)

    def scaledPixmap(self, size: QSize, mode: QIcon.Mode, state: QIcon.State,
                     scale: float) -> QPixmap:
        pm = self.base.pixmap(size, scale, QIcon.Mode.Normal, state)
        if pm.isNull():
            return pm
        group = (QPalette.ColorGroup.Disabled if mode == QIcon.Mode.Disabled
                 else QPalette.ColorGroup.Active)
        role = (QPalette.ColorRole.HighlightedText if mode == QIcon.Mode.Selected
                else QPalette.ColorRole.WindowText)
        painter = QPainter(pm)
        painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceIn)
        painter.fillRect(pm.rect(), QGuiApplication.palette().color(group, role))
        painter.end()
        return pm

    def pixmap(self, size: QSize, mode: QIcon.Mode, state: QIcon.State) -> QPixmap:
        return self.scaledPixmap(size, mode, state, 1.0)

    def paint(self, painter: QPainter, rect: QRect, mode: QIcon.Mode,
              state: QIcon.State) -> None:
        dpr = painter.device().devicePixelRatioF() if painter.device() else 1.0
        pm = self.scaledPixmap(rect.size(), mode, state, dpr)
        painter.drawPixmap(rect, pm)

    def availableSizes(self, mode: QIcon.Mode = QIcon.Mode.Normal,
                       state: QIcon.State = QIcon.State.Off) -> list[QSize]:
        return self.base.availableSizes(QIcon.Mode.Normal, state)

    def iconName(self) -> str:
        return self.base.name()


def theme_icon(*names: str) -> QIcon:
    """The first of names (each with its ALTERNATIVES) that the icon theme has; symbolic
    versions are recoloured, and come first on GNOME. An empty icon when there's none."""
    candidates: list[str] = []
    for name in names:
        for n in (name, *ALTERNATIVES.get(name, ())):
            if n not in candidates:
                candidates.append(n)
    for suffix in ("-symbolic", "") if is_gnome() else ("", "-symbolic"):
        for n in candidates:
            if QIcon.hasThemeIcon(n + suffix):
                icon = QIcon.fromTheme(n + suffix)
                return QIcon(_TintedEngine(icon)) if suffix else icon
    # Qt's own fallback: "folder-network" -> "folder"
    return QIcon.fromTheme(names[0]) if names else QIcon()

