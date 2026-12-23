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
    # FreeBSD's `mount -p`: fstab lines for the folders in $SADDLEUP_MOUNTED
    "mount": ('#!/bin/bash\n[ "$1" = -p ] || exit 1\n'
              'while IFS= read -r d; do [ -n "$d" ] && '
              'printf "aivm:/x\\t%s\\tfusefs.rclone\\trw\\t0 0\\n" "${d// /\\\\040}"; '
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

        # 4) NFS isn't supported on FreeBSD yet: refused, nothing written
        self.steps, self._seen_calls = [], len(self.calls())
        self.snapshot("prepare nfs", self.helper("prepare-remote", data={
            "name": "nas", "kind": "nfs", "values": {"host": "[::1]", "options": ""}}))
        self.snapshot("apply nfs", self.helper("apply", data={"name": "nas", "mounts": [
            {"dir": os.path.join(mnt, "media"), "remote": "/mnt/pool/media"}]}))
        out["nfs-refused"] = self.steps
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
        self.assertIn(odd, args)
        self.assertIn("laptop:/home/alex/it's $HOME `x`", args)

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
        text = "/dev/ada0p2\t/\tufs\trw\t1 1\naivm:/x\t/var/mnt/my\\040notes\tfusefs\trw\t0 0\n"
        with mock.patch.object(sysutil, "run",
                               return_value=subprocess.CompletedProcess([], 0, text, "")):
            self.assertEqual(sysutil.freebsd_mount_points(), {"/", "/var/mnt/my notes"})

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
