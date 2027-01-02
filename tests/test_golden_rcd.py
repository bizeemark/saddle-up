"""Golden test and unit tests for the rc.d mount system (FreeBSD), run on any computer.

SADDLEUP_PLATFORM=freebsd (honoured only with SADDLEUP_ROOT) makes the real helper pick
the rc.d mount system; stub service, mount and umount commands stand in for FreeBSD's.
Each step records the rc.d scripts and logs it leaves, the commands it ran and its JSON
answer, which must match tests/golden/rcd.json byte for byte.

After an intended change to the rc.d output, regenerate the file and review the diff:

    SADDLEUP_GOLDEN_UPDATE=1 python3 -m unittest tests.test_golden_rcd
"""

import json
import os
import re
import subprocess
import sys
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

from test_golden_systemd import GoldenSystemd  # noqa: E402
from test_helper import HelperTestCase, read  # noqa: E402

from saddleup import common as c  # noqa: E402
from saddleup import rcd_mounts, sysutil  # noqa: E402
from saddleup.common import Mount, Paths  # noqa: E402

GOLDEN = os.path.join(HERE, "golden", "rcd.json")

FREEBSD_STUBS = {
    "service": '#!/bin/bash\necho "service $*" >> "$SADDLEUP_ROOT/calls.log"\n',
    # FreeBSD's plain `mount`, for the folders in $SADDLEUP_MOUNTED (-p and -v can hang)
    "mount": ('#!/bin/bash\n[ $# = 0 ] || exit 1\n'
              'while IFS= read -r d; do [ -n "$d" ] && '
              'printf "aivm:/x on %s (fusefs.rclone, nosuid)\\n" "$d"; '
              'done <<< "$SADDLEUP_MOUNTED"\nexit 0\n'),
    "umount": ('#!/bin/bash\necho "umount $*" >> "$SADDLEUP_ROOT/calls.log"\n'
               'exit "${SADDLEUP_UMOUNT_EXIT:-0}"\n'),
}


class RcdTestCase(HelperTestCase):
    def setUp(self):
        super().setUp()
        for name, text in FREEBSD_STUBS.items():
            path = os.path.join(self.stubs, name)
            with open(path, "w") as f:
                f.write(text)
            os.chmod(path, 0o755)
        for d in ("usr/local/etc/rc.d", "var/log", "var/run"):
            os.makedirs(os.path.join(self.root, d), exist_ok=True)
        self.env["SADDLEUP_PLATFORM"] = "freebsd"

    def script(self, mount_dir):
        return os.path.join(self.paths.rc_dir, rcd_mounts.service_name(mount_dir))


class DisableTests(RcdTestCase):
    def test_disable_keeps_encryption(self):
        """No rc.d script, so nothing at startup; the saved password still works after."""
        vault = os.path.join(self.mnt, "vault")
        self.helper("prepare-remote", data={
            "name": "office-pc", "kind": "smb",
            "values": {"host": "192.168.1.50", "user": "alex", "pass": "hunter2"}})
        row = {"dir": vault, "remote": "/vault", "crypt": "standard"}
        self.assertTrue(self.apply([dict(row, crypt_password="pw", crypt_salt="salt")],
                                   name="office-pc")["ok"])
        script, conf = read(self.script(vault)), read(self.paths.conf("office-pc"))
        res = self.apply([dict(row, disabled=True)], name="office-pc")
        self.assertTrue(res["ok"], res)
        self.assertFalse(os.path.exists(self.script(vault)))
        self.assertEqual(os.listdir(vault), [])
        self.assertEqual(read(self.paths.conf("office-pc")), conf)
        self.assertTrue(self.apply([row], name="office-pc")["ok"])
        self.assertEqual(read(self.script(vault)), script)


