"""Icons on GNOME: names Adwaita lacks fall back to its equivalents and -symbolic icons."""

import os
import sys
import tempfile
import unittest
from unittest import mock

PROJECT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, PROJECT)
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

try:
    from PySide6.QtGui import QColor, QGuiApplication, QIcon, QPalette
    from PySide6.QtCore import QSize
    from PySide6.QtWidgets import QApplication, QDialogButtonBox, QStyleFactory
except ImportError:                       # the package build has no PySide6
    QGuiApplication = None

ADWAITA = "/usr/share/icons/Adwaita/symbolic"


@unittest.skipIf(QGuiApplication is None or not os.path.isdir(ADWAITA),
                 "needs PySide6 and the Adwaita icon theme")
class AdwaitaTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.qapp = QApplication.instance() or QApplication([])
        cls.old = (QIcon.themeSearchPaths(), QIcon.themeName())
        QIcon.setThemeSearchPaths(["/usr/share/icons"])
        QIcon.setThemeName("Adwaita")

    @classmethod
    def tearDownClass(cls):
        QIcon.setThemeSearchPaths(cls.old[0])
        QIcon.setThemeName(cls.old[1])

    def test_every_icon_the_window_uses_is_found(self):
        from saddleup.gui.icons import theme_icon
        for name in ("list-add", "document-edit", "network-connect", "view-list-text",
                     "dialog-ok-apply", "document-import", "document-export",
                     "flatpak-discover", "application-menu", "folder-gdrive", "im-google"):
            self.assertFalse(theme_icon(name).isNull(), name)

    def test_symbolic_icons_take_the_text_colour(self):
        from saddleup.gui.icons import theme_icon
        palette = QPalette(QGuiApplication.palette())
        palette.setColor(QPalette.ColorRole.WindowText, QColor("#ffffff"))
        old = QGuiApplication.palette()
        QGuiApplication.setPalette(palette)
        try:
            img = theme_icon("list-add").pixmap(QSize(16, 16)).toImage()
        finally:
            QGuiApplication.setPalette(old)
        centre = img.pixelColor(8, 8)
        self.assertGreater(centre.alpha(), 200)
        self.assertEqual((centre.red(), centre.green(), centre.blue()), (255, 255, 255))

    def test_gnome_prefers_symbolic_over_legacy_full_colour_icons(self):
        from saddleup.gui.icons import theme_icon
        svg = ('<svg xmlns="http://www.w3.org/2000/svg" width="16" height="16">'
               '<rect width="16" height="16" fill="#{}"/></svg>')
        with tempfile.TemporaryDirectory() as tmp:
            folder = os.path.join(tmp, "Mixed", "scalable")
            os.makedirs(folder)
            with open(os.path.join(tmp, "Mixed", "index.theme"), "w") as f:
                f.write("[Icon Theme]\nName=Mixed\nDirectories=scalable\n\n[scalable]\n"
                        "Size=16\nMinSize=8\nMaxSize=512\nType=Scalable\n")
            # The old theme has the exact name, the new one only a symbolic equivalent
            for name in ("network-connect", "network-wired-symbolic"):
                with open(os.path.join(folder, name + ".svg"), "w") as f:
                    f.write(svg.format("ff0000"))
            QIcon.setThemeSearchPaths([tmp])
            QIcon.setThemeName("Mixed")
            try:
                for desktop, name in (("GNOME", "network-wired-symbolic"),
                                      ("ubuntu:GNOME", "network-wired-symbolic"),
                                      ("KDE", "network-connect"), ("", "network-connect")):
                    with mock.patch.dict(os.environ, {"XDG_CURRENT_DESKTOP": desktop}):
                        self.assertEqual(theme_icon("network-connect").name(), name, desktop)
            finally:
                QIcon.setThemeSearchPaths(["/usr/share/icons"])
                QIcon.setThemeName("Adwaita")

    def test_gnome_dialog_buttons_have_no_icons(self):
        from saddleup.gui.desktop import use_desktop_style
        old = self.qapp.style().objectName()
        with mock.patch.dict(os.environ, {"XDG_CURRENT_DESKTOP": "KDE"}):
            before = self.qapp.style()
            use_desktop_style(self.qapp)
            self.assertIs(self.qapp.style(), before)
        try:
            with mock.patch.dict(os.environ, {"XDG_CURRENT_DESKTOP": "GNOME"}):
                use_desktop_style(self.qapp)
            box = QDialogButtonBox(QDialogButtonBox.StandardButton.Cancel)
            self.assertTrue(box.buttons()[0].icon().isNull())
        finally:
            self.qapp.setStyle(QStyleFactory.create(old or "Fusion"))


if __name__ == "__main__":
    unittest.main()
