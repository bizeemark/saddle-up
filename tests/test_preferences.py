"""Preferences: the user's default folder for new mounts, and creating it."""

import json
import os
import sys
import tempfile
import unittest
from unittest import mock

PROJECT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, PROJECT)

from saddleup import common as c  # noqa: E402
from saddleup import helper  # noqa: E402


class MountBaseTest(unittest.TestCase):
    def test_validate(self):
        for ok in ("/var/mnt", "/mnt/", "/media", "/srv", "/data/backups", "/home/alex/nas"):
            self.assertEqual(c.validate_mount_base(ok), ok.rstrip("/"))
        for bad in ("/", "/etc", "/usr/local/x", "/home", "relative", "/data/a b", "/var"):
            with self.assertRaises(c.ValidationError, msg=bad):
                c.validate_mount_base(bad)

    def test_error_names_the_default_folder(self):
        with self.assertRaisesRegex(c.ValidationError, "^The default folder"):
            c.validate_mount_base("relative")

    def test_default_mount_dir_uses_the_base(self):
        self.assertEqual(c.default_mount_dir("nas", "/", None, "/data/backups"),
                         "/data/backups/nas")
        self.assertEqual(c.default_mount_dir("nas", "/srv/photos", None, "/data/backups/"),
                         "/data/backups/photos")

    def test_settings_round_trip(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "saddle-up", "settings.json")
            self.assertEqual(c.load_settings(path), {})
            c.save_settings({"mount_base": "/data/backups"}, path)
            self.assertEqual(c.load_settings(path), {"mount_base": "/data/backups"})
            with open(path, "w") as f:
                f.write("not json")
            self.assertEqual(c.load_settings(path), {})

    def test_mount_base_falls_back(self):
        self.assertEqual(c.mount_base({}), c.LOCAL_BASE)
        self.assertEqual(c.mount_base({"mount_base": "/data/backups"}), "/data/backups")
        self.assertEqual(c.mount_base({"mount_base": "/etc/evil"}), c.LOCAL_BASE)
        self.assertEqual(c.mount_base({"mount_base": 42}), c.LOCAL_BASE)

    def test_backend_saves_and_clears(self):
        from saddleup.gui.backend import Backend
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.dict(os.environ, {"XDG_CONFIG_HOME": tmp}):
            b = Backend(helper="/bin/false")
            self.assertEqual(b.mount_base(), c.LOCAL_BASE)
            b.set_mount_base("/data/backups/")
            self.assertEqual(b.mount_base(), "/data/backups")
            with open(os.path.join(tmp, "saddle-up", "settings.json")) as f:
                self.assertEqual(json.load(f), {"mount_base": "/data/backups"})
            b.set_mount_base(c.LOCAL_BASE)
            self.assertEqual(b.mount_base(), c.LOCAL_BASE)
            with open(os.path.join(tmp, "saddle-up", "settings.json")) as f:
                self.assertEqual(json.load(f), {})
            self.assertEqual(b.flatpak_dirs([]), [c.LOCAL_BASE])


class MakeDirTest(unittest.TestCase):
    def test_creates_nested_folder(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "data", "backups")
            self.assertEqual(helper.cmd_make_dir({"path": path}), {"path": path})
            self.assertTrue(os.path.isdir(path))
            helper.cmd_make_dir({"path": path})          # already there: fine

    def test_refuses_system_folders_and_files(self):
        with self.assertRaises(c.ValidationError):
            helper.cmd_make_dir({"path": "/etc/x"})
        with tempfile.NamedTemporaryFile() as f:
            with self.assertRaisesRegex(helper.HelperError, "isn't a folder"):
                helper.cmd_make_dir({"path": f.name})

    def test_read_only_root_explains_atomic(self):
        err = OSError(30, "Read-only file system")
        with mock.patch("os.makedirs", side_effect=err):
            with self.assertRaisesRegex(helper.HelperError, "/var/data/backups"):
                helper.cmd_make_dir({"path": "/data/backups"})


if __name__ == "__main__":
    unittest.main()
