"""GNOME gets the xdg-desktop-portal platform theme (GNOME's file picker); KDE is untouched."""

import os
import sys
import unittest

PROJECT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, PROJECT)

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


if __name__ == "__main__":
    unittest.main()
