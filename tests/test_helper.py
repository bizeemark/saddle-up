"""Tests for the root helper and the shared state code.

They run unprivileged: SADDLEUP_ROOT moves every system path into a temp folder, and stub
systemctl / findmnt / ssh / rclone scripts on PATH stand in for the real tools.
ssh-keygen and systemd-escape are the real ones.

    python3 -m unittest discover -s tests -v
"""

import hashlib
import json
import os
import shlex
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import time
import unittest
import unittest.mock

HERE = os.path.dirname(os.path.abspath(__file__))
PROJECT = os.path.dirname(HERE)
HELPER = os.path.join(PROJECT, "bin", "saddle-up-helper")
sys.path.insert(0, PROJECT)

from saddleup import common as c  # noqa: E402
from saddleup import helper as h  # noqa: E402

def read(path):
    with open(path) as f:
        return f.read()


HOST_KEY = ("192.168.1.20 ssh-ed25519 "
            "AAAAC3NzaC1lZDI1NTE5AAAAIOMqqnkVzrm0SdG6UOoqKLsabgH5C9okWi0dh2l9GKJl")

STUBS = {
    "systemctl": '#!/bin/bash\necho "systemctl $*" >> "$SADDLEUP_ROOT/calls.log"\n',
    # Reports a folder as mounted only when it's in $SADDLEUP_MOUNTED (one per line)
    "findmnt": ('#!/bin/bash\nfor last; do :; done\n'
                'if [ -n "$SADDLEUP_MOUNTED" ] && grep -qxF -- "$last" <<< "$SADDLEUP_MOUNTED"; '
                'then echo "$last rclone"; exit 0; fi\nexit 1\n'),
    "ssh": '#!/bin/bash\necho "ssh $*" >> "$SADDLEUP_ROOT/calls.log"\nexit "${SADDLEUP_SSH_EXIT:-0}"\n',
    "rclone": ('#!/bin/bash\necho "rclone $*" >> "$SADDLEUP_ROOT/calls.log"\n'
               'if [ "$1" = obscure ]; then read -r p; echo "obscured-$p"; fi\n'
               'exit "${SADDLEUP_RCLONE_EXIT:-0}"\n'),
    "umount": "#!/bin/bash\nexit 0\n",
    "journalctl": '#!/bin/bash\necho "log for $*"\n',
}


class HelperTestCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="saddle-up-test-")
        self.root = self._tmp.name
        self.stubs = os.path.join(self.root, "stubs")
        os.makedirs(self.stubs)
        for name, text in STUBS.items():
            path = os.path.join(self.stubs, name)
            with open(path, "w") as f:
                f.write(text)
            os.chmod(path, 0o755)
        for d in ("etc/systemd/system", "etc/NetworkManager/dispatcher.d", "usr/sbin",
                  "run", "var/cache", "mnt"):
            os.makedirs(os.path.join(self.root, d))
        self.env = dict(os.environ, SADDLEUP_ROOT=self.root,
                        PATH=self.stubs + os.pathsep + os.environ["PATH"])
        self.paths = c.Paths(root=self.root)
        self.mnt = os.path.join(self.root, "mnt")

    def tearDown(self):
        self._tmp.cleanup()

    # -- helpers
    def helper(self, *args, data=None, env=None):
        out = subprocess.run([sys.executable, "-I", HELPER, *args],
                             input=json.dumps(data) if data is not None else "",
                             capture_output=True, text=True, env=env or self.env, timeout=60)
        try:
            return json.loads(out.stdout)
        except json.JSONDecodeError:
            self.fail(f"helper printed no JSON: {out.stdout!r} {out.stderr!r}")

    def prepare(self, name="laptop"):
        res = self.helper("prepare-connection", data={
            "name": name, "host": "192.168.1.20", "port": 22, "user": "alex",
            "host_keys": [HOST_KEY]})
        self.assertTrue(res["ok"], res)
        return res

    def apply(self, mounts, name="laptop", env=None):
        return self.helper("apply", data={"name": name, "mounts": mounts}, env=env)

    def calls(self):
        path = os.path.join(self.root, "calls.log")
        return read(path) if os.path.exists(path) else ""

    def unit_path(self, unit):
        return os.path.join(self.paths.systemd_dir, unit)


