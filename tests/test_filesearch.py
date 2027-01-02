"""KDE's file search: the choice per mount and connection, and Baloo's own settings file.

Run with: python3 -m unittest discover -s tests
"""

import os
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from test_cli import CLITestCase, read_text  # noqa: E402
from saddleup import common as c  # noqa: E402
from saddleup import filesearch as fs  # noqa: E402
from saddleup.common import Connection, Mount  # noqa: E402

RC = ("[Basic Settings]\nIndexing-Enabled=true\n\n[General]\ndbVersion=2\n"
      "exclude filters=*~,*.part\nexclude folders[$e]=$HOME/Downloads/,/odd\\\\,name/\n"
      "folders[$e]=$HOME/,/data/\n\n[Other]\nexclude folders=/not/this/\n")


class ConfigCase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="saddle-up-search-")
        self.addCleanup(tmp.cleanup)
        self.home = tmp.name
        env = mock.patch.dict(os.environ, HOME=self.home,
                              XDG_CONFIG_HOME=os.path.join(self.home, "cfg"),
                              XDG_CONFIG_DIRS=os.path.join(self.home, "xdg"))
        env.start()
        self.addCleanup(env.stop)
        reload_ = mock.patch.object(fs, "reload_indexer")
        self.reload = reload_.start()
        self.addCleanup(reload_.stop)

    def write(self, text):
        os.makedirs(os.path.dirname(fs.rc_path()), exist_ok=True)
        with open(fs.rc_path(), "w") as f:
            f.write(text)

    def rc(self):
        return read_text(fs.rc_path())


class BalooConfigTests(ConfigCase):
    def test_reads_lists(self):
        self.write(RC)
        conf = fs.BalooConfig()
        self.assertEqual(conf.excluded(), [self.home + "/Downloads", "/odd,name"])
        self.assertEqual(conf.included(), [self.home, "/data"])

    def test_change_touches_only_the_list(self):
        self.write(RC)
        os.chmod(fs.rc_path(), 0o640)
        self.assertTrue(fs.BalooConfig().change(["/var/mnt/a", "/var/mnt/b"], []))
        self.assertEqual(self.rc(), RC.replace("/odd\\\\,name/",
                                               "/odd\\\\,name/,/var/mnt/a/,/var/mnt/b/"))
        self.assertEqual(stat.S_IMODE(os.stat(fs.rc_path()).st_mode), 0o640)
        self.assertFalse(fs.BalooConfig().change(["/var/mnt/a"], ["/nowhere"]))
        self.assertTrue(fs.BalooConfig().change([], ["/var/mnt/a", "/var/mnt/b"]))
        self.assertEqual(self.rc(), RC)

    def test_no_file_yet_and_back_to_empty(self):
        conf = fs.BalooConfig()
        self.assertEqual((conf.excluded(), conf.included()), ([], [self.home]))
        conf.change(["/var/mnt/a"], [])
        self.assertEqual(self.rc(), "[General]\nexclude folders[$e]=/var/mnt/a/\n")
        fs.BalooConfig().change([], ["/var/mnt/a"])
        self.assertEqual(self.rc(), "[General]\n")

    def test_other_groups_kept_when_general_is_missing(self):
        self.write("[Basic Settings]\nIndexing-Enabled=true\n")
        fs.BalooConfig().change(["/var/mnt/a"], [])
        self.assertEqual(self.rc(), "[Basic Settings]\nIndexing-Enabled=true\n\n[General]\n"
                                    "exclude folders[$e]=/var/mnt/a/\n")

    def test_starts_from_the_distributions_list(self):
        os.makedirs(self.home + "/xdg")
        system = self.home + "/xdg/baloofilerc"
        with open(system, "w") as f:
            f.write("[General]\nexclude folders[$e]=/srv/big/\nfolders[$e]=/srv/\n")
        fs.BalooConfig().change(["/var/mnt/a"], [])
        self.assertEqual(self.rc(), "[General]\nexclude folders[$e]=/srv/big/,/var/mnt/a/\n")
        self.assertEqual(fs.BalooConfig().included(), ["/srv"])
        fs.BalooConfig().change([], ["/var/mnt/a"])
        self.assertEqual(fs.BalooConfig().excluded(), ["/srv/big"])
        with open(system, "w") as f:
            f.write("[General]\nexclude folders[$i]=/srv/big/\n")
        with self.assertRaises(fs.SearchError):
            fs.BalooConfig().change(["/var/mnt/a"], [])

    def test_locked_setting_is_refused(self):
        text = "[General]\nexclude folders[$i]=/x/\n"
        self.write(text)
        with self.assertRaises(fs.SearchError):
            fs.BalooConfig().change(["/var/mnt/a"], [])
        self.assertEqual(self.rc(), text)

    @unittest.skipUnless(shutil.which("balooctl6") and shutil.which("dbus-run-session"),
                         "needs balooctl6")
    def test_kde_reads_it_back(self):
        inside = self.home + "/mnt/a"
        self.write(RC)
        fs.BalooConfig().change([inside], [])
        out = subprocess.run(["dbus-run-session", "--", "balooctl6", "config", "list",
                              "excludeFolders"], capture_output=True, text=True, timeout=30,
                             env={**os.environ, "QT_QPA_PLATFORM": "offscreen"}).stdout
        self.assertIn(inside + "/", out)
        self.assertIn(self.home + "/Downloads/", out)