class GoldenRcd(RcdTestCase):
    maxDiff = None
    normalize_tree = GoldenSystemd.normalize_tree

    def normalize(self, text):
        root_slug = re.sub(r"[^A-Za-z0-9]+", "_", self.root).strip("_")
        text = text.replace(root_slug, "<ROOT-SLUG>")
        text = GoldenSystemd.normalize(self, text)
        return re.sub(r"(saddleup_[\w<>-]*?)_[0-9a-f]{8}(?![0-9A-Za-z])", r"\1_<HASH>", text)

    def snapshot(self, step, result):
        files = {}
        for folder in (self.paths.rc_dir, self.paths.log_dir):
            if not os.path.isdir(folder):
                continue
            for entry in sorted(os.listdir(folder)):
                path = os.path.join(folder, entry)
                if os.path.isfile(path):
                    files[self.normalize(path)] = self.normalize(read(path))
        calls = self.calls()
        new_calls = calls[self._seen_calls:]
        self._seen_calls = len(calls)
        answer = {k: v for k, v in result.items() if k not in ("pubkey",)}
        self.steps.append({
            "step": step,
            "result": self.normalize_tree(answer),
            "calls": [self.normalize(line) for line in new_calls.splitlines()
                      if not line.startswith(("ssh ", "rclone "))],
            "files": files,
        })

    def run_scenarios(self):
        out = {}
        mnt = self.mnt
        # 1) SSH connection: services, edit, logs, rename, remove
        self.steps, self._seen_calls = [], len(self.calls())
        self.snapshot("prepare", self.prepare())
        home, notes = os.path.join(mnt, "laptop"), os.path.join(mnt, "my-notes")
        self.snapshot("apply two", self.apply([
            {"dir": home, "remote": "/home/alex", "refresh": "10s"},
            {"dir": notes, "remote": "/home/alex/notes", "read_only": True}]))
        self.snapshot("apply edit and drop one", self.apply([
            {"dir": home, "remote": "/home/alex", "refresh": "1m", "cache": "2G"}]))
        self.snapshot("logs", self.helper("logs", "laptop", home))
        self.snapshot("rename", self.helper("rename", data={"old": "laptop", "new": "devbox"}))
        self.snapshot("remove", self.helper("remove-connection", "devbox"))
        out["ssh"] = self.steps

        # 2) SMB through rclone, with an encrypted folder
        self.steps, self._seen_calls = [], len(self.calls())
        self.snapshot("prepare smb", self.helper("prepare-remote", data={
            "name": "office-pc", "kind": "smb",
            "values": {"host": "192.168.1.50", "user": "alex", "pass": "hunter2"}}))
        self.snapshot("apply smb", self.helper("apply", data={"name": "office-pc", "mounts": [
            {"dir": os.path.join(mnt, "share"), "remote": "/share"},
            {"dir": os.path.join(mnt, "vault"), "remote": "/vault", "crypt": "standard",
             "crypt_password": "pw", "crypt_salt": "salt"}]}))
        self.snapshot("remove smb", self.helper("remove-connection", "office-pc"))
        out["smb"] = self.steps

        # 3) A mount in use: it keeps running with its old settings
        self.steps, self._seen_calls = [], len(self.calls())
        self.snapshot("prepare", self.prepare("server"))
        srv = os.path.join(mnt, "server")
        self.snapshot("apply", self.apply([{"dir": srv, "remote": "/srv"}], name="server"))
        busy_env = dict(self.env, SADDLEUP_MOUNTED=srv, SADDLEUP_UMOUNT_EXIT="1")
        self.snapshot("apply while busy", self.apply(
            [{"dir": srv, "remote": "/srv", "refresh": "5m"}], name="server", env=busy_env))
        self.snapshot("remove", self.helper("remove-connection", "server"))
        out["busy"] = self.steps

        # 4) NFS: a service that watches the server and runs mount_nfs
        self.steps, self._seen_calls = [], len(self.calls())
        self.snapshot("prepare nfs", self.helper("prepare-remote", data={
            "name": "nas", "kind": "nfs", "values": {"host": "[::1]", "options": ""}}))
        self.snapshot("apply nfs", self.helper("apply", data={"name": "nas", "mounts": [
            {"dir": os.path.join(mnt, "media"), "remote": "/mnt/pool/media",
             "read_only": True}]}))
        self.snapshot("remove nfs", self.helper("remove-connection", "nas"))
        out["nfs"] = self.steps
        return out

    def test_rcd_output_unchanged(self):
        got = self.run_scenarios()
        if os.environ.get("SADDLEUP_GOLDEN_UPDATE"):
            os.makedirs(os.path.dirname(GOLDEN), exist_ok=True)
            with open(GOLDEN, "w", encoding="utf-8") as f:
                json.dump(got, f, indent=1, sort_keys=True)
                f.write("\n")
            self.skipTest("golden file rewritten")
        with open(GOLDEN, encoding="utf-8") as f:
            want = json.load(f)
        for scenario in want:
            for w, g in zip(want[scenario], got[scenario]):
                self.assertEqual(g, w, f"{scenario} / {w['step']}")
            self.assertEqual(len(got[scenario]), len(want[scenario]), scenario)
        self.assertEqual(sorted(got), sorted(want))