class PrepareTests(HelperTestCase):
    def test_writes_connection_files(self):
        res = self.prepare()
        self.assertTrue(res["pubkey"].startswith("restrict ssh-ed25519 "))
        self.assertEqual(res["mode"], "automount")
        conf = c.read_conf(self.paths.conf("laptop"))
        self.assertEqual(conf["host"], "192.168.1.20")
        self.assertEqual(conf["user"], "alex")
        self.assertEqual(conf["key_file"], self.paths.key("laptop"))
        self.assertEqual(stat.S_IMODE(os.stat(self.paths.key("laptop")).st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(os.stat(self.paths.conf("laptop")).st_mode), 0o644)
        self.assertEqual(stat.S_IMODE(os.stat(self.paths.rclone_dir).st_mode), 0o755)
        with open(self.paths.known_hosts("laptop")) as f:
            self.assertEqual(f.read().strip(), HOST_KEY)

    def test_keeps_existing_key(self):
        first = self.prepare()["pubkey"]
        self.assertEqual(self.prepare()["pubkey"], first)

    def test_rejects_host_key_for_other_host(self):
        res = self.helper("prepare-connection", data={
            "name": "laptop", "host": "192.168.1.10", "user": "alex", "host_keys": [HOST_KEY]})
        self.assertFalse(res["ok"])
        self.assertIn("not 192.168.1.10", res["error"])

    def test_rejects_bad_input(self):
        for bad in ({"name": "Bad Name"}, {"host": "-oProxyCommand=x"}, {"user": "a b"},
                    {"port": 70000}, {"host_keys": ["192.168.1.20 ssh-ed25519 not*base64"]}):
            data = {"name": "laptop", "host": "192.168.1.20", "user": "alex",
                    "host_keys": [HOST_KEY], **bad}
            res = self.helper("prepare-connection", data=data)
            self.assertFalse(res["ok"], bad)

    def test_nonstandard_port_hostspec(self):
        res = self.helper("prepare-connection", data={
            "name": "nas", "host": "192.168.1.10", "port": 2222, "user": "alex",
            "host_keys": ["[192.168.1.10]:2222 " + HOST_KEY.split(" ", 1)[1]]})
        self.assertTrue(res["ok"], res)


class ApplyAutomountTests(HelperTestCase):
    def setUp(self):
        super().setUp()
        self.prepare()
        self.home = os.path.join(self.mnt, "laptop")
        self.notes = os.path.join(self.mnt, "notes")

    def test_replace_remote_at_same_folder(self):
        self.assertTrue(self.apply([{"dir": self.home, "remote": "/home/alex"}])["ok"])
        res = self.apply([{"dir": self.home, "remote": "/home"}])
        self.assertTrue(res["ok"], res)
        self.assertIn("What=laptop:/home\n", read(self.unit_path(c.mount_unit(self.home))))
        self.assertEqual(read(self.paths.mounts_file("laptop")), f"{self.home}\t/home\tno\t30s\t2G\n")
        mu, au = c.mount_unit(self.home), c.automount_unit(self.home)
        calls = self.calls().split("systemctl daemon-reload")[-2]
        self.assertIn(f"systemctl stop {mu}", calls)
        self.assertIn(f"systemctl restart {au}", calls)

    def test_two_mounts(self):
        res = self.apply([
            {"dir": self.home, "remote": "/home/alex", "refresh": "10s"},
            {"dir": self.notes, "remote": "/home/alex/projects/notes", "read_only": True},
        ])
        self.assertTrue(res["ok"], res)
        self.assertTrue(res["key_ok"])
        self.assertTrue(res["readable"])

        self.assertIn("MOUNT_UNITS=()\n", read(self.paths.dispatcher("laptop")))
        with open(self.paths.mounts_file("laptop")) as f:
            self.assertEqual(f.read(),
                             f"{self.home}\t/home/alex\tno\t10s\t2G\n"
                             f"{self.notes}\t/home/alex/projects/notes\tyes\t30s\t2G\n")

        text = read(self.unit_path(c.mount_unit(self.notes)))
        self.assertIn("What=laptop:/home/alex/projects/notes\n", text)
        self.assertIn(f"Where={self.notes}\n", text)
        self.assertIn("Type=rclone\n", text)
        self.assertIn(",read_only\n", text)
        self.assertIn("dir_cache_time=30s", text)
        self.assertIn(f"uid={os.getuid()},", text)
        self.assertTrue(os.path.exists(self.unit_path(c.automount_unit(self.notes))))
        self.assertTrue(os.path.isdir(self.notes))

        calls = self.calls()
        self.assertIn(f"systemctl enable {c.automount_unit(self.home)}", calls)
        self.assertIn(f"systemctl restart {c.automount_unit(self.notes)}", calls)
        self.assertIn("systemctl daemon-reload", calls)

    def test_idle_minutes(self):
        """Saved per mount, written to the automount, and 10 minutes when never set."""
        dirs = [os.path.join(self.mnt, d) for d in ("old", "long", "never", "hides")]
        res = self.apply([{"dir": dirs[0], "remote": "/a"},
                          {"dir": dirs[1], "remote": "/b", "idle": 90},
                          {"dir": dirs[2], "remote": "/c", "idle": 0}])
        self.assertEqual([m["idle"] for m in res["mounts"]], [10, 90, 0])
        for d, value in zip(dirs, ("10min", "90min", "0")):
            unit = read(os.path.join(self.paths.systemd_dir, c.automount_unit(d)))
            self.assertIn(f"TimeoutIdleSec={value}\n", unit)
        lines = read(self.paths.mounts_file("laptop")).splitlines()
        self.assertEqual(lines[0], f"{dirs[0]}\t/a\tno\t30s\t2G")      # as before the setting
        self.assertEqual(lines[2], f"{dirs[2]}\t/c\tno\t30s\t2G\t\t\t0")
        mounts, _ = c.read_mounts(self.paths, "laptop")
        self.assertEqual([(m.idle, m.crypt, m.hide_crypt) for m in mounts],
                         [(10, "", False), (90, "", False), (0, "", False)])
        # Export files: kept, and 10 minutes in one from before the setting
        conn = c.read_connection(self.paths, "laptop")
        d = conn.to_dict()
        self.assertEqual([m.idle for m in c.Connection.from_dict(d).mounts], [10, 90, 0])
        for m in d["mounts"]:
            del m["idle"]
        self.assertEqual([m.idle for m in c.Connection.from_dict(d).mounts], [10, 10, 10])

    def test_disable_one_and_all(self):
        """Disabled: no units, not in the network script, folder empty but there, and
        everything needed to bring it back is kept."""
        units = lambda d: [os.path.exists(self.unit_path(u)) for u in
                           (c.mount_unit(d), c.automount_unit(d))]
        rows = [{"dir": self.home, "remote": "/home/alex", "idle": 0},
                {"dir": self.notes, "remote": "/notes", "read_only": True}]
        self.assertTrue(self.apply(rows)["ok"])
        plain = read(self.paths.mounts_file("laptop"))
        hook = read(self.paths.dispatcher("laptop"))

        res = self.apply([dict(rows[0], disabled=True), rows[1]])
        self.assertTrue(res["ok"], res)
        self.assertEqual((res["removed"], res["mounts"][0]["disabled"]), ([], True))
        self.assertEqual((units(self.home), units(self.notes)), ([False] * 2, [True] * 2))
        self.assertEqual(os.listdir(self.home), [])
        script = read(self.paths.dispatcher("laptop"))
        self.assertIn(self.notes, script)
        self.assertNotIn(self.home, script)
        self.assertNotIn(c.mount_unit(self.home), script)

        # The whole connection as well: nothing asks the server, which may be off
        before = len(self.calls())
        off = [dict(rows[0], disabled=True, server_disabled=True),
               dict(rows[1], server_disabled=True)]
        res = self.apply(off)
        self.assertTrue(res["ok"], res)
        self.assertEqual((res["key_ok"], res["readable"]), (None, None))
        self.assertNotIn("ssh ", self.calls()[before:])
        self.assertFalse(os.path.exists(self.paths.dispatcher("laptop")))
        self.assertEqual(units(self.notes), [False] * 2)
        self.assertTrue(os.path.exists(self.paths.key("laptop")))
        conn = c.read_connection(self.paths, "laptop")
        self.assertTrue(c.connection_disabled(conn.mounts))
        self.assertEqual([(m.idle, m.read_only) for m in conn.mounts], [(0, False), (10, True)])
        copy = c.Connection.from_dict(json.loads(json.dumps(conn.to_dict())))   # exports
        self.assertEqual(copy.mounts, conn.mounts)

        # Renaming keeps it off
        self.assertTrue(self.helper("rename", data={"old": "laptop", "new": "devbox"})["ok"])
        self.assertEqual(c.read_connection(self.paths, "devbox").mounts, conn.mounts)
        self.assertEqual(units(self.notes), [False] * 2)
        self.assertTrue(self.helper("rename", data={"old": "devbox", "new": "laptop"})["ok"])

        # Enabling the connection leaves the one disabled by itself
        on = c.set_disabled(conn.mounts, False)
        self.assertEqual([m.active for m in on], [False, True])
        self.assertTrue(self.apply([m.to_dict() for m in on])["ok"])
        self.assertEqual((units(self.home), units(self.notes)), ([False] * 2, [True] * 2))
        on = c.set_disabled(on, False, self.home)
        self.assertTrue(self.apply([m.to_dict() for m in on])["ok"])
        self.assertEqual(units(self.home), [True] * 2)
        self.assertEqual(read(self.paths.mounts_file("laptop")), plain)
        self.assertEqual(read(self.paths.dispatcher("laptop")), hook)

    def test_remove_disabled_mount(self):
        """Its empty folder goes; files saved there meanwhile stay and are reported."""
        rows = [{"dir": self.home, "remote": "/a", "disabled": True},
                {"dir": self.notes, "remote": "/b", "disabled": True}]
        self.apply(rows)
        self.apply([dict(r, disabled=False) for r in rows])
        self.apply(rows)
        with open(os.path.join(self.notes, "mine.txt"), "w") as f:
            f.write("x")
        old = c.read_connection(self.paths, "laptop").mounts
        self.assertEqual(c.files_in_the_way(old, c.set_disabled(old, False, self.home)), [])
        self.assertEqual(c.files_in_the_way(old, c.set_disabled(old, False, self.notes)),
                         [self.notes])
        res = self.apply([])
        self.assertTrue(res["ok"], res)
        self.assertFalse(os.path.exists(self.home))
        self.assertEqual(read(os.path.join(self.notes, "mine.txt")), "x")
        self.assertIn("isn't empty", json.dumps(res))

    def test_never_idle_mounts_at_startup(self):
        """The network script mounts them once the server answers; others wait to be
        opened. An address renewal doesn't bring back one that was unmounted."""
        import socket
        never, timed = os.path.join(self.mnt, "never"), os.path.join(self.mnt, "timed")
        self.assertTrue(self.apply([{"dir": never, "remote": "/a", "idle": 0},
                                    {"dir": timed, "remote": "/b", "idle": 30}])["ok"])
        mount = c.mount_unit(never)
        self.assertIn(f"systemctl start --no-block {mount}\n", self.calls())   # after Apply
        self.assertNotIn(f"--no-block {c.mount_unit(timed)}", self.calls())
        text = read(self.paths.dispatcher("laptop"))
        self.assertIn(f"MOUNT_UNITS=({shlex.quote(mount)})\n", text)

        with socket.create_server(("127.0.0.1", 0)) as server:
            port = server.getsockname()[1]
            script = os.path.join(self.root, "hook")
            with open(script, "w") as f:
                f.write(text.replace("HOST=192.168.1.20\nPORT=22\n",
                                     f"HOST=127.0.0.1\nPORT={port}\n")
                        .replace("OFF=/run/", f"OFF={self.root}/"))

            def calls_for(event):
                before = len(self.calls())
                out = subprocess.run(["bash", script, "eth0", event], env=self.env,
                                     capture_output=True, text=True)
                self.assertEqual((out.returncode, out.stderr), (0, ""))
                return self.calls()[before:]

            autos = " ".join(c.automount_unit(d) for d in (never, timed))
            for event in ("up", "vpn-up", "connectivity-change"):
                self.assertEqual(calls_for(event), f"systemctl start --no-block {autos}\n"
                                                   f"systemctl start --no-block {mount}\n")
            self.assertEqual(calls_for("dhcp4-change"), f"systemctl start --no-block {autos}\n")
            self.assertEqual(calls_for("hostname"), "")
        # The server's gone: nothing is mounted
        self.assertNotIn("systemctl start", calls_for("up"))

    def test_startup_setting(self):
        """Mount at startup is its own choice: a Never mount can wait to be opened, and a
        timed one can be made at startup. Files from before the setting read the same."""
        never, timed, old = (os.path.join(self.mnt, d) for d in ("never", "timed", "old"))
        res = self.apply([{"dir": never, "remote": "/a", "idle": 0, "startup": False},
                          {"dir": timed, "remote": "/b", "idle": 30, "startup": True},
                          {"dir": old, "remote": "/c", "idle": 0}])
        self.assertEqual([m["startup"] for m in res["mounts"]], [False, True, True])
        text = read(self.paths.dispatcher("laptop"))
        units = " ".join(shlex.quote(c.mount_unit(d)) for d in (timed, old))
        self.assertIn(f"MOUNT_UNITS=({units})\n", text)
        self.assertNotIn(f"--no-block {c.mount_unit(never)}", self.calls())
        lines = read(self.paths.mounts_file("laptop")).splitlines()
        self.assertEqual(lines, [f"{never}\t/a\tno\t30s\t2G\t\t\t0\t\tno",
                                 f"{timed}\t/b\tno\t30s\t2G\t\t\t30\t\tyes",
                                 f"{old}\t/c\tno\t30s\t2G\t\t\t0"])
        mounts, _ = c.read_mounts(self.paths, "laptop")
        self.assertEqual([(m.idle, m.startup) for m in mounts], [(0, False), (30, True), (0, True)])
        d = c.read_connection(self.paths, "laptop").to_dict()
        self.assertEqual([m.startup for m in c.Connection.from_dict(d).mounts],
                         [False, True, True])
        for m in d["mounts"]:
            del m["startup"]                   # an export from before the setting
        self.assertEqual([m.startup for m in c.Connection.from_dict(d).mounts],
                         [True, False, True])

    def test_idle_refuses_other_values(self):
        for bad in (45, -10, "10min", "", None, "0\nX=1"):
            with self.assertRaises(c.ValidationError):
                c.validate_idle(bad)
        self.assertEqual([c.validate_idle(v) for v in ("never", "Never", "20", 60, 0)],
                         [0, 0, 20, 60, 0])

    def test_dispatcher_script(self):
        self.apply([{"dir": self.home, "remote": "/home/alex"}])
        disp = self.paths.dispatcher("laptop")
        self.assertEqual(stat.S_IMODE(os.stat(disp).st_mode), 0o755)
        self.assertEqual(subprocess.run(["bash", "-n", disp]).returncode, 0)
        out = subprocess.run(
            ["bash", "-c", f'source <(sed -n "3,7p" {disp}); '
                           'printf "%s|%s|%s|%s\\n" "$HOST" "${DIRS[0]}" '
                           '"${START_UNITS[0]}" "${STOP_UNITS[0]}"'],
            capture_output=True, text=True)
        self.assertEqual(out.stdout.strip(),
                         f"192.168.1.20|{self.home}|{c.automount_unit(self.home)}|"
                         f"{c.mount_unit(self.home)}")

    def test_remove_one_mount(self):
        self.apply([{"dir": self.home, "remote": "/home/alex"},
                    {"dir": self.notes, "remote": "/home/alex/projects/notes"}])
        res = self.apply([{"dir": self.home, "remote": "/home/alex"}])
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["removed"], [self.notes])
        self.assertFalse(os.path.exists(self.unit_path(c.mount_unit(self.notes))))
        self.assertFalse(os.path.exists(self.notes))
        self.assertTrue(os.path.exists(self.unit_path(c.mount_unit(self.home))))

    def test_remove_all_mounts_drops_dispatcher(self):
        self.apply([{"dir": self.home, "remote": "/home/alex"}])
        self.apply([])
        self.assertFalse(os.path.exists(self.paths.dispatcher("laptop")))

    def test_folder_used_by_other_mount(self):
        other = os.path.join(self.mnt, "camera")
        open(self.unit_path(c.mount_unit(other)), "w").close()
        res = self.apply([{"dir": other, "remote": "/mnt/data/camera"}])
        self.assertFalse(res["ok"])
        self.assertIn("already used by another mount", res["error"])

    def test_validation(self):
        bad_mounts = [
            {"dir": self.mnt + "/a b", "remote": "/x"},
            {"dir": "/etc/rclone-x", "remote": "/x"},
            {"dir": "/home", "remote": "/x"},
            {"dir": self.home, "remote": "relative/path"},
            {"dir": self.home, "remote": '/has"quote'},
            {"dir": self.home, "remote": "/x", "refresh": "soon"},
            {"dir": self.home + "/../escape", "remote": "/x"},
        ]
        for m in bad_mounts:
            self.assertFalse(self.apply([m])["ok"], m)
        twice = [{"dir": self.home, "remote": "/a"}, {"dir": self.home, "remote": "/b"}]
        self.assertFalse(self.apply(twice)["ok"])

    def test_percent_and_spaces_in_remote(self):
        res = self.apply([{"dir": self.notes, "remote": "/mnt/data/projects/3D Modeling/50%"}])
        self.assertTrue(res["ok"], res)
        text = read(self.unit_path(c.mount_unit(self.notes)))
        self.assertIn("What=laptop:/mnt/data/projects/3D Modeling/50%%\n", text)

    def test_key_not_accepted_yet(self):
        res = self.apply([{"dir": self.home, "remote": "/home/alex"}],
                         env=dict(self.env, SADDLEUP_SSH_EXIT="255"))
        self.assertTrue(res["ok"], res)
        self.assertFalse(res["key_ok"])
        self.assertIsNone(res["readable"])

    def test_unknown_connection(self):
        res = self.apply([], name="nope")
        self.assertFalse(res["ok"])


class ImportTests(HelperTestCase):
    """Mounts made by earlier single-mount installer scripts."""

    def test_old_unit_is_imported_and_kept(self):
        self.prepare()
        home = os.path.join(self.mnt, "laptop")
        with open(self.unit_path(c.mount_unit(home)), "w") as f:
            f.write(f"[Mount]\nWhat=laptop:/home/alex\nWhere={home}\nType=rclone\n"
                    "Options=rw,_netdev,allow_other,dir_cache_time=10s,read_only\n")
        conn = c.read_connection(self.paths, "laptop")
        self.assertTrue(conn.imported)
        self.assertEqual(conn.mounts, [c.Mount(home, "/home/alex", True, "10s")])
        # Re-applying the imported list must not see its own folder as taken
        res = self.apply([m.to_dict() for m in conn.mounts])
        self.assertTrue(res["ok"], res)
        self.assertFalse(c.read_connection(self.paths, "laptop").imported)

    def test_nas_installer_conf_is_not_a_connection(self):
        os.makedirs(self.paths.rclone_dir, exist_ok=True)
        open(os.path.join(self.paths.rclone_dir, "rclone.conf"), "w").close()
        open(os.path.join(self.paths.rclone_dir, "id_ed25519_nas"), "w").close()
        self.assertEqual(c.connection_names(self.paths), [])


