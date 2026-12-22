"""Folder cleanup after removing mounts: which empty folders go, which are kept, and
that a busy or non-empty mount folder is retried or reported instead of failing silently."""

import errno
import os
import sys
import tempfile
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(HERE))

from saddleup import common as c  # noqa: E402
from saddleup import systemd_mounts  # noqa: E402
from test_helper import HelperTestCase  # noqa: E402


class PlanTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.t = self._tmp.name                      # inside /tmp, which is protected

    def tearDown(self):
        self._tmp.cleanup()

    def mk(self, *parts):
        path = os.path.join(self.t, *parts)
        os.makedirs(path, exist_ok=True)
        return path

    def test_walks_up_while_empty(self):
        leaf = self.mk("data", "backups", "nas")
        removable, kept = c.cleanup_plan([leaf], {})
        self.assertEqual(removable, [os.path.join(self.t, "data", "backups"),
                                     os.path.join(self.t, "data"), self.t])
        self.assertEqual(kept, [])

    def test_stops_at_a_folder_with_anything_else(self):
        leaf = self.mk("data", "backups", "nas")
        self.mk("data", "other")
        removable, _ = c.cleanup_plan([leaf], {})
        self.assertEqual(removable, [os.path.join(self.t, "data", "backups")])

    def test_several_mounts_in_one_folder(self):
        a, b = self.mk("data", "a"), self.mk("data", "b")
        self.assertEqual(c.cleanup_plan([a], {})[0], [])           # b is still there
        self.assertIn(os.path.join(self.t, "data"), c.cleanup_plan([a, b], {})[0])

    def test_kept_folder_and_why(self):
        leaf = self.mk("data", "nas")
        data = os.path.join(self.t, "data")
        removable, kept = c.cleanup_plan([leaf], {data: "it's your default folder"})
        self.assertEqual(removable, [])
        self.assertEqual(kept, [(data, "it's your default folder")])

    def test_protected(self):
        for d in ("/", "/var/mnt", "/mnt", "/media", "/srv", "/home", "/etc/x", "/usr/lib",
                  "/tmp", "/var"):
            self.assertTrue(c.is_protected_dir(d), d)
        self.assertTrue(c.is_protected_dir(os.path.expanduser("~")))
        self.assertFalse(c.is_protected_dir("/data"))
        self.assertFalse(c.is_protected_dir("/var/mnt/x"))


class MountFolderTest(unittest.TestCase):
    def test_busy_folder_is_retried(self):
        calls = []

        def rmdir(path):
            calls.append(path)
            if len(calls) < 3:
                raise OSError(errno.EBUSY, "Device or resource busy")

        with mock.patch("os.rmdir", rmdir), \
                mock.patch.object(systemd_mounts, "is_mounted", lambda p: False):
            self.assertEqual(systemd_mounts.remove_mount_folder("/x", wait=0), "")
        self.assertEqual(len(calls), 3)

    def test_still_busy_and_not_empty_are_reported(self):
        busy = OSError(errno.EBUSY, "busy")
        with mock.patch("os.rmdir", side_effect=busy), \
                mock.patch.object(systemd_mounts, "is_mounted", lambda p: False):
            self.assertEqual(systemd_mounts.remove_mount_folder("/x", tries=2, wait=0),
                             "it's still in use")
        with tempfile.TemporaryDirectory() as t:
            open(os.path.join(t, "f"), "w").close()
            self.assertEqual(systemd_mounts.remove_mount_folder(t), "it isn't empty")
        self.assertEqual(systemd_mounts.remove_mount_folder("/nonexistent/x"), "")


class HelperCleanupTest(HelperTestCase):
    def setUp(self):
        super().setUp()
        self.prepare()
        self.data = os.path.join(self.mnt, "data")
        self.leaf = os.path.join(self.data, "backups", "laptop")

    def test_remove_connection_cleans_parents_up_to_kept(self):
        self.assertTrue(self.apply([{"dir": self.leaf, "remote": "/home/alex"}])["ok"])
        res = self.helper("remove-connection", "laptop", data={
            "clean_parents": True, "keep": {self.mnt: "it's your default folder"}})
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["removed_dirs"], [os.path.join(self.data, "backups"), self.data])
        self.assertTrue(os.path.isdir(self.mnt))
        self.assertNotIn("left_dirs", res)

    def test_without_asking_only_the_mount_folder_goes(self):
        self.apply([{"dir": self.leaf, "remote": "/home/alex"}])
        res = self.helper("remove-connection", "laptop")
        self.assertFalse(os.path.exists(self.leaf))
        self.assertTrue(os.path.isdir(os.path.join(self.data, "backups")))
        self.assertNotIn("removed_dirs", res)

    def test_remove_mount_through_apply(self):
        other = os.path.join(self.mnt, "notes")
        self.apply([{"dir": self.leaf, "remote": "/home/alex"},
                    {"dir": other, "remote": "/home/alex/notes"}])
        res = self.helper("apply", data={
            "name": "laptop", "mounts": [{"dir": other, "remote": "/home/alex/notes"}],
            "clean_parents": [self.leaf], "keep": {self.mnt: "default"}})
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["removed_dirs"], [os.path.join(self.data, "backups"), self.data])
        self.assertTrue(os.path.isdir(other))

    def test_non_empty_mount_folder_is_reported(self):
        self.apply([{"dir": self.leaf, "remote": "/home/alex"}])
        open(os.path.join(self.leaf, "left-behind"), "w").close()
        res = self.helper("remove-connection", "laptop", data={"clean_parents": True})
        self.assertEqual(res["left_dirs"], [{"dir": self.leaf, "why": "it isn't empty"}])
        self.assertTrue(os.path.isdir(self.leaf))
        self.assertEqual(res["removed_dirs"], [])


if __name__ == "__main__":
    unittest.main()