class RcdBehaviour(RcdTestCase):
    def test_service_mode_and_nothing_systemd(self):
        res = self.prepare()
        self.assertEqual(res["mode"], "service")
        home = os.path.join(self.mnt, "laptop")
        res = self.apply([{"dir": home, "remote": "/home/alex"}])
        self.assertTrue(res["ok"], res)
        self.assertTrue(os.access(self.script(home), os.X_OK))
        self.assertEqual(os.listdir(self.paths.systemd_dir), [])
        self.assertEqual(os.listdir(self.paths.dispatch_dir), [])
        self.assertFalse(os.path.lexists(self.paths.mount_helper))
        self.assertNotIn("systemctl", self.calls())

    def test_script_is_valid_sh(self):
        self.prepare()
        # Local folders are plain characters; remote paths may hold anything
        odd = os.path.join(self.mnt, "odd+name@x")
        res = self.apply([{"dir": odd, "remote": "/home/alex/it's $HOME `x`"}])
        self.assertTrue(res["ok"], res)
        text = read(self.script(odd))
        out = subprocess.run(["sh", "-n", self.script(odd)], capture_output=True, text=True)
        self.assertEqual(out.returncode, 0, out.stderr)
        # command_args, evaluated the way rc.subr does, gives back the exact arguments
        line = next(x for x in text.splitlines() if x.startswith("command_args="))
        argv = subprocess.run(["sh", "-c", line + '; eval "set -- $command_args"; '
                               'printf "%s\\n" "$@"'], capture_output=True, text=True)
        args = argv.stdout.splitlines()
        self.assertEqual(args[-3:], ["/bin/sh", self.script(odd), "watch"])
        # and so does the line that runs rclone
        line = next(x for x in text.splitlines() if x.startswith("\texec "))
        argv = subprocess.run(["sh", "-c", "set -- " + line[6:] + '; printf "%s\\n" "$@"'],
                              capture_output=True, text=True)
        self.assertEqual(argv.stdout.splitlines()[1:4],
                         ["mount", "laptop:/home/alex/it's $HOME `x`", odd])

    def test_folder_taken_by_another_service(self):
        self.prepare()
        self.prepare("other")
        d = os.path.join(self.mnt, "shared")
        self.assertTrue(self.apply([{"dir": d, "remote": "/a"}])["ok"])
        res = self.apply([{"dir": d, "remote": "/b"}], name="other")
        self.assertFalse(res["ok"])
        self.assertIn("already used", res["error"])

    def test_ensure_deps_uses_pkg(self):
        env = dict(self.env, PATH=self.stubs + os.pathsep + "/usr/bin:/bin")
        rclone = os.path.join(self.stubs, "rclone")
        os.rename(rclone, rclone + ".off")
        with open(os.path.join(self.stubs, "pkg"), "w") as f:
            f.write('#!/bin/bash\necho "pkg $*" >> "$SADDLEUP_ROOT/calls.log"\n')
        os.chmod(os.path.join(self.stubs, "pkg"), 0o755)
        if subprocess.run(["sh", "-c", "PATH=/usr/bin:/bin command -v rclone"],
                          capture_output=True).returncode == 0:
            self.skipTest("a real rclone is installed")
        res = self.helper("ensure-deps", env=env)
        self.assertIn("pkg install -y rclone", self.calls())
        self.assertEqual(res.get("installed"), ["rclone"], res)


