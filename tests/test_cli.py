"""saddle-up-cli, driving the real helper (no sudo: SADDLEUP_NO_PKEXEC) in the test root.

Run with: python3 -m unittest discover -s tests
"""

import contextlib
import io
import json
import os
import shutil
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import test_helper as th  # noqa: E402
from saddleup import cli  # noqa: E402
from saddleup import common as c  # noqa: E402
from saddleup.gui.backend import Backend  # noqa: E402


def read_text(path):
    with open(path) as f:
        return f.read()


class CLITestCase(th.HelperTestCase):
    def setUp(self):
        super().setUp()
        self._old_env = dict(os.environ)
        os.environ.update(SADDLEUP_ROOT=self.root, SADDLEUP_NO_PKEXEC="1",
                          PATH=self.env["PATH"], XDG_CONFIG_HOME=os.path.join(self.root, "cfg"))
        self.backend = Backend(helper=th.HELPER, paths=self.paths)

    def tearDown(self):
        os.environ.clear()
        os.environ.update(self._old_env)
        super().tearDown()

    def run_cli(self, *argv, answers=(), secrets=()):
        """Run a command; answers feed input(), secrets feed getpass(). Returns
        (exit code, output)."""
        answers, secrets = list(answers), list(secrets)
        out = io.StringIO()
        with mock.patch("builtins.input", lambda _p="": answers.pop(0)), \
                mock.patch("getpass.getpass", lambda _p="": secrets.pop(0)), \
                contextlib.redirect_stdout(out):
            code = cli.main(list(argv), backend=self.backend)
        self.assertEqual(answers, [], "not every answer was used")
        return code, out.getvalue()