class ServiceModeTests(HelperTestCase):
    def setUp(self):
        super().setUp()
        open(self.paths.ostree_flag, "w").close()
        self.prepare()
        self.home = os.path.join(self.mnt, "laptop")

    def test_service_unit(self):
        res = self.apply([{"dir": self.home, "remote": "/home/alex", "refresh": "10s"}])
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["mode"], "service")
        text = read(self.unit_path(c.service_unit(self.home)))
        self.assertIn('mount "laptop:/home/alex" ' + self.home + " --allow-other", text)
        self.assertIn("--dir-cache-time 10s", text)
        self.assertIn("Type=notify", text)
        self.assertFalse(os.path.exists(self.unit_path(c.mount_unit(self.home))))
        self.assertIn(f"systemctl stop {c.service_unit(self.home)}", self.calls())
        self.assertIn(f"systemctl start --no-block {c.service_unit(self.home)}", self.calls())

    def test_disable(self):
        row = {"dir": self.home, "remote": "/home/alex"}
        self.apply([row])
        self.assertTrue(self.apply([dict(row, server_disabled=True)])["ok"])
        self.assertFalse(os.path.exists(self.unit_path(c.service_unit(self.home))))
        self.assertTrue(self.apply([row])["ok"])
        self.assertTrue(os.path.exists(self.unit_path(c.service_unit(self.home))))

    def test_switch_from_automount_cleans_old_units(self):
        open(self.unit_path(c.mount_unit(self.home)), "w").close()
        open(self.unit_path(c.automount_unit(self.home)), "w").close()
        with open(self.paths.mounts_file("laptop"), "w") as f:
            f.write(f"{self.home}\t/home/alex\tno\t30s\n")
        res = self.apply([{"dir": self.home, "remote": "/home/alex"}])
        self.assertTrue(res["ok"], res)
        self.assertFalse(os.path.exists(self.unit_path(c.mount_unit(self.home))))
        self.assertFalse(os.path.exists(self.unit_path(c.automount_unit(self.home))))
        self.assertTrue(os.path.exists(self.unit_path(c.service_unit(self.home))))


class OtherCommandTests(HelperTestCase):
    def test_remove_connection(self):
        self.prepare()
        home = os.path.join(self.mnt, "laptop")
        self.apply([{"dir": home, "remote": "/home/alex"}])
        res = self.helper("remove-connection", "laptop")
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["removed_mounts"], [home])
        self.assertTrue(res["pubkey"].startswith("ssh-ed25519 "))
        for p in (self.paths.conf("laptop"), self.paths.key("laptop"), self.paths.mounts_file("laptop"),
                  self.paths.dispatcher("laptop"), self.unit_path(c.mount_unit(home))):
            self.assertFalse(os.path.exists(p), p)

    def test_fix_permissions(self):
        self.prepare()
        os.chmod(self.paths.conf("laptop"), 0o600)
        os.chmod(self.paths.rclone_dir, 0o700)
        res = self.helper("fix-permissions")
        self.assertTrue(res["ok"], res)
        self.assertEqual(stat.S_IMODE(os.stat(self.paths.conf("laptop")).st_mode), 0o644)
        self.assertEqual(stat.S_IMODE(os.stat(self.paths.rclone_dir).st_mode), 0o755)
        self.assertEqual(stat.S_IMODE(os.stat(self.paths.key("laptop")).st_mode), 0o600)

    def test_logs(self):
        res = self.helper("logs", "laptop", os.path.join(self.mnt, "laptop"))
        self.assertTrue(res["ok"], res)
        self.assertIn("log for", res["log"])

    def test_unknown_command(self):
        self.assertFalse(self.helper("frobnicate")["ok"])

    def test_locked_state(self):
        self.prepare()
        os.chmod(self.paths.rclone_dir, 0o000)
        try:
            with self.assertRaises(c.StateLocked):
                c.read_all(self.paths)
        finally:
            os.chmod(self.paths.rclone_dir, 0o755)


class BackendTests(HelperTestCase):
    """The GUI's real backend, talking to the helper without pkexec (SADDLEUP_NO_PKEXEC)."""

    def setUp(self):
        super().setUp()
        from saddleup.gui.backend import Backend, BackendError
        self.BackendError = BackendError
        self._old_env = dict(os.environ)
        os.environ.update(SADDLEUP_ROOT=self.root, SADDLEUP_NO_PKEXEC="1", PATH=self.env["PATH"])
        self.backend = Backend(helper=HELPER, paths=self.paths)

    def tearDown(self):
        os.environ.clear()
        os.environ.update(self._old_env)
        super().tearDown()

    def test_prepare_apply_load_status(self):
        res = self.backend.prepare("laptop", "192.168.1.20", 22, "alex", [HOST_KEY])
        self.assertTrue(res["pubkey"].startswith("restrict "))
        home = os.path.join(self.mnt, "laptop")
        self.backend.apply("laptop", [c.Mount(home, "/home/alex", False, "10s")])
        conns = self.backend.load()
        self.assertEqual([x.name for x in conns], ["laptop"])
        self.assertEqual(conns[0].mounts[0].dir, home)
        # Stub systemctl prints nothing for is-active, so the mount reads as off
        self.assertEqual(self.backend.status(conns[0].mounts[0]).state, "off")
        self.assertEqual(self.backend.status(c.Mount(self.mnt + "/x", "/x")).state,
                         "not-applied")

    def test_list_dirs_runs_real_script(self):
        self._ssh_runs_locally()
        folder = os.path.join(self.root, "remote")
        for d in ("b", "A", ".hidden"):
            os.makedirs(os.path.join(folder, d))
        for name in ("file", ".zz-file"):   # a hidden *file* last used to fail the listing
            open(os.path.join(folder, name), "w").close()
        conn = c.Connection("laptop", "192.168.1.20", 22, "alex")
        self.assertEqual(self.backend.list_dirs(conn, folder), [".hidden", "A", "b"])
        self.assertEqual(self.backend.list_dirs(conn, os.path.join(folder, "A")), [])
        with self.assertRaises(self.BackendError):
            self.backend.list_dirs(conn, os.path.join(folder, "missing"))

    def _ssh_runs_locally(self, shell="sh"):
        with open(os.path.join(self.stubs, "ssh"), "w") as f:
            f.write(f'#!/bin/bash\nexec {shell} -c "${{@: -1}}"\n')

    def test_remote_scripts_work_in_any_login_shell(self):
        """zsh (TrueNAS) fails on a .* that matches nothing; csh and fish aren't sh-like.
        Shells this computer lacks are skipped; the check below covers them anyway."""
        folder = os.path.join(self.root, "it's a $HOME folder")
        os.makedirs(os.path.join(folder, "only visible"))
        os.environ["HOME"] = home = os.path.join(self.root, "shell-home")
        os.makedirs(home)
        conn = c.Connection("nas", "192.168.1.10", 22, "alex", mounts=[c.Mount("/m", folder)])
        key = "restrict ssh-ed25519 AAAAk rclone-nas@desktop"
        for shell in ("sh", "bash", "zsh", "tcsh", "csh", "fish", "mksh"):
            if not shutil.which(shell):
                continue
            with self.subTest(shell=shell):
                self._ssh_runs_locally(shell)
                self.assertEqual(self.backend.list_dirs(conn, folder), ["only visible"])
                self.assertEqual(
                    self.backend.list_dirs(conn, os.path.join(folder, "only visible")), [])
                with self.assertRaises(self.BackendError):
                    self.backend.list_dirs(conn, os.path.join(folder, "missing"))
                self.assertGreater(self.backend.about(conn)["total"], 0)
                self.assertEqual(self.backend.install_pubkey(conn, key), 0)
                self.assertEqual(read(os.path.join(home, ".ssh", "authorized_keys")), key + "\n")
                self.assertEqual(self.backend.remove_pubkey(conn, key), 1)

    def test_login_shell_only_starts_sh(self):
        with open(os.path.join(self.stubs, "ssh"), "w") as f:
            f.write('#!/bin/bash\n[ "${@: -1}" = sh ] || exit 9\nexec sh\n')
        conn = c.Connection("nas", "192.168.1.10", 22, "alex")
        self.assertEqual(self.backend.list_dirs(conn, self.stubs), [])

    def test_authorized_keys_add_replace_remove(self):
        self._ssh_runs_locally()
        home = os.path.join(self.root, "remote-home")
        os.makedirs(home)
        os.environ["HOME"] = home
        auth = os.path.join(home, ".ssh", "authorized_keys")
        conn = c.Connection("server1", "192.168.1.22", 22, "alex")
        others = ("ssh-ed25519 AAAAothers1 workstation\n"
                  'restrict,command="/x",from="192.168.1.1" ssh-ed25519 AAAAothers2 root@router\n'
                  "restrict ssh-ed25519 AAAAotherconn rclone-laptop@desktop\n"
                  "ssh-ed25519 AAAAunrestricted rclone-server1@desktop\n")
        old = "restrict ssh-ed25519 AAAAold rclone-server1@desktop"
        new = "restrict ssh-ed25519 AAAAnew rclone-server1@desktop"

        # No ~/.ssh yet: it's created with the key
        self.assertEqual(self.backend.install_pubkey(conn, old), 0)
        self.assertEqual(read(auth), old + "\n")
        self.assertEqual(stat.S_IMODE(os.stat(auth).st_mode), 0o600)

        with open(auth, "w") as f:
            f.write(others + old + "\n" + old + "\n")
        os.chmod(auth, 0o640)
        # The new key replaces both copies of the old one; nothing else changes
        self.assertEqual(self.backend.install_pubkey(conn, new), 2)
        self.assertEqual(read(auth), others + new + "\n")
        self.assertEqual(stat.S_IMODE(os.stat(auth).st_mode), 0o640)
        # Adding it again keeps one copy
        self.assertEqual(self.backend.install_pubkey(conn, new), 1)
        self.assertEqual(read(auth), others + new + "\n")
        # Removing with the local .pub line (no "restrict" prefix)
        self.assertEqual(self.backend.remove_pubkey(conn, new.removeprefix("restrict ")), 1)
        self.assertEqual(read(auth), others)
        self.assertEqual(os.listdir(os.path.dirname(auth)), ["authorized_keys"])

    def _ssh_refuses(self, stderr):
        with open(os.path.join(self.stubs, "ssh"), "w") as f:
            f.write(f"#!/bin/bash\necho '{stderr}' >&2\nexit 255\n")

    def test_refused_login_says_which_key(self):
        home = os.path.join(self.root, "myhome")
        os.makedirs(os.path.join(home, ".ssh"))
        os.environ["HOME"] = home
        conn = c.Connection("nas", "192.168.1.10", 2222, "alex")
        self._ssh_refuses("alex@192.168.1.10: Permission denied (publickey).")

        def message(fn, *args):
            with self.assertRaises(self.BackendError) as e:
                fn(*args)
            return str(e.exception)

        text = message(self.backend.remote_home, conn)
        for part in ("Permission denied (publickey)", "Your own SSH key", "made for 'nas'",
                     "doesn't take passwords", "ssh-keygen -t ed25519",
                     "ssh -p 2222 alex@192.168.1.10", "press Enter"):
            self.assertIn(part, text)
        self.assertIn("Your own SSH key", message(self.backend.list_dirs, conn, "/mnt"))

        pub = os.path.join(home, ".ssh", "id_ed25519.pub")
        open(pub, "w").close()
        self.backend.terminal = True
        text = message(self.backend.remote_home, conn)
        self.assertIn(pub, text)
        self.assertNotIn("ssh-keygen", text)
        self.assertIn("saddle-up-cli add-mount nas /remote/folder", text)

        text = message(self.backend.install_pubkey, conn, "restrict ssh-ed25519 AAAA rclone-nas@t")
        self.assertIn("To fix key 1", text)
        self.assertNotIn("skip browsing", text)
        self.assertNotIn("To fix key 1", message(self.backend.remove_pubkey, conn,
                                                 "ssh-ed25519 AAAA rclone-nas@t"))

        self._ssh_refuses("alex@192.168.1.10: Permission denied (publickey,password).")
        self.assertNotIn("take passwords", message(self.backend.remote_home, conn))
        # Other failures aren't about keys
        for err in ("ssh: connect to host 192.168.1.10 port 22: No route to host",
                    "Host key verification failed.", "ls: x: Permission denied"):
            self._ssh_refuses(err)
            self.assertNotIn("two keys", message(self.backend.remote_home, conn))

    def test_remove_pubkey_without_file(self):
        self._ssh_runs_locally()
        os.environ["HOME"] = os.path.join(self.root, "nohome")
        os.makedirs(os.environ["HOME"])
        conn = c.Connection("x", "h", 22, "u")
        self.assertEqual(self.backend.remove_pubkey(conn, "ssh-ed25519 AAAAk rclone-x@t"), 0)
        self.assertFalse(os.path.exists(os.path.join(os.environ["HOME"], ".ssh")))

    def test_helper_error_is_raised(self):
        with self.assertRaises(self.BackendError):
            self.backend.apply("nope", [])