WATCH_STUBS = {
    # $SU/up: the server answers; $SU/mounted: it's mounted; $SU/busy: something's open
    "nc": '[ -e "$SU/up" ]',
    "mount": '[ $# = 0 ] || exit 1; [ -e "$SU/mounted" ] && '
             'echo "nas:/x on $(cat "$SU/mounted") (nfs)"; exit 0',
    "mount_nfs": 'echo "mount_nfs $*" >> "$SU/calls"; if [ -e "$SU/deny" ]; then '
                 'echo "mount_nfs: nmount: /x: Permission denied" >&2; exit 1; fi; '
                 'for last; do :; done; echo "$last" > "$SU/mounted"',
    "umount": 'echo "umount $*" >> "$SU/calls"; case "$1" in -N) [ ! -e "$SU/up" ] ;; '
              '-f) : ;; *) [ ! -e "$SU/busy" ] ;; esac || exit 1; rm -f "$SU/mounted"',
}


class NfsWatchTests(unittest.TestCase):
    """The NFS service's own shell code, run for real with stand-in tools."""

    def setUp(self):
        import tempfile
        tmp = tempfile.TemporaryDirectory(prefix="saddle-up-watch-")
        self.addCleanup(tmp.cleanup)
        self.su = tmp.name
        self.dir = os.path.join(self.su, "mnt", "media")
        bin_dir = os.path.join(self.su, "bin")
        os.makedirs(bin_dir)
        for name, body in WATCH_STUBS.items():
            with open(os.path.join(bin_dir, name), "w") as f:
                f.write("#!/bin/sh\n" + body + "\n")
            os.chmod(os.path.join(bin_dir, name), 0o755)
        # rc.subr stand-in: `x stop` runs the script's stop_postcmd
        with open(os.path.join(self.su, "rc.subr"), "w") as f:
            f.write('load_rc_config() { :; }\nrun_rc_command() { '
                    '[ "$1" = stop ] && eval "$stop_postcmd"; }\n')
        self.script = os.path.join(self.su, "svc")
        text = rcd_mounts.nfs_script_text(
            "svc", self.script, "nas", Mount(self.dir, "/x"), {"host": "nas"},
            self.su + "/pid", self.su + "/log", self.su + "/err")
        for a, b in (("su_wait=10", "su_wait=0.1"), ("su_wait=30", "su_wait=0.1"),
                     ("PATH=/sbin:/bin:/usr/sbin:/usr/bin:$PATH", ":"),
                     (". /etc/rc.subr", f". {self.su}/rc.subr")):
            self.assertIn(a, text)
            text = text.replace(a, b)
        with open(self.script, "w") as f:
            f.write(text)
        self.env = dict(os.environ, SU=self.su, PATH=bin_dir + ":" + os.environ["PATH"])

    def flag(self, name, on=True):
        path = os.path.join(self.su, name)
        open(path, "w").close() if on else os.path.exists(path) and os.remove(path)

    def there(self, name):
        return os.path.exists(os.path.join(self.su, name))

    def wait(self, check, what):
        import time
        end = time.time() + 10
        while not check():
            self.assertLess(time.time(), end, what + "\n" + self.text("log"))
            time.sleep(0.05)

    def text(self, name):
        return read(os.path.join(self.su, name)) if self.there(name) else ""

    def watch(self):
        log = open(os.path.join(self.su, "log"), "w")
        self.addCleanup(log.close)
        proc = subprocess.Popen(["sh", self.script, "watch"], env=self.env, stdout=log,
                                stderr=log)

        def stop():
            proc.terminate()            # not kill: the loop stops its rclone first
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()
        self.addCleanup(stop)
        return proc

    def test_mounts_drops_and_comes_back(self):
        proc = self.watch()
        self.wait(lambda: "Waiting for nas" in self.text("log"), "says it waits")
        self.assertFalse(self.there("calls"))               # nothing tried yet
        self.flag("up")
        self.wait(lambda: self.there("mounted"), "mounts once the server answers")
        self.assertIn("nas:/x " + self.dir, self.text("calls"))
        self.assertIn("mount_nfs -o nfsv4,minorversion=2,", self.text("calls"))
        self.flag("up", False)
        self.wait(lambda: not self.there("mounted"), "unmounts when the server is gone")
        self.assertIn("umount -N " + self.dir, self.text("calls"))
        self.assertNotIn("umount " + self.dir, self.text("calls"))     # that would hang
        self.flag("up")
        self.wait(lambda: self.there("mounted"), "mounts again")
        # The line comes just after the mount itself
        self.wait(lambda: self.text("log").count("Mounted nas:/x") == 2, "logs both mounts")
        proc.terminate()
        self.assertEqual(proc.wait(timeout=5), 0)

    def test_refused_mount_is_logged_once(self):
        self.flag("up")
        self.flag("deny")
        self.watch()
        self.wait(lambda: self.text("calls").count("mount_nfs") > 3, "keeps trying")
        log = self.text("log")
        self.assertEqual(log.count("Couldn't mount nas:/x: mount_nfs: nmount"), 1, log)
        self.assertIn(rcd_mounts.NFS_FAILED, log.splitlines()[-1])
        self.flag("deny", False)
        self.wait(lambda: self.there("mounted"), "mounts once it's allowed")

    def test_stop_unmounts(self):
        def stop():
            with open(os.path.join(self.su, "mounted"), "w") as f:
                f.write(self.dir)
            open(os.path.join(self.su, "calls"), "w").close()
            subprocess.run(["sh", self.script, "stop"], env=self.env, check=True, timeout=20)
            self.assertFalse(self.there("mounted"))
            return self.text("calls").splitlines()
        os.makedirs(os.path.dirname(self.dir))
        self.flag("up")
        self.assertEqual(stop(), ["umount " + self.dir])
        self.flag("busy")
        self.assertEqual(stop(), ["umount " + self.dir, "umount -f " + self.dir])
        self.flag("up", False)
        self.assertEqual(stop(), ["umount -N " + self.dir])

    def test_other_shells_accept_it(self):
        for shell in (["dash"], ["busybox", "sh"], ["bash", "--posix"]):
            if subprocess.run(["which", shell[0]], capture_output=True).returncode == 0:
                out = subprocess.run([*shell, "-n", self.script], capture_output=True, text=True)
                self.assertEqual((out.returncode, out.stderr), (0, ""), shell)