class CLITests(CLITestCase):
    def test_more_menu_flatpak_only_when_installed(self):
        for installed in (True, False):
            with mock.patch.object(self.backend, "flatpak_installed", lambda: installed), \
                    mock.patch.object(cli, "choose", return_value="back") as choose:
                cli.CLI(self.backend).more_menu()
            keys = [k for k, _ in choose.call_args.args[1]]
            self.assertEqual("flatpak" in keys, installed)
            self.assertEqual("noflatpak" in keys, installed)

    def test_restore_locked_backup(self):
        """A restore asks for the passcode, again after a wrong one."""
        from test_backup import PASSCODE, test_key
        from saddleup import backup as bk
        self.backend.prepare("laptop", "192.168.1.20", 22, "alex", [th.HOST_KEY])
        home = os.path.join(self.mnt, "laptop")
        self.assertEqual(self.run_cli("add-mount", "laptop", "/home/alex", home)[0], 0)
        key = read_text(self.paths.key("laptop"))
        path = os.path.join(self.root, "backup.json")
        with open(path, "w") as f:
            json.dump(bk.build(self.paths, True, test_key()), f)
        self.assertEqual(self.run_cli("remove", "laptop")[0], 0)
        code, out = self.run_cli("restore", path, answers=["y"],
                                 secrets=["wrong passcode", PASSCODE])
        self.assertEqual(code, 0, out)
        self.assertIn("doesn't unlock", out)
        self.assertIn("Restored: laptop", out)
        self.assertEqual(read_text(self.paths.key("laptop")), key)

    def test_list_empty(self):
        code, out = self.run_cli("list")
        self.assertEqual(code, 0)
        self.assertIn("No connections yet", out)

    def test_mount_commands(self):
        self.backend.prepare("laptop", "192.168.1.20", 22, "alex", [th.HOST_KEY])
        home = os.path.join(self.mnt, "laptop")
        code, out = self.run_cli("add-mount", "laptop", "/home/alex", home, "--refresh", "10s")
        self.assertEqual(code, 0, out)
        conn = c.read_connection(self.paths, "laptop")
        self.assertEqual([(m.dir, m.remote, m.refresh, m.cache) for m in conn.mounts],
                         [(home, "/home/alex", "10s", "2G")])
        code, out = self.run_cli("list")
        self.assertIn(home, out)
        self.assertIn("cache 2G", out)

        code, out = self.run_cli("edit-mount", home, "--cache", "5g", "--read-only")
        self.assertEqual(code, 0, out)
        m = c.read_connection(self.paths, "laptop").mounts[0]
        self.assertEqual((m.cache, m.read_only, m.refresh), ("5G", True, "10s"))

        # A folder used by another connection is refused
        self.backend.prepare("other", "192.168.1.20", 22, "alex", [th.HOST_KEY])
        code, out = self.run_cli("add-mount", "other", "/srv", home)
        self.assertEqual(code, 1)
        self.assertIn("used by 'laptop'", out)

        code, out = self.run_cli("remove-mount", home)
        self.assertEqual(code, 0, out)
        self.assertEqual(c.read_connection(self.paths, "laptop").mounts, [])
        code, out = self.run_cli("remove-mount", home)
        self.assertEqual(code, 1)

    def test_disable_and_enable(self):
        self.backend.prepare("laptop", "192.168.1.20", 22, "alex", [th.HOST_KEY])
        a, b = os.path.join(self.mnt, "a"), os.path.join(self.mnt, "b")
        self.run_cli("add-mount", "laptop", "/a", a)
        self.run_cli("add-mount", "laptop", "/b", b)
        flags = lambda: [(m.disabled, m.server_disabled) for m in
                         c.read_connection(self.paths, "laptop").mounts]
        code, out = self.run_cli("disable", a)
        self.assertEqual(code, 0, out)
        self.assertIn("1 mount(s) set up for 'laptop', 1 disabled", out)
        self.assertIn("already disabled", self.run_cli("disable", a)[1])
        self.assertIn("[Disabled;", self.run_cli("list")[1])
        code, out = self.run_cli("mount", a)
        self.assertEqual(code, 1)
        self.assertIn(f"enable {a}", out)
        # Changing a disabled mount leaves it disabled
        self.assertEqual(self.run_cli("edit-mount", a, "--cache", "5G")[0], 0)
        self.assertEqual(flags(), [(True, False), (False, False)])

        self.assertEqual(self.run_cli("disable", "laptop")[0], 0)
        self.assertIn("DISABLED", self.run_cli("list")[1])
        self.assertIn("enable laptop", self.run_cli("enable", a)[1])
        # A mount added meanwhile is off with the connection
        self.run_cli("add-mount", "laptop", "/c", os.path.join(self.mnt, "c"))
        self.assertEqual(flags(), [(True, True), (False, True), (False, True)])

        # Files saved in the folder meanwhile would be hidden
        with open(os.path.join(b, "x"), "w") as f:
            f.write("x")
        code, out = self.run_cli("enable", "laptop")
        self.assertEqual(code, 1)
        self.assertIn(b, out)
        os.remove(os.path.join(b, "x"))
        self.assertEqual(self.run_cli("enable", "laptop")[0], 0)
        self.assertEqual(flags(), [(True, False), (False, False), (False, False)])
        # By the menu: connection, a, b, c
        code, out = self.run_cli(answers=["s", "2", "q"])
        self.assertIn(f"Enable {a}", out)
        self.assertEqual(flags(), [(False, False)] * 3)

    def test_add_smb_by_answering(self):
        # host, port (default), user, domain (default); the password through getpass
        code, out = self.run_cli("add", "smb", answers=["office-pc", "192.168.1.50", "",
                                                        "alex", ""],
                                 secrets=["hunter2"])
        self.assertEqual(code, 0, out)
        self.assertIn("'office-pc' is ready", out)
        conn = c.read_connection(self.paths, "office-pc")
        self.assertEqual((conn.kind, conn.host, conn.port), ("smb", "192.168.1.50", 445))
        # The app's browse copy was saved from the helper's answer
        self.assertIn("pass = obscured-hunter2",
                      self.backend.read_user_conf("office-pc") and
                      open(self.backend.user_drive_conf("office-pc")).read())
        code, out = self.run_cli("test", "office-pc")
        self.assertEqual(code, 0, out)
        self.assertIn("connects", out)

    def test_add_with_bad_answers_asks_again(self):
        code, out = self.run_cli("add", "smb", answers=["Bad Name", "office-pc", "no such host!",
                                                        "192.168.1.50", "", "alex", ""],
                                 secrets=["x"])
        self.assertEqual(code, 0, out)
        self.assertIn("Connection names use", out)
        self.assertIn("doesn't look right", out)

    def test_export_has_no_secrets(self):
        self.run_cli("add", "smb", answers=["office-pc", "192.168.1.50", "", "alex", ""],
                     secrets=["hunter2"])
        path = os.path.join(self.root, "export.json")
        code, out = self.run_cli("export", path)
        self.assertEqual(code, 0, out)
        text = open(path).read()
        self.assertNotIn("hunter2", text)
        self.assertNotIn("obscured", text)
        back = self.backend.import_data(json.loads(text))
        self.assertEqual([(x.name, x.kind, x.details["host"]) for x in back],
                         [("office-pc", "smb", "192.168.1.50")])
        with self.assertRaises(Exception):
            self.backend.import_data({"format": "something-else"})

    def test_browse_and_add_interactively(self):
        self.backend.prepare("laptop", "192.168.1.20", 22, "alex", [th.HOST_KEY])
        tree = {"/home/alex": ["projects", ".cache"], "/home/alex/projects": ["notes"],
                "/home/alex/projects/notes": []}
        self.backend.remote_home = lambda conn: "/home/alex"
        self.backend.list_dirs = lambda conn, path: tree.get(path, [])
        notes = os.path.join(self.mnt, "notes")
        # open 1 (projects), open 1 (notes), Enter = mount it; then local, ro, refresh, cache
        code, out = self.run_cli("add-mount", "laptop",
                                 answers=["1", "1", "", notes, "y", "", "1g", "45", "20",
                                          "?", "maybe", "y"])
        self.assertEqual(code, 0, out)
        self.assertNotIn(".cache", out)
        m = c.read_connection(self.paths, "laptop").mounts[0]
        self.assertEqual((m.dir, m.remote, m.read_only, m.cache, m.idle),
                         (notes, "/home/alex/projects/notes", True, "1G", 20))
        self.assertIn("one of 10, 20, 30, 60, 90 (minutes) or never", out)   # 45 was refused
        self.assertTrue(m.startup)
        self.assertIn("before anything opens it", out)                      # ? explained
        self.assertIn("Answer y or n.", out)

    def test_startup_command(self):
        self.backend.prepare("laptop", "192.168.1.20", 22, "alex", [th.HOST_KEY])
        dirs = [os.path.join(self.mnt, d) for d in ("one", "two")]
        for d in dirs:
            self.assertEqual(self.run_cli("add-mount", "laptop", "/srv/x", d,
                                          "--idle", "30")[0], 0)
        startups = lambda: [m.startup for m in c.read_connection(self.paths, "laptop").mounts]
        self.assertEqual(startups(), [False, False])
        self.assertEqual(self.run_cli("startup", "laptop", "on")[0], 0)
        self.assertEqual(startups(), [True, True])
        code, out = self.run_cli("startup", "laptop", "on")
        self.assertIn("already", out)
        self.assertEqual(self.run_cli("startup", "laptop", "off")[0], 0)
        self.assertEqual(startups(), [False, False])

    def test_startup_option(self):
        self.backend.prepare("laptop", "192.168.1.20", 22, "alex", [th.HOST_KEY])
        first, second = (os.path.join(self.mnt, d) for d in ("one", "two"))
        startups = lambda: [m.startup for m in c.read_connection(self.paths, "laptop").mounts]
        self.assertEqual(self.run_cli("add-mount", "laptop", "/srv/one", first)[0], 0)
        self.assertEqual(startups(), [True])                 # new mounts: never idle, at startup
        self.assertEqual(self.run_cli("edit-mount", first, "--no-startup")[0], 0)
        self.assertEqual(startups(), [False])
        self.assertEqual(self.run_cli("edit-mount", first, "--idle", "30")[0], 0)
        self.assertEqual(self.run_cli("clone-mount", first, "/srv/two", second)[0], 0)
        self.assertEqual(startups(), [False, False])         # kept by other edits and clones
        self.assertEqual(self.run_cli("edit-mount", second, "--startup")[0], 0)
        self.assertEqual(startups(), [False, True])
        code, out = self.run_cli("list")
        self.assertIn("at startup, idle 30m", out)

    def test_idle_option(self):
        self.backend.prepare("laptop", "192.168.1.20", 22, "alex", [th.HOST_KEY])
        first, second = (os.path.join(self.mnt, d) for d in ("one", "two"))
        idles = lambda: [m.idle for m in c.read_connection(self.paths, "laptop").mounts]
        self.assertEqual(self.run_cli("add-mount", "laptop", "/srv/one", first)[0], 0)
        self.assertEqual(idles(), [0])                       # new mounts: never
        self.assertEqual(self.run_cli("edit-mount", first, "--idle", "90")[0], 0)
        self.assertEqual(self.run_cli("edit-mount", first, "--cache", "5G")[0], 0)
        self.assertEqual(self.run_cli("clone-mount", first, "/srv/two", second)[0], 0)
        self.assertEqual(idles(), [90, 90])                  # kept by other edits and clones
        self.assertIn("idle 90m", self.run_cli("list")[1])
        self.assertEqual(self.run_cli("edit-mount", second, "--idle", "never")[0], 0)
        self.assertEqual(idles(), [90, 0])
        self.assertIn("stays mounted", self.run_cli("list")[1])
        self.assertNotEqual(self.run_cli("edit-mount", first, "--idle", "45")[0], 0)
        self.assertEqual(idles(), [90, 0])

    def test_clone_mount(self):
        self.backend.prepare("laptop", "192.168.1.20", 22, "alex", [th.HOST_KEY])
        first = os.path.join(self.mnt, "movies1")
        code, out = self.run_cli("add-mount", "laptop", "/srv/movies1", first, "--read-only",
                                 "--refresh", "5m", "--cache", "5G")
        self.assertEqual(code, 0, out)
        code, out = self.run_cli("clone-mount", first, "/srv/movies2",
                                 os.path.join(self.mnt, "movies2"))
        self.assertEqual(code, 0, out)
        mounts = c.read_connection(self.paths, "laptop").mounts
        self.assertEqual([(m.dir, m.remote, m.read_only, m.refresh, m.cache) for m in mounts],
                         [(first, "/srv/movies1", True, "5m", "5G"),
                          (os.path.join(self.mnt, "movies2"), "/srv/movies2", True, "5m", "5G")])
        # The same local folder again is refused
        code, out = self.run_cli("clone-mount", first, "/srv/movies3", first)
        self.assertNotEqual(code, 0)

    def test_unknown_connection(self):
        code, out = self.run_cli("test", "nope")
        self.assertEqual(code, 1)
        self.assertIn("no connection named 'nope'", out)


