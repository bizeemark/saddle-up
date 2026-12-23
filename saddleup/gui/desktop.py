"""Fitting in with GNOME: light or dark colours, and dialog buttons without icons.

Qt hears about GNOME's dark mode but keeps the light GTK colours: GNOME only changes its
color-scheme setting, not the GTK theme Qt reads them from. So on GNOME the app sets dark
colours itself, when Qt hasn't. Other desktops, KDE included, are left alone.
"""

from __future__ import annotations

import os
import subprocess

from PySide6.QtCore import QObject, Qt
from PySide6.QtGui import QColor, QPalette
from PySide6.QtWidgets import QApplication, QProxyStyle, QStyle


def is_gnome(environ=os.environ) -> bool:
    """Whether this is a GNOME session (also Ubuntu's "ubuntu:GNOME" and the like)."""
    return "gnome" in (d.strip().lower()
                       for d in environ.get("XDG_CURRENT_DESKTOP", "").split(":"))


def is_dark(palette: QPalette) -> bool:
    return (palette.color(QPalette.ColorRole.Window).lightness()
            < palette.color(QPalette.ColorRole.WindowText).lightness())


class _PlainButtonsStyle(QProxyStyle):
    """The default style, without Qt's own icons on OK, Cancel and the like: GNOME's
    dialog buttons have none, and Qt would take full-colour ones."""

    def styleHint(self, hint, option=None, widget=None, returnData=None):
        if hint == QStyle.StyleHint.SH_DialogButtonBox_ButtonsHaveIcons:
            return 0
        return super().styleHint(hint, option, widget, returnData)


def dark_palette() -> QPalette:
    """Colours close to GNOME's own dark ones (Adwaita)."""
    role, group = QPalette.ColorRole, QPalette.ColorGroup
    p = QPalette()
    for r, colour in {
        role.Window: "#2c2c2c", role.WindowText: "#ffffff",
        role.Base: "#1e1e1e", role.AlternateBase: "#262626", role.Text: "#ffffff",
        role.Button: "#3a3a3a", role.ButtonText: "#ffffff", role.BrightText: "#ff7b63",
        role.Light: "#4a4a4a", role.Midlight: "#404040", role.Mid: "#242424",
        role.Dark: "#1a1a1a", role.Shadow: "#000000",
        role.ToolTipBase: "#1e1e1e", role.ToolTipText: "#ffffff",
        role.Highlight: "#3584e4", role.HighlightedText: "#ffffff", role.Accent: "#3584e4",
        role.Link: "#78aeed", role.LinkVisited: "#c4a0e8", role.PlaceholderText: "#a0a0a0",
    }.items():
        p.setColor(r, QColor(colour))
    for r in (role.WindowText, role.Text, role.ButtonText, role.HighlightedText):
        p.setColor(group.Disabled, r, QColor("#969696"))
    p.setColor(group.Disabled, role.Highlight, QColor("#4a4a4a"))
    return p


def gnome_prefers_dark() -> bool | None:
    """GNOME's own setting, or None when it can't be read."""
    try:
        out = subprocess.run(["gsettings", "get", "org.gnome.desktop.interface",
                              "color-scheme"], capture_output=True, text=True, timeout=3,
                             stdin=subprocess.DEVNULL)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return "prefer-dark" in out.stdout if out.returncode == 0 else None


class _FollowGnome(QObject):
    """Keeps the app's colours in step with GNOME's light/dark setting. It looks again when
    Qt reports a change, and when the app is switched to, in case Qt hears nothing (that
    needs the desktop portal)."""

    def __init__(self, app: QApplication):
        super().__init__(app)
        self.app = app
        self.ours = False           # whether the dark colours in use are the ones set here
        app.styleHints().colorSchemeChanged.connect(lambda _scheme: self.update())
        app.applicationStateChanged.connect(self._state_changed)
        self.update()

    def _state_changed(self, state: Qt.ApplicationState) -> None:
        if state == Qt.ApplicationState.ApplicationActive:
            self.update()

    def update(self) -> None:
        dark = gnome_prefers_dark()
        if dark is None:
            dark = self.app.styleHints().colorScheme() == Qt.ColorScheme.Dark
        if dark and not is_dark(self.app.palette()):
            self.ours = True
            self.app.setPalette(dark_palette())
        elif not dark and self.ours:
            self.ours = False
            self.app.setPalette(QPalette())     # back to the desktop's own


def use_desktop_style(app: QApplication) -> None:
    """Fit in with GNOME; other desktops keep their own style and colours untouched."""
    if is_gnome():
        app.setStyle(_PlainButtonsStyle())
        _FollowGnome(app)