RCLONE_WATCH_STUBS = {
    # $SU/noping: the server doesn't answer pings; $SU/deny: rclone gives up at once;
    # $SU/stuck: rclone doesn't stop when asked
    "ping": '[ -e "$SU/up" ] && [ ! -e "$SU/noping" ]',
    "rclone": 'case " $* " in *" lsf "*) echo probe >> "$SU/calls"; '
              '[ -e "$SU/up" ] && exit 3; exit 1 ;; esac; echo "rclone $*" >> "$SU/calls"; '
              '[ -e "$SU/deny" ] && { echo "Fatal error: no"; exit 1; }; '
              '[ -e "$SU/stuck" ] && trap "" TERM; '
              'echo "$3" > "$SU/mounted"; while :; do sleep 0.05; done',
}


class RcloneWatchTests(NfsWatchTests):
    """The same for rclone mounts."""

    def setUp(self):
        super().setUp()
        rclone = os.path.join(self.su, "bin", "rclone")
        for name, body in RCLONE_WATCH_STUBS.items():
            with open(os.path.join(self.su, "bin", name), "w") as f:
                f.write("#!/bin/sh\n" + body + "\n")
            os.chmod(os.path.join(self.su, "bin", name), 0o755)
        text = rcd_mounts.rc_script_text(
            "svc", self.script, "nas", Mount(self.dir, "/x"), "SFTP", rclone, [],
            self.su + "/pid", self.su + "/log", "sftp", "nas", 22, self.su + "/nas.conf")
        for a, b in (("su_wait=10", "su_wait=0.1"), ("su_wait=60", "su_wait=0.1"),
                     ("sleep 30", "sleep 0.1"), ("su_left=10", "su_left=1"),
                     ("PATH=/sbin:/bin:/usr/sbin:/usr/bin:/usr/local/bin:$PATH", ":"),
                     (". /etc/rc.subr", f". {self.su}/rc.subr")):
            self.assertIn(a, text)
            text = text.replace(a, b)
        with open(self.script, "w") as f:
            f.write(text)

    def rclones(self):
        return self.text("calls").count("rclone mount nas:/x " + self.dir)

    def test_mounts_drops_and_comes_back(self):
        proc = self.watch()
        self.wait(lambda: "Waiting for nas" in self.text("log"), "says it waits")
        self.assertEqual(self.rclones(), 0)
        self.flag("up")
        self.wait(lambda: self.there("mounted"), "mounts once the server answers")
        self.flag("up", False)
        self.wait(lambda: not self.there("mounted"), "lets go when the server is gone")
        self.wait(lambda: self.text("log").count("Waiting for nas") == 2, "waits again")
        self.assertIn("nas stopped answering: unmounting", self.text("log"))
        self.flag("up")
        self.wait(lambda: self.there("mounted"), "mounts again")
        self.assertEqual(self.rclones(), 2)
        proc.terminate()
        self.assertEqual(proc.wait(timeout=10), 0)
        self.assertFalse(self.there("mounted"))         # a stop unmounts

    def test_server_that_ignores_pings_stays_mounted(self):
        self.flag("up")
        self.flag("noping")
        self.watch()
        self.wait(lambda: self.text("calls").count("probe") > 6, "asks the server itself")
        self.assertTrue(self.there("mounted"))
        self.assertEqual(self.rclones(), 1)
        self.flag("up", False)
        self.wait(lambda: not self.there("mounted"), "lets go when the server is gone")

    def test_rclone_that_wont_stop_is_killed(self):
        self.flag("up")
        self.flag("stuck")
        proc = self.watch()
        self.wait(lambda: self.there("mounted"), "mounts")
        self.flag("up", False)
        self.wait(lambda: not self.there("mounted"), "lets go anyway")
        proc.terminate()
        self.assertEqual(proc.wait(timeout=10), 0)

    def test_refused_mount_is_logged_once(self):
        """rclone's own reason stays the last line while it's tried again."""
        self.flag("up")
        self.flag("deny")
        self.watch()
        self.wait(lambda: self.rclones() > 2, "keeps trying")
        self.assertIn("Fatal error", self.text("log").splitlines()[-1])
        self.flag("deny", False)
        self.wait(lambda: self.there("mounted"), "mounts once it's allowed")

    def test_stop_unmounts(self):
        os.makedirs(os.path.dirname(self.dir))
        with open(os.path.join(self.su, "mounted"), "w") as f:
            f.write(self.dir)
        subprocess.run(["sh", self.script, "stop"], env=self.env, check=True, timeout=20)
        self.assertEqual(self.text("calls").splitlines(), ["umount -f " + self.dir])