TOKEN = ('{"access_token":"ya29.demo","token_type":"Bearer",'
         '"refresh_token":"1//demo-refresh","expiry":"2026-12-21T20:00:00Z"}')
CLIENT_ID = "123456789-abcdef.apps.googleusercontent.com"
SECRET = "GOCSPX-demo_secret-123"


class DriveHelperTests(HelperTestCase):
    def prepare_drive(self, **extra):
        data = {"name": "gdrive", "client_id": CLIENT_ID, "client_secret": SECRET,
                "token": TOKEN, "source": "my-drive"}
        data.update(extra)
        return self.helper("prepare-drive", data=data)

    def test_prepare_writes_root_only_conf_and_public_info(self):
        res = self.prepare_drive()
        self.assertTrue(res["ok"], res)
        self.assertTrue(res["signed_in"])
        conf = read(self.paths.conf("gdrive"))
        self.assertIn("[gdrive]\ntype = drive\n", conf)
        self.assertIn(f"client_id = {CLIENT_ID}\n", conf)
        self.assertIn('token = {"access_token":"ya29.demo"', conf)
        self.assertIn("scope = drive\n", conf)
        self.assertEqual(stat.S_IMODE(os.stat(self.paths.conf("gdrive")).st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(os.stat(self.paths.info("gdrive")).st_mode), 0o644)
        self.assertNotIn("refresh", read(self.paths.info("gdrive")))
        conns = c.read_all(self.paths)
        self.assertEqual([(x.name, x.kind, x.source) for x in conns],
                         [("gdrive", "drive", "my-drive")])
        self.assertEqual(conns[0].describe(), "Google Drive · My Drive")

    def test_shared_drive_and_shared_with_me(self):
        res = self.prepare_drive(source="shared-drive", team_drive="0AbCdEfGhIjK",
                                 source_name="Family\nPhotos")
        self.assertTrue(res["ok"], res)
        self.assertIn("team_drive = 0AbCdEfGhIjK\n", read(self.paths.conf("gdrive")))
        conn = c.read_connection(self.paths, "gdrive")
        self.assertEqual(conn.source_name, "FamilyPhotos")
        self.assertEqual(conn.describe(), "Google Drive · FamilyPhotos")
        res = self.prepare_drive(source="shared-with-me", token=None)   # keeps the sign-in
        self.assertTrue(res["ok"], res)
        conf = read(self.paths.conf("gdrive"))
        self.assertIn("shared_with_me = true\n", conf)
        self.assertNotIn("team_drive", conf)
        self.assertIn("1//demo-refresh", conf)

    def test_bad_input_refused(self):
        for extra in ({"client_id": "nope"}, {"client_secret": "a b"},
                      {"token": '{"access_token":"x"}'}, {"token": "not json"},
                      {"source": "everything"}, {"source": "shared-drive", "team_drive": "x;y"},
                      {"name": "../etc"}):
            res = self.prepare_drive(**extra)
            self.assertFalse(res["ok"], extra)
        self.assertFalse(os.path.exists(self.paths.conf("gdrive")))

    def test_edit_without_sign_in_needs_same_client_id(self):
        self.assertTrue(self.prepare_drive()["ok"])
        res = self.prepare_drive(token=None,
                                 client_id="999-other.apps.googleusercontent.com")
        self.assertFalse(res["ok"])
        self.assertIn("sign in", res["error"])

    def test_names_cant_clash_with_ssh(self):
        self.prepare()                                  # SSH connection "laptop"
        self.assertFalse(self.prepare_drive(name="laptop")["ok"])
        self.assertTrue(self.prepare_drive()["ok"])
        res = self.helper("prepare-connection", data={
            "name": "gdrive", "host": "192.168.1.20", "port": 22, "user": "alex",
            "host_keys": [HOST_KEY]})
        self.assertFalse(res["ok"])

    def test_docs_setting(self):
        prints = os.path.join(self.mnt, "3D-Prints")
        mounts = [{"dir": prints, "remote": "/3D Prints"}]
        # Browser links by default
        self.assertTrue(self.prepare_drive()["ok"])
        self.assertIn("docs = links\n", read(self.paths.info("gdrive")))
        self.assertEqual(c.read_connection(self.paths, "gdrive").docs, "links")
        self.assertTrue(self.apply(mounts, name="gdrive")["ok"])
        self.assertIn(",drive_export_formats=desktop",
                      read(self.unit_path(c.mount_unit(prints))))
        # Switch to Office files: the unit loses the option and is restarted
        self.assertTrue(self.prepare_drive(token=None, docs="office")["ok"])
        self.assertEqual(c.read_connection(self.paths, "gdrive").docs, "office")
        res = self.apply(mounts, name="gdrive")
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["busy"], [])
        self.assertNotIn("drive_export_formats", read(self.unit_path(c.mount_unit(prints))))
        self.assertIn(f"systemctl stop {c.mount_unit(prints)}", self.calls())
        # Web-page links, and an .info written before the setting existed
        self.assertTrue(self.prepare_drive(token=None, docs="web")["ok"])
        self.assertTrue(self.apply(mounts, name="gdrive")["ok"])
        self.assertIn(",drive_export_formats=link.html",
                      read(self.unit_path(c.mount_unit(prints))))
        # Hidden: rclone leaves Docs out of the mount
        self.assertTrue(self.prepare_drive(token=None, docs="hide")["ok"])
        self.assertTrue(self.apply(mounts, name="gdrive")["ok"])
        unit = read(self.unit_path(c.mount_unit(prints)))
        self.assertIn(",drive_skip_gdocs", unit)
        self.assertNotIn("drive_export_formats", unit)
        info = read(self.paths.info("gdrive")).replace("docs = hide\n", "")
        with open(self.paths.info("gdrive"), "w") as f:
            f.write(info)
        self.assertEqual(c.read_connection(self.paths, "gdrive").docs, "links")
        self.assertFalse(self.prepare_drive(token=None, docs="pdf")["ok"])

    def test_busy_folder_reported(self):
        self.assertTrue(self.prepare_drive()["ok"])
        prints = os.path.join(self.mnt, "3D-Prints")
        mounts = [{"dir": prints, "remote": "/3D Prints"}]
        self.assertTrue(self.apply(mounts, name="gdrive")["ok"])
        # Re-applied while a file is open: still mounted after the stop
        res = self.apply(mounts, name="gdrive", env=dict(self.env, SADDLEUP_MOUNTED=prints))
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["busy"], [prints])

    def test_apply_remove_and_fix_permissions(self):
        self.assertTrue(self.prepare_drive()["ok"])
        prints = os.path.join(self.mnt, "3D-Prints")
        res = self.apply([{"dir": prints, "remote": "/3D Prints", "refresh": "1m"}],
                         name="gdrive")
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["kind"], "drive")
        self.assertTrue(res["key_ok"])
        unit = read(self.unit_path(c.mount_unit(prints)))
        self.assertIn("Description=rclone Google Drive Mount: gdrive /3D Prints", unit)
        self.assertIn("What=gdrive:/3D Prints\n", unit)
        disp = read(self.paths.dispatcher("gdrive"))
        self.assertIn("HOST=www.googleapis.com\nPORT=443\n", disp)
        self.assertIn("lsf --dirs-only --max-depth 1 gdrive:", self.calls())

        os.chmod(self.paths.conf("gdrive"), 0o644)
        os.chmod(self.paths.info("gdrive"), 0o600)
        self.assertTrue(self.helper("fix-permissions")["ok"])
        self.assertEqual(stat.S_IMODE(os.stat(self.paths.conf("gdrive")).st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(os.stat(self.paths.info("gdrive")).st_mode), 0o644)

        res = self.helper("remove-connection", "gdrive")
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["pubkey"], "")
        for p in (self.paths.conf("gdrive"), self.paths.info("gdrive"),
                  self.paths.mounts_file("gdrive"), self.unit_path(c.mount_unit(prints))):
            self.assertFalse(os.path.exists(p), p)