class CLIAdoptTests(CLITestCase, th.AdoptLegacyTests):
    def test_adopt(self):            # replaces AdoptLegacyTests.test_adopt
        code, out = self.run_cli("list")
        self.assertIn("aren't in Saddle Up yet", out)
        code, out = self.run_cli("adopt")
        self.assertEqual(code, 0, out)
        self.assertIn("Moved in: fileserver (2 mounts)", out)
        code, out = self.run_cli("list")
        self.assertIn("fileserver  (alex@192.168.1.10)", out)

    def test_detects_from_units(self):
        pass


if __name__ == "__main__":
    unittest.main()


class ClipboardTests(unittest.TestCase):
    """copy_to_clipboard and offer_copy, with stand-in clipboard tools on PATH."""

    def setUp(self):
        import tempfile
        self.tmp = tempfile.TemporaryDirectory()
        self.bin = os.path.join(self.tmp.name, "bin")
        os.makedirs(self.bin)
        self.got = os.path.join(self.tmp.name, "clipboard")
        self.cat = shutil.which("cat")       # before PATH is only the stand-ins
        env = {"PATH": self.bin, "WAYLAND_DISPLAY": "", "DISPLAY": ""}
        self.env = mock.patch.dict(os.environ, env)
        self.env.start()

    def tearDown(self):
        self.env.stop()
        self.tmp.cleanup()

    def tool(self, name, code=0):
        path = os.path.join(self.bin, name)
        with open(path, "w") as f:
            f.write(f"#!/bin/sh\necho \"$0 $*\" > {self.got}.args\n{self.cat} > {self.got}\n"
                    f"exit {code}\n")
        os.chmod(path, 0o755)

    def clipboard(self):
        with open(self.got) as f:
            return f.read()

    def test_wayland(self):
        self.tool("wl-copy")
        self.tool("xclip")
        os.environ.update(WAYLAND_DISPLAY="wayland-0", DISPLAY=":0")
        self.assertEqual(cli.copy_to_clipboard("restrict ssh-ed25519 AAAA k"), "wl-copy")
        self.assertEqual(self.clipboard(), "restrict ssh-ed25519 AAAA k")

    def test_x11_falls_back_to_xsel(self):
        self.tool("xclip", code=1)
        self.tool("xsel")
        os.environ["DISPLAY"] = ":0"
        self.assertEqual(cli.copy_to_clipboard("key"), "xsel")
        with open(self.got + ".args") as f:
            self.assertIn("--clipboard --input", f.read())

    def test_terminal_osc52(self):
        out = io.StringIO()
        out.isatty = lambda: True
        with mock.patch("sys.stdout", out):
            self.assertEqual(cli.copy_to_clipboard("key"), "terminal")
        self.assertEqual(out.getvalue(), "\033]52;c;a2V5\a")

    def test_nothing(self):
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertIsNone(cli.copy_to_clipboard("key"))

    def test_offer_copy(self):
        self.tool("wl-copy")
        os.environ["WAYLAND_DISPLAY"] = "wayland-0"
        out = io.StringIO()
        with mock.patch("sys.stdin.isatty", lambda: True), \
                mock.patch("builtins.input", lambda _p="": ""), \
                contextlib.redirect_stdout(out):
            cli.offer_copy("the line")
        self.assertEqual(self.clipboard(), "the line")
        self.assertIn("Copied the key", out.getvalue())

    def test_offer_copy_declined_or_not_a_terminal(self):
        self.tool("wl-copy")
        os.environ["WAYLAND_DISPLAY"] = "wayland-0"
        with mock.patch("sys.stdin.isatty", lambda: True), \
                mock.patch("builtins.input", lambda _p="": "n"):
            cli.offer_copy("the line")
        with mock.patch("sys.stdin.isatty", lambda: False):
            cli.offer_copy("the line")
        self.assertFalse(os.path.exists(self.got))
