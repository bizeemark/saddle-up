"""Icons on GNOME: names Adwaita lacks fall back to its equivalents and -symbolic icons."""

import os
import sys
import unittest

PROJECT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, PROJECT)
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

try:
    from PySide6.QtGui import QColor, QGuiApplication, QIcon, QPalette
    from PySide6.QtCore import QSize
except ImportError:                       # the package build has no PySide6
    QGuiApplication = None

ADWAITA = "/usr/share/icons/Adwaita/symbolic"


@unittest.skipIf(QGuiApplication is None or not os.path.isdir(ADWAITA),
                 "needs PySide6 and the Adwaita icon theme")
class AdwaitaTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.qapp = QGuiApplication.instance() or QGuiApplication([])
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


if __name__ == "__main__":
    unittest.main()