class DriveBackendTests(HelperTestCase):
    def setUp(self):
        super().setUp()
        from saddleup.gui import backend as B
        self.B = B
        self._old_env = dict(os.environ)
        os.environ.update(SADDLEUP_ROOT=self.root, SADDLEUP_NO_PKEXEC="1",
                          PATH=self.env["PATH"], XDG_CONFIG_HOME=os.path.join(self.root, "cfg"),
                          XDG_RUNTIME_DIR=os.path.join(self.root, "run"))
        self.backend = B.Backend(helper=HELPER, paths=self.paths)

    def tearDown(self):
        os.environ.clear()
        os.environ.update(self._old_env)
        super().tearDown()

    def rclone_prints(self, text, code=0):
        with open(os.path.join(self.stubs, "rclone"), "w") as f:
            f.write('#!/bin/bash\necho "rclone $*" >> "$SADDLEUP_ROOT/calls.log"\n'
                    f"cat <<'EOF' {'>&2' if code else ''}\n{text}\nEOF\nexit {code}\n")

    def test_parse_authorize_output(self):
        out = ("NOTICE: Make sure your Redirect URL is set to http://127.0.0.1:53682/\n"
               "Paste the following into your remote machine --->\n" + TOKEN +
               "\n<---End paste\n")
        self.assertEqual(json.loads(self.B.parse_authorize_output(out))["refresh_token"],
                         "1//demo-refresh")
        self.assertIsNone(self.B.parse_authorize_output("Failed to get token"))
        self.assertIsNone(self.B.parse_authorize_output(
            'Paste the following into your remote machine --->\n{"access_token":"x"}\n'
            "<---End paste"))

    def test_authorize_runs_rclone(self):
        self.rclone_prints("Paste the following into your remote machine --->\n" + TOKEN
                           + "\n<---End paste")
        token = self.backend.authorize(CLIENT_ID, SECRET)
        self.assertIn("1//demo-refresh", token)
        self.assertIn(f"rclone authorize drive {CLIENT_ID} {SECRET}", self.calls())
        self.rclone_prints("CRITICAL: oauth2: cannot fetch token", code=1)
        with self.assertRaises(self.B.BackendError):
            self.backend.authorize(CLIENT_ID, SECRET)

    def test_authorize_cancel(self):
        import threading
        import time
        with open(os.path.join(self.stubs, "rclone"), "w") as f:
            f.write("#!/bin/bash\nexec sleep 30\n")
        errors = []

        def sign_in():
            try:
                self.backend.authorize(CLIENT_ID, SECRET)
            except Exception as e:      # noqa: BLE001
                errors.append(e)

        t = threading.Thread(target=sign_in)
        start = time.time()
        t.start()
        while self.backend._auth_proc is None and time.time() - start < 5:
            time.sleep(0.02)
        self.backend.cancel_authorize()
        t.join(10)
        self.assertFalse(t.is_alive())
        self.assertLess(time.time() - start, 10)
        self.assertIsInstance(errors[0], self.B.Cancelled)

    def test_prepare_saves_both_copies_and_browses(self):
        self.backend.prepare_drive("gdrive", CLIENT_ID, SECRET, TOKEN, "my-drive")
        mine = self.backend.user_drive_conf("gdrive")
        self.assertEqual(stat.S_IMODE(os.stat(mine).st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(os.stat(os.path.dirname(mine)).st_mode), 0o700)
        self.assertEqual(self.backend.read_user_conf("gdrive")["client_secret"], SECRET)
        conn = self.backend.load()[0]
        self.assertTrue(conn.is_drive)
        self.assertEqual(self.backend.remote_home(conn), "/")

        self.rclone_prints("Taxes/\n3D Prints/\nDocuments/")
        self.assertEqual(self.backend.list_dirs(conn, "/"), ["3D Prints", "Documents", "Taxes"])
        self.assertIn(f"rclone --config {mine} lsf --dirs-only --max-depth 1 gdrive:/",
                      self.calls())
        self.rclone_prints("ERROR : error listing: directory not found", code=3)
        with self.assertRaises(self.B.BackendError) as cm:
            self.backend.list_dirs(conn, "/Nope")
        self.assertIn("doesn't exist", str(cm.exception))

        # Editing without a new sign-in reuses the saved one
        self.rclone_prints("")
        self.backend.prepare_drive("gdrive", CLIENT_ID, SECRET, None, "shared-with-me")
        self.assertEqual(self.backend.read_user_conf("gdrive").get("shared_with_me"), "true")

        self.backend.remove_connection("gdrive")
        self.assertFalse(os.path.exists(mine))
        self.assertEqual(self.backend.load(), [])

    def test_shared_drives(self):
        self.rclone_prints('[{"id":"0AbCdEfGhIjK","kind":"drive#teamDrive","name":"Family"},'
                           '{"id":"bad id!","name":"x"}]')
        drives = self.backend.shared_drives(CLIENT_ID, SECRET, TOKEN)
        self.assertEqual(drives, [("0AbCdEfGhIjK", "Family")])
        self.assertIn("backend drives sharedrives:", self.calls())
        self.assertEqual(os.listdir(os.environ["XDG_RUNTIME_DIR"])
                         if os.path.isdir(os.environ["XDG_RUNTIME_DIR"]) else [], [])

    def test_no_saved_sign_in(self):
        conn = c.Connection("gdrive", kind="drive")
        with self.assertRaises(self.B.BackendError):
            self.backend.list_dirs(conn, "/")
        with self.assertRaises(self.B.BackendError):
            self.backend.prepare_drive("gdrive", CLIENT_ID, SECRET, None, "my-drive")


class CommonTests(unittest.TestCase):
    def test_default_mount_dir(self):
        self.assertEqual(c.default_mount_dir("laptop", "/home/alex", "/home/alex"),
                         "/var/mnt/laptop")
        self.assertEqual(c.default_mount_dir("nas", "/", None), "/var/mnt/nas")
        # The connection's own folder already has its name
        self.assertEqual(c.default_mount_dir("nas", "/", None, "/var/mnt/nas"), "/var/mnt/nas")
        self.assertEqual(c.default_mount_dir("nas", "/Music", None, "/var/mnt/nas"),
                         "/var/mnt/nas/Music")
        self.assertEqual(c.default_mount_dir("nas", "/mnt/data/projects/3D Modeling", None),
                         "/var/mnt/3D-Modeling")

    def test_validate_mount_dir(self):
        self.assertEqual(c.validate_mount_dir("/var/mnt/laptop/"), "/var/mnt/laptop")
        self.assertEqual(c.validate_mount_dir("/home/alex/laptop"), "/home/alex/laptop")
        for bad in ("/var/mnt", "/usr/local/x", "relative", "/var/mnt/a b", "/var/mnt/x;y"):
            with self.assertRaises(c.ValidationError, msg=bad):
                c.validate_mount_dir(bad)

    def test_remote_path_normalised(self):
        self.assertEqual(c.validate_remote_path("//home//alex/"), "/home/alex")



class RemoteHelperTests(HelperTestCase):
    def prepare_remote(self, kind="smb", values=None, name="office-pc", **extra):
        if values is None:
            values = {"host": "192.168.1.50", "user": "alex", "pass": "hunter2"}
        return self.helper("prepare-remote", data={"name": name, "kind": kind,
                                                   "values": values, **extra})

    def test_smb_conf_info_and_user_copy(self):
        res = self.prepare_remote()
        self.assertTrue(res["ok"], res)
        conf = read(self.paths.conf("office-pc"))
        self.assertIn("[office-pc]\ntype = smb\nhost = 192.168.1.50\nport = 445\n", conf)
        self.assertIn("pass = obscured-hunter2\n", conf)
        self.assertIn("domain = WORKGROUP\n", conf)
        self.assertEqual(res["user_conf"], conf)
        self.assertEqual(stat.S_IMODE(os.stat(self.paths.conf("office-pc")).st_mode), 0o600)
        info = read(self.paths.info("office-pc"))
        self.assertIn("kind = smb\n", info)
        self.assertNotIn("hunter2", info)
        conn = c.read_connection(self.paths, "office-pc")
        self.assertEqual((conn.kind, conn.host, conn.port), ("smb", "192.168.1.50", 445))
        self.assertEqual(conn.describe(), "SMB · alex@192.168.1.50")
        # Editing with an empty password keeps the saved one (not obscured again)
        res = self.prepare_remote(values={"host": "192.168.1.51", "user": "alex", "pass": ""})
        self.assertTrue(res["ok"], res)
        conf = read(self.paths.conf("office-pc"))
        self.assertIn("host = 192.168.1.51\n", conf)
        self.assertIn("pass = obscured-hunter2\n", conf)

    def test_apply_uses_type_host_and_cache(self):
        self.assertTrue(self.prepare_remote()["ok"])
        scans = os.path.join(self.mnt, "scans")
        res = self.apply([{"dir": scans, "remote": "/scans", "cache": "10g"}], name="office-pc")
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["kind"], "smb")
        unit = read(self.unit_path(c.mount_unit(scans)))
        self.assertIn("vfs_cache_max_size=10G", unit)
        self.assertIn("Description=rclone SMB share (Windows / Samba) Mount", unit)
        self.assertIn("HOST=192.168.1.50\nPORT=445\n", read(self.paths.dispatcher("office-pc")))
        self.assertEqual(c.read_mounts(self.paths, "office-pc")[0][0].cache, "10G")
        self.assertFalse(self.apply([{"dir": scans, "remote": "/s", "cache": "lots"}],
                                    name="office-pc")["ok"])

    def test_other_types(self):
        cases = {
            "webdav": {"url": "https://cloud.example.com/remote.php/dav/files/m/",
                       "user": "m", "pass": "x"},
            "s3": {"provider": "Cloudflare", "endpoint": "https://abc.r2.cloudflarestorage.com",
                   "access_key_id": "AKIAEXAMPLE", "secret_access_key": "s3cr3t"},
            "b2": {"account": "0012345abcdef", "key": "K001secret"},
        }
        for kind, values in cases.items():
            res = self.prepare_remote(kind, values, name=f"x{kind}")
            self.assertTrue(res["ok"], (kind, res))
            conn = c.read_connection(self.paths, f"x{kind}")
            self.assertEqual(conn.kind, kind)
            self.assertNotIn("secret", read(self.paths.info(f"x{kind}")).replace(
                "secret_access_key", ""))
        self.assertIn("env_auth = false\n", read(self.paths.conf("xs3")))
        self.assertIn("secret_access_key = s3cr3t\n", read(self.paths.conf("xs3")))
        self.assertEqual(c.read_connection(self.paths, "xwebdav").host, "cloud.example.com")
        self.assertEqual(c.read_connection(self.paths, "xs3").host,
                         "abc.r2.cloudflarestorage.com")

    def test_oauth_types_need_a_token(self):
        self.assertFalse(self.prepare_remote("dropbox", {}, name="dbx")["ok"])
        res = self.prepare_remote("dropbox", {}, name="dbx", token=TOKEN)
        self.assertTrue(res["ok"], res)
        self.assertIn("token = {", read(self.paths.conf("dbx")))
        self.assertTrue(self.prepare_remote("dropbox", {}, name="dbx")["ok"])  # keeps it
        res = self.prepare_remote("onedrive", {"drive_id": "b!abc123", "drive_type": "personal",
                                               "drive_label": "Personal (Mark)"},
                                  name="od", token=TOKEN)
        self.assertTrue(res["ok"], res)
        conf = read(self.paths.conf("od"))
        self.assertIn("drive_id = b!abc123\ndrive_type = personal\n", conf)
        self.assertNotIn("drive_label", conf)
        self.assertEqual(c.read_connection(self.paths, "od").describe(),
                         "OneDrive · Personal (Mark)")

    def test_bad_input_and_clashes(self):
        for kind, values in (("smb", {"host": "bad host", "user": "m", "pass": "x"}),
                             ("smb", {"host": "h", "user": "m", "pass": "a\nb"}),
                             ("webdav", {"url": "ftp://x", "user": "m", "pass": "x"}),
                             ("s3", {"access_key_id": "no spaces please",
                                     "secret_access_key": "x"}),
                             ("nfs", {})):
            self.assertFalse(self.prepare_remote(kind, values)["ok"], (kind, values))
        self.prepare()                                  # SSH connection "laptop"
        self.assertFalse(self.prepare_remote(name="laptop")["ok"])
        self.assertTrue(self.prepare_remote()["ok"])
        self.assertFalse(self.prepare_remote("b2", {"account": "0012345", "key": "k"})["ok"])

    def test_encrypted_mount(self):
        self.assertTrue(self.prepare_remote("dropbox", {}, name="dbx", token=TOKEN)["ok"])
        backups = os.path.join(self.mnt, "backups")
        section = c.crypt_section("dbx", backups)
        mount = {"dir": backups, "remote": "/Archive/backups", "read_only": True,
                 "crypt": "standard"}
        res = self.apply([mount], name="dbx")                        # no password yet
        self.assertFalse(res["ok"])
        self.assertIn("give its password", res["error"])
        res = self.apply([{**mount, "crypt_password": "pw", "crypt_salt": "salty"}], name="dbx")
        self.assertTrue(res["ok"], res)
        conf = read(self.paths.conf("dbx"))
        self.assertIn(f"[{section}]\ntype = crypt\nremote = dbx:/Archive/backups\n"
                      "filename_encryption = standard\ndirectory_name_encryption = true\n"
                      "password = obscured-pw\npassword2 = obscured-salty\n", conf)
        self.assertEqual(stat.S_IMODE(os.stat(self.paths.conf("dbx")).st_mode), 0o600)
        unit = read(self.unit_path(c.mount_unit(backups)))
        self.assertIn(f"What={section}:\n", unit)
        self.assertIn(",read_only", unit)
        self.assertEqual(c.read_mounts(self.paths, "dbx")[0][0].crypt, "standard")
        # Re-apply without the password keeps it; editing the connection keeps it too
        self.assertTrue(self.apply([mount], name="dbx")["ok"])
        self.assertTrue(self.prepare_remote("dropbox", {}, name="dbx")["ok"])
        self.assertIn("password = obscured-pw\n", read(self.paths.conf("dbx")))
        self.assertTrue(self.apply([mount], name="dbx")["ok"])
        # Contents only, then not encrypted any more: the crypt remote goes
        res = self.apply([{**mount, "crypt": "off", "crypt_password": "pw2"}], name="dbx")
        self.assertTrue(res["ok"], res)
        conf = read(self.paths.conf("dbx"))
        self.assertIn("filename_encryption = off\ndirectory_name_encryption = false\n", conf)
        self.assertNotIn("password2", conf)
        self.assertTrue(self.apply([{**mount, "crypt": ""}], name="dbx")["ok"])
        self.assertNotIn(section, read(self.paths.conf("dbx")))
        self.assertIn("token = {", read(self.paths.conf("dbx")))
        self.assertIn("What=dbx:/Archive/backups\n", read(self.unit_path(c.mount_unit(backups))))

    def test_encrypted_clone_copies_password(self):
        self.assertTrue(self.prepare_remote("dropbox", {}, name="dbx", token=TOKEN)["ok"])
        one, two = os.path.join(self.mnt, "b1"), os.path.join(self.mnt, "b2")
        first = {"dir": one, "remote": "/Archive/b1", "crypt": "standard", "read_only": True,
                 "crypt_password": "pw", "crypt_salt": "salty"}
        self.assertTrue(self.apply([first], name="dbx")["ok"])
        clone = {"dir": two, "remote": "/Archive/b2", "crypt": "standard", "read_only": True,
                 "crypt_copy_from": one}
        res = self.apply([{**first, "crypt_password": ""}, clone], name="dbx")
        self.assertTrue(res["ok"], res)
        conf = read(self.paths.conf("dbx"))
        self.assertIn(f"[{c.crypt_section('dbx', two)}]\ntype = crypt\nremote = dbx:/Archive/b2\n"
                      "filename_encryption = standard\ndirectory_name_encryption = true\n"
                      "password = obscured-pw\npassword2 = obscured-salty\n", conf)

    def test_hide_encrypted_folders(self):
        self.assertTrue(self.prepare_remote("dropbox", {}, name="dbx", token=TOKEN)["ok"])
        root, backups = os.path.join(self.mnt, "dbx"), os.path.join(self.mnt, "backups")
        enc = {"dir": backups, "remote": "/Archive/back[ups]", "crypt": "standard",
               "crypt_password": "pw"}
        res = self.apply([{"dir": root, "remote": "/", "hide_crypt": True}, enc], name="dbx")
        self.assertTrue(res["ok"], res)
        efile = os.path.join(self.paths.rclone_dir, c.crypt_section("dbx", root) + ".exclude")
        self.assertEqual(read(efile), "/Archive/back\\[ups\\]/\n/Archive/back\\[ups\\]/**\n")
        self.assertIn(f",exclude_from={efile}", read(self.unit_path(c.mount_unit(root))))
        mounts = c.read_mounts(self.paths, "dbx")[0]
        self.assertEqual([(m.dir, m.crypt, m.hide_crypt) for m in mounts],
                         [(root, "", True), (backups, "standard", False)])
        # Turned off: the rule file goes
        res = self.apply([{"dir": root, "remote": "/"}, {**enc, "crypt_password": ""}],
                         name="dbx")
        self.assertTrue(res["ok"], res)
        self.assertFalse(os.path.exists(efile))
        self.assertNotIn("exclude_from", read(self.unit_path(c.mount_unit(root))))

    def test_encrypted_refused_on_ssh(self):
        self.prepare()
        res = self.apply([{"dir": os.path.join(self.mnt, "x"), "remote": "/x",
                           "crypt": "standard", "crypt_password": "pw"}])
        self.assertFalse(res["ok"])
        self.assertIn("not SSH", res["error"])

    def test_test_command(self):
        self.assertTrue(self.prepare_remote()["ok"])
        scans = os.path.join(self.mnt, "scans")
        self.assertTrue(self.apply([{"dir": scans, "remote": "/scans"}], name="office-pc")["ok"])
        res = self.helper("test", "office-pc")
        self.assertTrue(res["ok"], res)
        self.assertTrue(res["works"])
        self.assertEqual(res["folders"], [{"dir": scans, "remote": "/scans", "ok": True,
                                           "error": ""}])
        res = self.helper("test", "office-pc", env=dict(self.env, SADDLEUP_RCLONE_EXIT="1"))
        self.assertFalse(res["works"])
        self.assertIsNone(res["folders"][0]["ok"])