class RcdUnit(unittest.TestCase):
    def test_service_names(self):
        a, b = rcd_mounts.service_name("/a-b"), rcd_mounts.service_name("/a_b")
        self.assertNotEqual(a, b)
        for n in (a, b, rcd_mounts.service_name("/var/mnt/it's here"),
                  rcd_mounts.service_name("/" + "x/" * 80)):
            self.assertRegex(n, r"^saddleup_[A-Za-z0-9_]+$")
        self.assertTrue(rcd_mounts.service_name("/var/mnt/aivm").startswith(
            "saddleup_var_mnt_aivm_"))

    def test_mount_p_parsing(self):
        text = ("/dev/ada0p2 on / (ufs, local, soft-updates)\n"
                "aivm:/x on y on /var/mnt/my notes (fusefs.rclone)\n"
                "[fd00::10]:/mnt/pool (old) on /var/mnt/pool (nfs, read-only)\n")
        with mock.patch.object(sysutil, "run",
                               return_value=subprocess.CompletedProcess([], 0, text, "")):
            self.assertEqual(sysutil.freebsd_mount_points(),
                             {"/", "/var/mnt/my notes", "/var/mnt/pool"})

    def test_nfs_options(self):
        def opts(text, host="10.0.0.5", ro=False):
            return rcd_mounts.freebsd_nfs_options({"host": host, "options": text}, ro)
        self.assertEqual(opts(""), "nfsv4,minorversion=2,timeout=600,retrans=2,nconnect=8,"
                                   "rsize=131072,wsize=131072,retrycnt=1")
        self.assertEqual(opts(c.NFS_TOLERANT_OPTS, "fd00::10", True),
                         "nfsv4,minorversion=2,soft,timeout=30,retrans=1,proto=tcp6,nolockd,"
                         "retrycnt=1,ro")
        # nconnect needs 4.1 or 4.2; version 3 keeps its locks here
        self.assertEqual(opts("vers=3,nconnect=8,noatime"), "nfsv3,noatime,nolockd,retrycnt=1")
        self.assertEqual(opts("vers=4,nconnect=8"), "nfsv4,retrycnt=1")
        self.assertEqual(opts("nfsvers=4.1,lookupcache=positive,nodev,fsc,readahead=4"),
                         "nfsv4,minorversion=1,readahead=4,retrycnt=1")
        self.assertEqual(opts("vers=4,minorversion=1,proto=rdma"),
                         "nfsv4,minorversion=1,retrycnt=1")

    def test_nfs_option_list_on_freebsd(self):
        with mock.patch.object(c, "system", lambda: "freebsd"):
            keys = {o.key for o in c.nfs_option_specs()}
            self.assertNotIn("lookupcache", keys)
            self.assertNotIn("nodev", keys)
            # Linux-only options in an imported connection are kept, as "other" ones
            text = c.NFS_DEFAULT_OPTS + ",lookupcache=positive,nodev"
            known, extra = c.parse_nfs_options(text)
            self.assertEqual(extra, ["lookupcache=positive", "nodev"])
            self.assertEqual(c.build_nfs_options(known, extra), text)
            self.assertFalse(c.has_startup("service", "nfs"))
        self.assertIn("lookupcache", {o.key for o in c.nfs_option_specs()})

    def test_status(self):
        with mock.patch.dict(os.environ, {}, clear=False):
            import tempfile
            with tempfile.TemporaryDirectory() as root:
                paths = Paths(root=root)
                ms = rcd_mounts.RcdMounts(paths)
                d = "/var/mnt/aivm"
                self.assertEqual(ms.status(d), "not-applied")
                os.makedirs(paths.rc_dir)
                os.makedirs(paths.log_dir)
                open(os.path.join(paths.rc_dir, rcd_mounts.service_name(d)), "w").close()
                with mock.patch.object(rcd_mounts, "is_mounted", lambda p: True):
                    self.assertEqual(ms.status(d), "mounted")
                with mock.patch.object(rcd_mounts, "is_mounted", lambda p: False):
                    with mock.patch.object(ms, "_running", lambda p: True):
                        self.assertEqual(ms.status(d), "connecting")
                        with open(ms._logfile(d), "w") as f:
                            f.write("x Waiting for nas\nx Couldn't mount nas:/x: denied\n")
                        self.assertEqual(ms.status(d), "failed")
                        os.remove(ms._logfile(d))
                    with mock.patch.object(ms, "_running", lambda p: False):
                        self.assertEqual(ms.status(d), "off")
                        with open(ms._logfile(d), "w") as f:
                            f.write("2026/12/22 Fatal error: failed to mount\n")
                        self.assertEqual(ms.status(d), "failed")

    def test_start_stop_use_the_apps_way_to_get_root(self):
        ms = rcd_mounts.RcdMounts(Paths(root="/nonexistent"))
        ran = []

        def fake_run(cmd, **kw):
            ran.append(cmd)
            return subprocess.CompletedProcess(cmd, 0, "", "")

        tools = {"sudo"}
        with mock.patch.object(rcd_mounts.subprocess, "run", fake_run), \
                mock.patch.object(rcd_mounts.shutil, "which",
                                  lambda t: f"/usr/local/bin/{t}" if t in tools else None), \
                mock.patch.object(rcd_mounts.os, "geteuid", lambda: 1000):
            ms.elevate = "sudo"
            ms.stop("/var/mnt/aivm")
            self.assertEqual(ran[-1][:2], ["sudo", "service"])
            self.assertEqual(ran[-1][-1], "onestop")
            ms.elevate = "pkexec"               # not installed: falls back to sudo
            ms.start("/var/mnt/aivm")
            self.assertEqual(ran[-1][0], "sudo")
            self.assertEqual(ran[-1][-1], "onestart")
            tools.clear()
            with self.assertRaises(RuntimeError):
                ms.start("/var/mnt/aivm")

    def test_platform_override_needs_test_root(self):
        with mock.patch.dict(os.environ, {"SADDLEUP_PLATFORM": "freebsd"}):
            os.environ.pop("SADDLEUP_ROOT", None)
            self.assertEqual(c.system(), "freebsd" if sys.platform.startswith("freebsd")
                             else "linux")


if __name__ == "__main__":
    unittest.main()