class ChoiceTests(ConfigCase):
    def setUp(self):
        super().setUp()
        self.nas = Connection("nas", "h", 22, "u", [Mount("/var/mnt/a", "/a"),
                                                    Mount("/var/mnt/b", "/b")])
        self.pc = Connection("pc", "h", 22, "u", [Mount("/var/mnt/c", "/c")])
        self.conns = [self.nas, self.pc]

    def choose(self, conn, mount_dir, out):
        fs.sync(self.conns, fs.choose(fs.load_state(), conn, mount_dir, out))

    def excluded(self):
        return fs.BalooConfig().excluded()

    def test_connection_covers_later_mounts(self):
        self.choose(self.nas, None, True)
        self.assertEqual(self.excluded(), ["/var/mnt/a", "/var/mnt/b"])
        self.nas.mounts.append(Mount("/var/mnt/d", "/d"))
        self.assertTrue(fs.sync(self.conns))
        self.assertIn("/var/mnt/d", self.excluded())
        self.assertFalse(fs.sync(self.conns))
        self.assertEqual(self.reload.call_count, 2)     # only when the list changed

    def test_one_mount_let_back_in(self):
        self.choose(self.nas, None, True)
        self.choose(self.nas, "/var/mnt/a", False)
        self.assertEqual(self.excluded(), ["/var/mnt/b"])
        self.assertEqual(fs.load_state()["connections"], [])

    def test_removed_mounts_leave_the_list(self):
        self.choose(self.nas, None, True)
        self.choose(self.pc, "/var/mnt/c", True)
        del self.nas.mounts[0]
        fs.sync(self.conns)
        self.assertEqual(self.excluded(), ["/var/mnt/b", "/var/mnt/c"])
        fs.forget("nas")
        fs.sync([self.pc])
        self.assertEqual(self.excluded(), ["/var/mnt/c"])

    def test_the_users_own_entries_stay(self):
        self.write("[General]\nexclude folders[$e]=/var/mnt/a/\n")
        self.choose(self.nas, None, True)
        self.assertEqual(fs.load_state()["added"], ["/var/mnt/b"])
        self.choose(self.nas, None, False)
        self.assertEqual(self.excluded(), ["/var/mnt/a"])
        self.assertIn("/var/mnt/a", fs.note(["/var/mnt/a", "/var/mnt/b"], False))
        self.assertEqual(c.load_settings(), {})

    def test_dropped_by_kde_is_put_back(self):
        self.choose(self.nas, None, True)
        self.write("[General]\n")
        fs.sync(self.conns)
        self.assertEqual(self.excluded(), ["/var/mnt/a", "/var/mnt/b"])
        self.choose(self.nas, None, False)
        self.assertEqual(self.excluded(), [])

    def test_nothing_chosen_writes_nothing(self):
        self.assertFalse(fs.sync(self.conns))
        self.assertFalse(os.path.exists(fs.rc_path()))
        self.assertFalse(os.path.exists(c.settings_path()))

    def test_rename_and_copy(self):
        self.choose(self.nas, None, True)
        self.choose(self.pc, "/var/mnt/c", True)
        fs.rename("nas", "vault")
        fs.copy("/var/mnt/c", "/var/mnt/e")
        fs.copy("/var/mnt/x", "/var/mnt/y")
        state = fs.load_state()
        self.assertEqual((state["connections"], state["mounts"]),
                         (["vault"], ["/var/mnt/c", "/var/mnt/e"]))

    def test_note_says_when_it_was_not_indexed(self):
        self.assertIn("only searches " + self.home, fs.note(["/var/mnt/a"], True))
        self.assertEqual(fs.note([self.home + "/net/a"], True), "")


class CommandTests(CLITestCase):
    def setUp(self):
        super().setUp()
        for p in (mock.patch.object(fs, "reload_indexer"),
                  mock.patch.object(fs, "available", lambda: True)):
            p.start()
            self.addCleanup(p.stop)

    def test_command(self):
        self.prepare()
        first, second = (os.path.join(self.mnt, x) for x in ("laptop", "notes"))
        self.assertEqual(self.run_cli("add-mount", "laptop", "/home/alex", first)[0], 0)
        before = self.calls()
        code, out = self.run_cli("file-search", "laptop", "off")
        self.assertEqual(code, 0, out)
        self.assertEqual(self.calls(), before)          # nothing touched on the system
        self.assertEqual(fs.BalooConfig().excluded(), [first])
        self.assertIn("not in file search", self.run_cli("list")[1])
        self.assertEqual(self.run_cli("add-mount", "laptop", "/home/alex/notes", second)[0], 0)
        self.assertEqual(fs.BalooConfig().excluded(), [first, second])
        self.assertEqual(self.run_cli("remove-mount", first)[0], 0)
        self.assertEqual(fs.BalooConfig().excluded(), [second])
        self.assertEqual(self.run_cli("file-search", second, "on")[0], 0)
        self.assertEqual(fs.BalooConfig().excluded(), [])
        self.assertEqual(self.run_cli("file-search", "all", "off")[0], 0)
        self.assertEqual(fs.BalooConfig().excluded(), [second])

    def test_without_baloo(self):
        with mock.patch.object(fs, "available", lambda: False):
            code, out = self.run_cli("file-search", "all", "off")
        self.assertEqual(code, 1)
        self.assertIn("isn't installed", out)


if __name__ == "__main__":
    unittest.main()