class AdoptLegacyTests(HelperTestCase):
    """The NAS installer's old layout: shared rclone.conf, id_ed25519_nas, known_hosts."""

    def setUp(self):
        super().setUp()
        d = self.paths.rclone_dir
        os.makedirs(d)
        os.chmod(d, 0o700)
        self.camera = os.path.join(self.mnt, "camera")
        self.movies = os.path.join(self.mnt, "movies1")
        with open(os.path.join(d, "rclone.conf"), "w") as f:
            f.write(f"""[fileserver]
type = sftp
host = 192.168.1.10
port = 22
user = alex
key_file = {d}/id_ed25519_nas
known_hosts_file = {d}/known_hosts
shell_type = unix
disable_hashcheck = true
""")
        for name, text in (("id_ed25519_nas", "PRIVATE\n"),
                           ("id_ed25519_nas.pub", "ssh-ed25519 AAAA rclone@desktop\n"),
                           ("known_hosts", HOST_KEY.replace("192.168.1.20", "192.168.1.10") + "\n")):
            with open(os.path.join(d, name), "w") as f:
                f.write(text)
        opts = (f"rw,_netdev,allow_other,args2env,syslog,uid=1000,gid=1000,umask=022,"
                f"config={d}/rclone.conf,cache_dir={self.root}/var/cache/rclone,"
                "vfs_cache_mode=full,dir_cache_time=5m")
        for mdir, remote in ((self.camera, "/mnt/data/camera"), (self.movies, "/mnt/media/movies1")):
            with open(self.unit_path(c.mount_unit(mdir)), "w") as f:
                f.write(f"[Mount]\nWhat=fileserver:{remote}\nWhere={mdir}\nType=rclone\n"
                        f"Options={opts}\n")
            open(self.unit_path(c.automount_unit(mdir)), "w").close()
        with open(os.path.join(self.paths.dispatch_dir, "99-rclone-automount"), "w") as f:
            f.write("#!/bin/bash\n")

    def test_detects_from_units(self):
        found = c.legacy_remotes(self.paths)
        self.assertEqual(list(found), ["fileserver"])
        self.assertEqual({m.dir for m in found["fileserver"]}, {self.camera, self.movies})
        self.assertEqual(found["fileserver"][0].refresh, "5m")

    def test_adopt(self):
        res = self.helper("adopt-legacy")
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["adopted"], ["fileserver"])
        self.assertEqual(res["mounts"], 2)
        d = self.paths.rclone_dir
        self.assertEqual(read(self.paths.key("fileserver")), "PRIVATE\n")
        self.assertEqual(stat.S_IMODE(os.stat(self.paths.key("fileserver")).st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(os.stat(d).st_mode), 0o755)
        self.assertIn(f"key_file = {self.paths.key('fileserver')}", read(self.paths.conf("fileserver")))
        for gone in ("rclone.conf", "id_ed25519_nas", "id_ed25519_nas.pub", "known_hosts"):
            self.assertFalse(os.path.exists(os.path.join(d, gone)), gone)
        self.assertFalse(os.path.exists(os.path.join(self.paths.dispatch_dir,
                                                     "99-rclone-automount")))
        unit = read(self.unit_path(c.mount_unit(self.camera)))
        self.assertIn(f"config={self.paths.conf('fileserver')}", unit)
        self.assertIn("dir_cache_time=5m", unit)
        conn = c.read_connection(self.paths, "fileserver")
        self.assertFalse(conn.imported)
        self.assertEqual({m.dir for m in conn.mounts}, {self.camera, self.movies})
        self.assertEqual(c.legacy_remotes(self.paths), {})
        self.assertFalse(self.helper("adopt-legacy")["ok"])     # nothing left to move


if __name__ == "__main__":
    unittest.main()


SCRIPT_OPTS = ("_netdev,noatime,vers=4.2,hard,timeo=600,retrans=2,proto=tcp6,nconnect=8,"
               "rsize=131072,wsize=131072,x-systemd.automount,x-systemd.mount-timeout=10,"
               "x-systemd.idle-timeout=0")


class DebianTests(HelperTestCase):
    def ensure(self, version, which=("rclone", "fusermount3"), data=b"deb", arch="amd64"):
        """Run ensure-deps with this Debian rclone version ("" for none): (commands, result)."""
        cmds = []

        def run(cmd, **_kw):
            cmds.append(" ".join(cmd))
            out, code = "", 0
            if cmd[0] == "dpkg-query":
                out, code = (f"ii {version}", 0) if version else ("", 1)
            elif cmd[:2] == ["dpkg", "--compare-versions"]:
                code = 0 if [int(n) for n in cmd[2].split("+")[0].split(".")] < \
                    [int(n) for n in cmd[4].split(".")] else 1
            elif cmd[:2] == ["dpkg", "--print-architecture"]:
                out = arch + "\n"
            return subprocess.CompletedProcess(cmd, code, out, "")

        os.makedirs(os.path.join(self.root, "etc"), exist_ok=True)
        open(os.path.join(self.root, "etc/debian_version"), "w").close()
        open(self.paths.mount_helper, "w").close()
        self.urls = []
        with unittest.mock.patch.dict(os.environ, {"SADDLEUP_ROOT": self.root}), \
                unittest.mock.patch.object(h, "run", run), \
                unittest.mock.patch.object(h.shutil, "which",
                                           lambda n: "/usr/bin/" + n if n in which else None), \
                unittest.mock.patch.object(h, "download",
                                           lambda u: self.urls.append(u) or data), \
                unittest.mock.patch.dict(h.RCLONE_DEB_SHA256,
                                         {"amd64": hashlib.sha256(b"deb").hexdigest()}):
            return cmds, h.cmd_ensure_deps()

    def test_replaces_debians_rclone(self):
        cmds, res = self.ensure("1.60.1+dfsg-4ubuntu3.2")
        self.assertEqual(res["installed"], ["rclone"])
        self.assertEqual(self.urls, ["https://downloads.rclone.org/v1.76.1/"
                                     "rclone-v1.76.1-linux-amd64.deb"])
        self.assertTrue(cmds[-1].startswith("dpkg -i "), cmds)

    def test_installs_rclone_and_fuse(self):
        cmds, res = self.ensure("", which=())
        self.assertEqual(res["installed"], ["fuse3", "rclone"])
        self.assertIn("env DEBIAN_FRONTEND=noninteractive apt-get install -y fuse3", cmds)

    def test_keeps_a_good_rclone(self):
        for version in ("1.76.1", "1.68.0", "1.77.0+dfsg-1", ""):       # "": not a package
            _cmds, res = self.ensure(version)
            self.assertEqual((res["installed"], self.urls), ([], []), version)

    def test_refuses_a_package_with_the_wrong_checksum(self):
        with self.assertRaisesRegex(h.HelperError, "checksum"):
            self.ensure("1.60.1+dfsg-4", data=b"something else")
        with self.assertRaisesRegex(h.HelperError, "riscv64"):
            self.ensure("1.60.1+dfsg-4", arch="riscv64")

    def test_nfs_package_name(self):
        with unittest.mock.patch.dict(os.environ, {"SADDLEUP_ROOT": self.root}):
            self.assertEqual(c.nfs_package(), "nfs-utils")
            open(os.path.join(self.root, "etc/debian_version"), "w").close()
            self.assertEqual(c.nfs_package(), "nfs-common")


class AppArmorTests(HelperTestCase):
    """Ubuntu's fusermount3 profile doesn't allow mounts in /var/mnt."""

    def setUp(self):
        super().setUp()
        os.makedirs(os.path.join(self.root, "etc/apparmor.d"))
        open(self.paths.fuse_profile, "w").close()
        stub = os.path.join(self.stubs, "apparmor_parser")
        with open(stub, "w") as f:
            f.write('#!/bin/bash\necho "apparmor_parser $*" >> "$SADDLEUP_ROOT/calls.log"\n'
                    'exit "${SADDLEUP_AA_EXIT:-0}"\n')
        os.chmod(stub, 0o755)
        self.prepare()
        self.dirs = [os.path.join(self.mnt, d) for d in ("music", "video")]

    def mounts(self, *dirs):
        return [{"dir": d, "remote": "/srv/" + os.path.basename(d)} for d in dirs]

    def test_allows_exactly_our_folders_before_mounting(self):
        self.assertTrue(self.apply(self.mounts(*self.dirs))["ok"])
        text = read(self.paths.fuse_local)
        for d in self.dirs:
            self.assertIn(f' -> "{os.path.realpath(d)}/",', text)
            self.assertIn(f'umount "{os.path.realpath(d)}/",', text)
        calls = self.calls()
        self.assertLess(calls.index("apparmor_parser -r"), calls.index("systemctl restart"))

    def test_follows_changes_and_keeps_other_rules(self):
        os.makedirs(os.path.dirname(self.paths.fuse_local))
        with open(self.paths.fuse_local, "w") as f:
            f.write("umount /mine/,")
        self.assertTrue(self.apply(self.mounts(*self.dirs))["ok"])
        self.assertTrue(self.apply(self.mounts(self.dirs[0]))["ok"])
        text = read(self.paths.fuse_local)
        self.assertIn("umount /mine/,", text)
        self.assertIn("/music/", text)
        self.assertNotIn("/video/", text)
        self.assertEqual(text.count("BEGIN Saddle Up"), 1)
        before = self.calls().count("apparmor_parser")
        self.assertTrue(self.apply(self.mounts(self.dirs[0]))["ok"])
        self.assertEqual(self.calls().count("apparmor_parser"), before)    # unchanged
        self.assertTrue(self.helper("remove-connection", "laptop", data={})["ok"])
        self.assertEqual(read(self.paths.fuse_local), "umount /mine/,\n")

    def test_puts_back_the_old_rules_when_they_do_not_load(self):
        self.assertTrue(self.apply(self.mounts(*self.dirs),
                                   env=dict(self.env, SADDLEUP_AA_EXIT="1"))["ok"])
        self.assertFalse(os.path.exists(self.paths.fuse_local))
        self.assertTrue(self.helper("fix-permissions")["ok"])      # what an update runs
        self.assertIn("/music/", read(self.paths.fuse_local))

    def test_leaves_systems_without_the_profile_alone(self):
        os.remove(self.paths.fuse_profile)
        self.assertTrue(self.apply(self.mounts(*self.dirs))["ok"])
        self.assertFalse(os.path.exists(self.paths.fuse_local))
        self.assertNotIn("apparmor_parser", self.calls())


class SmbIdleTests(HelperTestCase):
    def test_idle_connections_are_dropped_before_the_timeout(self):
        """rclone reuses idle SMB connections unchecked: with its default of keeping them a
        minute and a 30 s timeout, opening a folder after a pause failed."""
        d = os.path.join(self.mnt, "music")
        self.helper("prepare-remote", data={
            "name": "nas", "kind": "smb",
            "values": {"host": "192.168.1.50", "user": "alex", "pass": "hunter2"}})
        self.assertTrue(self.apply([{"dir": d, "remote": "/music"}], name="nas")["ok"])
        unit = read(self.unit_path(c.mount_unit(d)))
        self.assertIn("timeout=2m,", unit)
        self.assertIn("smb_idle_timeout=10s", unit)
        self.prepare()
        home = os.path.join(self.mnt, "laptop")
        self.assertTrue(self.apply([{"dir": home, "remote": "/home/alex"}])["ok"])
        unit = read(self.unit_path(c.mount_unit(home)))
        self.assertIn("timeout=30s,", unit)
        self.assertNotIn("smb_idle_timeout", unit)


class NfsTests(HelperTestCase):
    """NFS connections: plain Type=nfs units (no rclone), and moving in the units an
    NFS install script wrote. ::1 stands in for the NAS (IPv6, nothing on 2049)."""

    def prepare_nfs(self, name="nas", options=""):
        res = self.helper("prepare-remote", data={
            "name": name, "kind": "nfs", "values": {"host": "[::1]", "options": options}})
        self.assertTrue(res["ok"], res)
        return res

    def script_units(self, share, pool, read_only=False):
        where = os.path.join(self.mnt, share)
        os.makedirs(where, exist_ok=True)
        opts = SCRIPT_OPTS + (",ro" if read_only else "")
        with open(self.unit_path(c.mount_unit(where)), "w") as f:
            f.write(f"[Unit]\nDescription=NFS Mount for {share} ({pool})\n\n[Mount]\n"
                    f"What=[::1]:{pool}/{share}\nWhere={where}\nType=nfs\nOptions={opts}\n")
        with open(self.unit_path(c.automount_unit(where)), "w") as f:
            f.write(f"[Unit]\nDescription=Automount for NFS {share}\n\n[Automount]\n"
                    f"Where={where}\nTimeoutIdleSec=0\n")
        return where

    def test_prepare_and_apply(self):
        res = self.prepare_nfs()
        self.assertFalse(res["signed_in"])                 # nothing on ::1 port 2049
        info = read(self.paths.info("nas"))
        self.assertIn("kind = nfs\nhost = ::1\noptions = " + c.NFS_DEFAULT_OPTS, info)
        self.assertNotIn("[nas]", read(self.paths.conf("nas")))     # no rclone remote
        open(self.paths.ostree_flag, "w").close()        # plain units even on Atomic
        cam = os.path.join(self.mnt, "camera")
        res = self.apply([{"dir": cam, "remote": "/mnt/data/camera", "read_only": True}],
                         name="nas")
        self.assertTrue(res["ok"], res)
        unit = read(self.unit_path(c.mount_unit(cam)))
        self.assertIn(f"Description={c.NFS_UNIT_MARK}: nas /mnt/data/camera\n", unit)
        self.assertIn("What=[::1]:/mnt/data/camera\nWhere=" + cam + "\nType=nfs\n", unit)
        self.assertIn(f"Options=_netdev,{c.NFS_DEFAULT_OPTS},proto=tcp6,ro\n", unit)
        self.assertIn("TimeoutIdleSec=0\n", read(self.unit_path(c.automount_unit(cam))))
        self.assertFalse(os.path.exists(self.unit_path(c.service_unit(cam))))
        disp = read(self.paths.dispatcher("nas"))
        self.assertIn("HOST=::1\nPORT=2049\n", disp)
        self.assertIn("FSTYPES='nfs4?'\n", disp)
        self.assertEqual(c.read_connection(self.paths, "nas").kind, "nfs")
        self.assertEqual(c.legacy_nfs(self.paths), {})              # ours, not outside

    def test_server_watcher(self):
        """NFS connections get a service that notices a server that was shut down."""
        self.prepare_nfs()
        cam = os.path.join(self.mnt, "camera")
        self.assertTrue(self.apply([{"dir": cam, "remote": "/x"}], name="nas")["ok"])
        unit = self.unit_path(c.watch_unit("nas", "nfs"))
        script = self.paths.dispatcher("nas")
        self.assertIn(f"ExecStart=/bin/bash {script} watch\n", read(unit))
        self.assertIn("systemctl enable saddle-up-nfs-nas.service", self.calls())
        self.assertIn("systemctl restart saddle-up-nfs-nas.service", self.calls())
        self.assertTrue(self.helper("rename", data={"old": "nas", "new": "box"})["ok"])
        self.assertFalse(os.path.exists(unit))
        self.assertTrue(os.path.exists(self.unit_path(c.watch_unit("box", "nfs"))))
        self.assertTrue(self.helper("remove-connection", "box")["ok"])
        self.assertFalse(os.path.exists(self.unit_path(c.watch_unit("box", "nfs"))))
        self.assertIn("systemctl disable --now saddle-up-nfs-box.service", self.calls())

    def test_watch_loop(self):
        """The loop itself, with stand-in tools: lets go only after three misses, frees the
        folder before asking systemd, and mounts again when the server answers."""
        self.prepare_nfs()
        self.run_watch_loop("nas", "nfs", "nfs4")

    def test_watch_loop_ssh(self):
        """SSH servers are pinged; one that ignores pings gets a login, not a bare
        connection, and only while it's mounted."""
        self.prepare("box")
        log, flag = self.run_watch_loop("box", "sftp", "fuse.rclone")
        flag("no-ping")
        flag("mounted")
        self.wait_for(lambda: "login" in log(), log)
        done = log().count("connect")
        self.wait_for(lambda: log().count("login") > 3, log)
        self.assertEqual(log().count("connect"), done)
        flag("mounted", False)
        time.sleep(0.3)
        logins = log().count("login")
        time.sleep(0.5)
        self.assertEqual(log().count("login"), logins)      # not in use: left alone

    def wait_for(self, check, log):
        end = time.time() + 10
        while not check():
            self.assertLess(time.time(), end, log())
            time.sleep(0.05)

    def run_watch_loop(self, name, kind, fstype):
        cam = os.path.join(self.mnt, "camera")
        res = self.apply([{"dir": cam, "remote": "/x", "startup": True}], name=name)
        self.assertTrue(res["ok"], res)
        su = os.path.join(self.root, "watch")
        os.makedirs(su)
        text = read(self.paths.dispatcher(name))
        off = f"/run/{c.watch_unit(name, kind)[:-len('.service')]}.off"
        for old, new in ((f"OFF={off}\n", f"OFF={su}/off\n"),
                         ("CHECK=5\n", "CHECK=0.1\n"),
                         ("/proc/self/mounts", f"{su}/mounts"),
                         ('timeout 3 bash -c "</dev/tcp/$HOST/$PORT" 2>/dev/null',
                          f'echo connect >> {su}/log; [ -e {su}/up ]')):
            self.assertIn(old, text)
            text = text.replace(old, new)
        text = text.replace("pause=60", "pause=0.1")
        with open(os.path.join(su, "script"), "w") as f:
            f.write(text)

        def flag(what, on=True):
            if what == "mounted":
                with open(os.path.join(su, "mounts"), "w") as f:
                    f.write(f"systemd-1 {cam} autofs rw 0 0\n"
                            + f"x:/x {cam} {fstype} rw 0 0\n" * on)
            elif on:
                open(os.path.join(su, what), "w").close()
            else:
                os.remove(os.path.join(su, what))

        def log():
            return read(os.path.join(su, "log"))
        for tool, body in (
                ("umount", f'echo "umount $*" >> {su}/log; : > {su}/mounts; exec sleep 5'),
                ("ping", f"echo ping >> {su}/log; [ -e {su}/up ] && [ ! -e {su}/no-ping ]"),
                ("rclone", f"echo login >> {su}/log; [ -e {su}/up ] && exit 3; exit 1"),
                ("systemctl", f'echo "systemctl $*" >> {su}/log')):
            with open(os.path.join(self.stubs, tool), "w") as f:
                f.write(f"#!/bin/bash\n{body}\n")
            os.chmod(f.name, 0o755)
        for what in ("up", "mounted", "log"):
            flag(what)
        env = dict(os.environ, PATH=self.stubs + ":" + os.environ["PATH"])
        proc = subprocess.Popen(["bash", os.path.join(su, "script"), "watch"], env=env,
                                start_new_session=True, stdout=subprocess.DEVNULL)

        def stop():
            os.killpg(proc.pid, signal.SIGKILL)
            proc.wait()
        self.addCleanup(stop)

        look = "connect" if kind == "nfs" else "ping"
        self.wait_for(lambda: log().count(look) > 4, log)
        self.assertEqual(set(log().split()), {look})        # server's there: hands off
        flag("up", False)
        self.wait_for(lambda: "systemctl reset-failed" in log(), log)   # not umount's 5 s
        got = [ln for ln in log().splitlines() if ln not in ("connect", "ping", "login")]
        self.assertEqual(got[:3], [f"umount -c -f -l {cam}",
                                   f"systemctl stop {c.automount_unit(cam)}",
                                   f"systemctl stop {c.mount_unit(cam)}"])
        flag("up")
        self.wait_for(lambda: f"systemctl start --no-block {c.mount_unit(cam)}" in log(), log)
        self.assertFalse(os.path.exists(os.path.join(su, "off")))
        return log, flag

    def test_mount_at_startup(self):
        """NFS mounts can be mounted at startup too (on Atomic as well): the network
        script starts their mount units; the others wait to be opened."""
        self.prepare_nfs()
        open(self.paths.ostree_flag, "w").close()
        cam, tv = os.path.join(self.mnt, "camera"), os.path.join(self.mnt, "tv")
        res = self.apply([{"dir": cam, "remote": "/mnt/data/camera", "startup": True},
                          {"dir": tv, "remote": "/mnt/data/tv"}], name="nas")
        self.assertTrue(res["ok"], res)
        self.assertEqual([m["startup"] for m in res["mounts"]], [True, False])
        disp = read(self.paths.dispatcher("nas"))
        self.assertIn(f"MOUNT_UNITS=({shlex.quote(c.mount_unit(cam))})\n", disp)
        self.assertEqual(c.has_startup("service", "nfs"), True)
        self.assertEqual(c.has_startup("service", "sftp"), False)
        # All of them at once, as the connection's right-click menu does
        mounts = c.set_startup(c.read_connection(self.paths, "nas").mounts, True)
        self.assertTrue(self.apply([m.to_dict() for m in mounts], name="nas")["ok"])
        units = " ".join(shlex.quote(c.mount_unit(d)) for d in (cam, tv))
        self.assertIn(f"MOUNT_UNITS=({units})\n", read(self.paths.dispatcher("nas")))

    def test_refuses_encryption_and_bad_options(self):
        self.prepare_nfs()
        res = self.apply([{"dir": os.path.join(self.mnt, "x"), "remote": "/x",
                           "crypt": "standard", "crypt_password": "pw"}], name="nas")
        self.assertFalse(res["ok"])
        self.assertIn("NFS", res["error"])
        res = self.helper("prepare-remote", data={
            "name": "bad", "kind": "nfs", "values": {"host": "::1", "options": "vers=4;rm"}})
        self.assertFalse(res["ok"])
        self.assertIn("NFS options", res["error"])

    def test_options_cleaned(self):
        self.assertEqual(c.clean_nfs_options(SCRIPT_OPTS + ",ro"),
                         "noatime,vers=4.2,hard,timeo=600,retrans=2,proto=tcp6,nconnect=8,"
                         "rsize=131072,wsize=131072")

    def test_adopt_script_units(self):
        cam = self.script_units("camera", "/mnt/data")
        tv = self.script_units("tv", "/mnt/media", read_only=True)
        old_disp = os.path.join(self.paths.dispatch_dir, "99-nfs-automount")
        with open(old_disp, "w") as f:
            f.write("#!/usr/bin/env bash\n")
        found = c.legacy_nfs(self.paths)
        self.assertEqual(list(found), ["::1"])
        self.assertEqual(sorted((m.dir, m.remote, m.read_only) for m in found["::1"]["mounts"]),
                         [(cam, "/mnt/data/camera", False), (tv, "/mnt/media/tv", True)])
        res = self.helper("adopt-nfs", data={"host": "::1", "name": "nas"})
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["mounts"], 2)
        self.assertTrue(res["dropped_dispatcher"])
        self.assertFalse(os.path.exists(old_disp))
        conn = c.read_connection(self.paths, "nas")
        self.assertEqual(conn.details["options"], c.clean_nfs_options(SCRIPT_OPTS))
        self.assertEqual(sorted(m.dir for m in conn.mounts), sorted([cam, tv]))
        self.assertIn(c.NFS_UNIT_MARK, read(self.unit_path(c.mount_unit(cam))))
        self.assertIn(",ro\n", read(self.unit_path(c.mount_unit(tv))))
        self.assertIn(f"systemctl disable {c.mount_unit(cam)}", self.calls())
        self.assertEqual(c.legacy_nfs(self.paths), {})
        # Nothing left to move
        res = self.helper("adopt-nfs", data={"host": "::1", "name": "nas2"})
        self.assertFalse(res["ok"])

    def test_adopt_refuses_existing_name_and_keeps_dispatcher_while_used(self):
        self.prepare_nfs("nas")
        self.script_units("camera", "/mnt/data")
        res = self.helper("adopt-nfs", data={"host": "::1", "name": "nas"})
        self.assertFalse(res["ok"])
        self.assertIn("already a connection", res["error"])


