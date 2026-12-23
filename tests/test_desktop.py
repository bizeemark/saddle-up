"""GNOME gets the xdg-desktop-portal platform theme (GNOME's file picker); KDE is untouched."""

import os
import sys
import unittest
from unittest import mock

PROJECT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, PROJECT)
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

try:
    from saddleup.gui.app import portal_theme_args
except ImportError:                       # the package build has no PySide6
    portal_theme_args = None

PORTAL = ["-platformtheme", "xdgdesktopportal"]


@unittest.skipIf(portal_theme_args is None, "needs PySide6")
class PortalThemeTest(unittest.TestCase):
    def args(self, desktop, qt_args=(), available=True, **extra):
        env = {"XDG_CURRENT_DESKTOP": desktop, **extra}
        return portal_theme_args(list(qt_args), env, available)

    def test_gnome_gets_the_portal(self):
        self.assertEqual(self.args("GNOME"), PORTAL)
        self.assertEqual(self.args("ubuntu:GNOME"), PORTAL)

    def test_kde_and_others_untouched(self):
        for desktop in ("KDE", "XFCE", "", "X-Cinnamon"):
            self.assertEqual(self.args(desktop), [], desktop)

    def test_user_choice_wins(self):
        self.assertEqual(self.args("GNOME", QT_QPA_PLATFORMTHEME="gtk3"), [])
        self.assertEqual(self.args("GNOME", QT_QPA_PLATFORMTHEME=""), [])
        self.assertEqual(self.args("GNOME", ["-platformtheme", "gtk3"]), [])
        self.assertEqual(self.args("GNOME", ["-platformtheme=gtk3"]), [])

    def test_no_plugin_no_change(self):
        self.assertEqual(self.args("GNOME", available=False), [])



@unittest.skipIf(portal_theme_args is None, "needs PySide6")
class DarkModeTest(unittest.TestCase):
    """GNOME's dark mode: Qt keeps light colours there, so the app sets dark ones."""

    def setUp(self):
        from PySide6.QtGui import QPalette
        from PySide6.QtWidgets import QApplication
        from saddleup.gui import desktop
        self.desktop = desktop
        self.qapp = QApplication.instance() or QApplication([])
        self.qapp.setPalette(QPalette())
        self.addCleanup(lambda: self.qapp.setPalette(QPalette()))

    def follow(self, dark):
        with mock.patch.object(self.desktop, "gnome_prefers_dark", return_value=dark):
            follower = self.desktop._FollowGnome(self.qapp)
        self.addCleanup(follower.deleteLater)
        self.addCleanup(lambda: self.qapp.applicationStateChanged.disconnect(
            follower._state_changed))
        return follower

    def test_follows_the_setting_both_ways(self):
        from saddleup.gui.app import STATUS_COLOURS, STATUS_COLOURS_DARK, status_colour
        light = self.qapp.palette()
        follower = self.follow(True)
        self.assertTrue(self.desktop.is_dark(self.qapp.palette()))
        self.assertEqual(status_colour("mounted"), STATUS_COLOURS_DARK["mounted"])
        with mock.patch.object(self.desktop, "gnome_prefers_dark", return_value=False):
            follower.update()
        self.assertEqual(self.qapp.palette(), light)
        self.assertEqual(status_colour("mounted"), STATUS_COLOURS["mounted"])

    def test_a_dark_desktop_theme_is_kept(self):
        theme = self.desktop.dark_palette()
        self.qapp.setPalette(theme)
        for dark in (True, False):
            self.assertFalse(self.follow(dark).ours)
            self.assertEqual(self.qapp.palette(), theme)

    def test_other_desktops_are_left_alone(self):
        with mock.patch.dict(os.environ, {"XDG_CURRENT_DESKTOP": "KDE"}), \
                mock.patch.object(self.desktop, "_FollowGnome") as follow:
            self.desktop.use_desktop_style(self.qapp)
        follow.assert_not_called()

    def test_no_gsettings(self):
        with mock.patch.object(self.desktop.subprocess, "run", side_effect=FileNotFoundError):
            self.assertIsNone(self.desktop.gnome_prefers_dark())


if __name__ == "__main__":
    unittest.main()