class RenameTests(HelperTestCase):
    def rename(self, old, new):
        return self.helper("rename", data={"old": old, "new": new})

    def test_ssh(self):
        self.prepare("laptop")
        home = os.path.join(self.mnt, "laptop")
        self.assertTrue(self.apply([{"dir": home, "remote": "/home/alex"}])["ok"])
        pub = read(self.paths.key("laptop") + ".pub")
        res = self.rename("laptop", "devbox")
        self.assertTrue(res["ok"], res)
        self.assertEqual([m["dir"] for m in res["mounts"]], [home])
        for gone in (self.paths.conf("laptop"), self.paths.key("laptop"),
                     self.paths.known_hosts("laptop"), self.paths.mounts_file("laptop"),
                     self.paths.dispatcher("laptop")):
            self.assertFalse(os.path.exists(gone), gone)
        conf = read(self.paths.conf("devbox"))
        self.assertIn("[devbox]\ntype = sftp\n", conf)
        self.assertIn(f"key_file = {self.paths.key('devbox')}\n", conf)
        self.assertIn(f"known_hosts_file = {self.paths.known_hosts('devbox')}\n", conf)
        self.assertEqual(read(self.paths.key("devbox") + ".pub"), pub)   # same key
        self.assertEqual(stat.S_IMODE(os.stat(self.paths.key("devbox")).st_mode), 0o600)
        unit = read(self.unit_path(c.mount_unit(home)))
        self.assertIn("What=devbox:/home/alex\n", unit)
        self.assertIn(f"config={self.paths.conf('devbox')}", unit)
        self.assertTrue(os.path.exists(self.paths.dispatcher("devbox")))
        self.assertEqual([x.name for x in c.read_all(self.paths)], ["devbox"])

    def test_refuses_taken_or_missing(self):
        self.prepare("laptop")
        self.prepare("other")
        self.assertIn("already", self.rename("laptop", "other")["error"])
        self.assertIn("no connection", self.rename("nope", "x")["error"])
        self.assertFalse(self.rename("laptop", "Bad Name")["ok"])

    def test_encrypted_mount_keeps_password(self):
        self.assertTrue(self.helper("prepare-remote", data={
            "name": "dbx", "kind": "dropbox", "values": {}, "token": TOKEN})["ok"])
        enc = os.path.join(self.mnt, "backups")
        self.assertTrue(self.apply([{"dir": enc, "remote": "/Archive/backups",
                                     "crypt": "standard", "crypt_password": "pw"}],
                                   name="dbx")["ok"])
        res = self.rename("dbx", "box")
        self.assertTrue(res["ok"], res)
        conf = read(self.paths.conf("box"))
        section = c.crypt_section("box", enc)
        self.assertIn(f"[{section}]\ntype = crypt\nremote = box:/Archive/backups\n", conf)
        self.assertIn("password = obscured-pw\n", conf)
        self.assertNotIn("dbx", conf)
        self.assertEqual(stat.S_IMODE(os.stat(self.paths.conf("box")).st_mode), 0o600)
        self.assertIn(f"What={section}:\n", read(self.unit_path(c.mount_unit(enc))))
        self.assertEqual(c.info_kind(self.paths, "box"), "dropbox")

    def test_nfs(self):
        self.assertTrue(self.helper("prepare-remote", data={
            "name": "nfs", "kind": "nfs", "values": {"host": "::1"}})["ok"])
        cam = os.path.join(self.mnt, "camera")
        self.assertTrue(self.apply([{"dir": cam, "remote": "/mnt/data/camera"}],
                                   name="nfs")["ok"])
        res = self.rename("nfs", "nas")
        self.assertTrue(res["ok"], res)
        self.assertIn(f"Description={c.NFS_UNIT_MARK}: nas /mnt/data/camera",
                      read(self.unit_path(c.mount_unit(cam))))
        self.assertEqual(c.read_connection(self.paths, "nas").host, "::1")
        self.assertTrue(os.path.exists(self.paths.dispatcher("nas")))
        self.assertFalse(os.path.exists(self.paths.dispatcher("nfs")))


class NfsOptionListTests(unittest.TestCase):
    def test_defaults_come_from_the_list(self):
        ticked = {o.key: (o.default or True) for o in c.NFS_OPTION_SPECS if o.on}
        self.assertEqual(c.build_nfs_options(ticked), c.NFS_DEFAULT_OPTS)

    def test_round_trip_keeps_unknown_options(self):
        known, extra = c.parse_nfs_options(SCRIPT_OPTS + ",fsc,actimeo=5,soft")
        self.assertEqual(known["mode"], "soft")          # the last of hard/soft wins
        self.assertEqual(known["actimeo"], "5")
        self.assertTrue(known["noatime"])
        self.assertEqual(extra, ["fsc"])
        self.assertEqual(c.parse_nfs_options(c.build_nfs_options(known, extra)),
                         (known, extra))

    def test_every_setting_explained(self):
        for o in c.NFS_OPTION_SPECS:
            self.assertTrue(o.help, o.key)
        for kind in ["sftp", "drive", "mount", *c.STORAGE_TYPES]:
            self.assertTrue(all(text for _name, text in c.form_help(kind)), kind)
            self.assertTrue(c.form_help(kind), kind)
