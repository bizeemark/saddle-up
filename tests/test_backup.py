"""Scheduled backups and restore: the real helper with stub system tools (see test_helper)."""

import base64
import json
import os
import stat
import subprocess
import sys
import tempfile
import unittest
import unittest.mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

from test_golden_rcd import RcdTestCase  # noqa: E402
from test_helper import HelperTestCase, read  # noqa: E402

from saddleup import backup as bk  # noqa: E402
from saddleup import common as c  # noqa: E402
from saddleup import vault  # noqa: E402
from saddleup.common import ValidationError  # noqa: E402

PASSCODE = "correct horse battery"
_KEY = {}


def test_key():
    """One key pair for all the tests (making one takes a few seconds)."""
    if not vault.available():
        raise unittest.SkipTest("GnuPG isn't installed")
    if not _KEY:
        _KEY.update(vault.make_key(PASSCODE))
    return dict(_KEY)


def mode(path):
    return stat.S_IMODE(os.stat(path).st_mode)


class BackupTests(HelperTestCase):
    def setUp(self):
        super().setUp()
        self.prepare()
        self.home = os.path.join(self.mnt, "laptop")
        self.assertTrue(self.apply([{"dir": self.home, "remote": "/home/alex"}])["ok"])
        self.dest = os.path.join(self.root, "backups")

    def settings(self, **extra):
        data = {"dir": self.dest, "every": "1d", "keep": 3, "secrets": False, **extra}
        res = self.helper("backup-settings", data=data)
        self.assertTrue(res["ok"], res)
        return res

    def files(self):
        return sorted(os.listdir(self.dest))

    def load(self, path):
        with open(path) as f:
            return json.load(f)

    def test_settings_write_timer(self):
        res = self.settings()
        self.assertTrue(res["scheduled"])
        saved = bk.read_settings(self.paths)
        self.assertEqual(saved["dir"], self.dest)
        self.assertTrue(saved["owner"])
        timer = read(os.path.join(self.paths.systemd_dir, "saddle-up-backup.timer"))
        service = read(os.path.join(self.paths.systemd_dir, "saddle-up-backup.service"))
        self.assertIn("OnCalendar=daily", timer)
        self.assertIn("Persistent=true", timer)
        self.assertIn("saddle-up-helper backup-run", service)
        self.assertRegex(service, r"ConditionPathExists=/.*/saddle-up-helper\n")
        self.assertIn("systemctl enable saddle-up-backup.timer", self.calls())
        # Turning it off keeps the settings and removes the timer
        self.settings(enabled=False)
        self.assertFalse(os.path.exists(os.path.join(self.paths.systemd_dir,
                                                     "saddle-up-backup.timer")))
        self.assertFalse(bk.read_settings(self.paths)["enabled"])

    def test_backup_without_secrets(self):
        res = self.settings(run_now=True)
        path = res["backup"]["file"]
        self.assertEqual(mode(path), 0o644)
        data = self.load(path)
        self.assertEqual(data["format"], bk.FORMAT)
        self.assertFalse(data["secrets"])
        self.assertNotIn("files", data)
        self.assertEqual([x["name"] for x in data["connections"]], ["laptop"])
        self.assertEqual(data["connections"][0]["mounts"][0]["dir"], self.home)
        self.assertTrue(bk.read_state(self.paths)["ok"])
        # A backup without secrets imports like an export
        from saddleup.gui.backend import Backend
        conns = Backend(helper="/nonexistent", paths=self.paths).import_data(data)
        self.assertEqual(conns[0].name, "laptop")

    def test_secrets_need_a_passcode(self):
        res = self.helper("backup-settings", data={"dir": self.dest, "secrets": True})
        self.assertFalse(res["ok"])
        self.assertIn("passcode", res["error"])
        self.assertIsNone(bk.read_key(self.paths))
        # Settings from before the vault, with secrets on: the run says what to do
        os.makedirs(self.paths.rclone_dir, exist_ok=True)
        with open(bk.settings_path(self.paths), "w") as f:
            json.dump({"dir": self.dest, "secrets": True, "owner": "root"}, f)
        res = self.helper("backup-run")
        self.assertFalse(res["ok"])
        self.assertIn("backup passcode", res["error"])

    def test_backup_with_secrets(self):
        key = test_key()
        res = self.settings(secrets=True, run_now=True, key=key)
        path = res["backup"]["file"]
        self.assertEqual(mode(path), 0o600)
        self.assertEqual(mode(bk.key_path(self.paths)), 0o600)
        self.assertEqual(bk.read_settings(self.paths)["vault"],
                         {"fingerprint": key["fingerprint"], "made": key["made"]})
        data = self.load(path)
        self.assertTrue(bk.has_secrets(data) and bk.locked(data))
        self.assertNotIn("files", data)
        self.assertEqual(data["version"], 2)
        # Nothing secret is readable without the passcode
        text = json.dumps(data)
        for secret in (read(self.paths.key("laptop")).split("\n")[1], "id_ed25519_laptop"):
            self.assertNotIn(secret, text)
        with self.assertRaises(vault.WrongPasscode):
            bk.unlock(data, "not the passcode")
        data = bk.unlock(data, PASSCODE)
        self.assertFalse(bk.locked(data))
        key = base64.b64decode(data["files"]["id_ed25519_laptop"]["data"]).decode()
        self.assertEqual(key, read(self.paths.key("laptop")))
        self.assertIn("laptop.conf", data["files"])
        self.assertIn("known_hosts_laptop", data["files"])

    def test_keeps_the_newest_and_leaves_other_computers_alone(self):
        self.settings(keep=2)
        os.makedirs(self.dest)
        host = bk.host_name()
        for stamp in ("20200101-000000", "20200102-000000", "20200103-000000"):
            open(os.path.join(self.dest, f"saddle-up-backup-{host}-{stamp}.json"), "w").close()
        other = f"saddle-up-backup-someone-else-20200101-000000.json"
        open(os.path.join(self.dest, other), "w").close()
        res = self.helper("backup-run")
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["backup"]["pruned"], 2)
        left = self.files()
        self.assertIn(other, left)
        self.assertIn(os.path.basename(res["backup"]["file"]), left)
        self.assertIn(f"saddle-up-backup-{host}-20200103-000000.json", left)
        self.assertEqual(len(left), 3)
        # Two backups in the same second get different names
        first = self.helper("backup-run")["backup"]["file"]
        second = self.helper("backup-run")["backup"]["file"]
        self.assertNotEqual(first, second)

    def test_failure_is_recorded(self):
        self.settings()
        os.makedirs(os.path.dirname(self.dest), exist_ok=True)
        with open(self.dest, "w") as f:         # a file where the folder should be
            f.write("x")
        res = self.helper("backup-run")
        self.assertFalse(res["ok"])
        state = bk.read_state(self.paths)
        self.assertFalse(state["ok"])
        self.assertTrue(state["error"])

    def test_run_without_settings(self):
        res = self.helper("backup-run")
        self.assertFalse(res["ok"])
        self.assertIn("aren't set up", res["error"])

    def test_scheduled_run_keeps_the_key(self):
        key = test_key()
        self.settings(secrets=True, key=key)
        self.settings(secrets=True, keep=5)       # saved again without a new key: kept
        res = self.helper("backup-run")
        self.assertTrue(res["ok"], res)
        data = self.load(res["backup"]["file"])
        self.assertEqual(data["vault"]["fingerprint"], key["fingerprint"])
        self.assertIn("id_ed25519_laptop", bk.unlock(data, PASSCODE)["files"])
        # A damaged or mismatched key is refused
        res = self.helper("backup-settings", data={"dir": self.dest, "secrets": True,
                                                   "key": {**key, "public": "nonsense"}})
        self.assertFalse(res["ok"])

    def test_restore_with_secrets(self):
        res = self.settings(secrets=True, run_now=True, key=test_key())
        locked = self.load(res["backup"]["file"])
        res = self.helper("restore", data={"backup": locked, "names": ["laptop"]})
        self.assertFalse(res["ok"])
        self.assertIn("still locked", res["error"])
        data = bk.unlock(locked, PASSCODE)
        key = read(self.paths.key("laptop"))
        self.assertTrue(self.helper("remove-connection", "laptop", data={})["ok"])
        self.assertFalse(os.path.exists(self.paths.key("laptop")))
        res = self.helper("restore", data={"backup": data, "names": ["laptop"]})
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["restored"], ["laptop"])
        self.assertEqual(read(self.paths.key("laptop")), key)
        self.assertEqual(mode(self.paths.key("laptop")), 0o600)
        self.assertEqual(mode(self.paths.conf("laptop")), 0o644)
        conf = c.read_conf(self.paths.conf("laptop"))
        self.assertEqual(conf["key_file"], self.paths.key("laptop"))
        self.assertEqual([m.dir for m in c.read_mounts(self.paths, "laptop")[0]], [self.home])
        self.assertTrue(os.path.exists(os.path.join(self.paths.systemd_dir,
                                                    c.automount_unit(self.home))))
        # Again: it's already here, so it's skipped
        res = self.helper("restore", data={"backup": data, "names": ["laptop"]})
        self.assertEqual(res["restored"], [])
        self.assertIn("already here", res["skipped"]["laptop"])

    def test_restore_refuses_plain_backup_and_odd_files(self):
        res = self.settings(run_now=True)
        data = self.load(res["backup"]["file"])
        res = self.helper("restore", data={"backup": data, "names": ["laptop"]})
        self.assertFalse(res["ok"])
        self.assertIn("Import", res["error"])
        # Only the connection's own file names are restored. (A backup from before the
        # vault, with its secrets in "files", reads like an unlocked one.)
        self.settings(secrets=True, key=test_key())
        data = bk.unlock(self.load(self.helper("backup-run")["backup"]["file"]), PASSCODE)
        data.pop("vault")
        self.helper("remove-connection", "laptop", data={})
        data["files"]["../../evil"] = {"data": base64.b64encode(b"x").decode()}
        data["files"]["other.conf"] = {"data": base64.b64encode(b"x").decode()}
        res = self.helper("restore", data={"backup": data, "names": ["laptop"]})
        self.assertTrue(res["ok"], res)
        self.assertFalse(os.path.exists(os.path.join(self.paths.rclone_dir, "other.conf")))
        self.assertFalse(os.path.exists(os.path.join(self.root, "evil")))

    def test_restore_skips_taken_folders(self):
        res = self.settings(secrets=True, run_now=True, key=test_key())
        data = bk.unlock(self.load(res["backup"]["file"]), PASSCODE)
        self.helper("remove-connection", "laptop", data={})
        self.prepare("other")
        self.assertTrue(self.apply([{"dir": self.home, "remote": "/x"}], name="other")["ok"])
        res = self.helper("restore", data={"backup": data, "names": ["laptop"]})
        self.assertEqual(res["restored"], ["laptop"])
        self.assertIn("already in use", res["mount_problems"]["laptop"])


class WriteAsOwner(unittest.TestCase):
    """Backups are written by a child that has become their owner (NFS root_squash)."""

    def test_child_drops_to_the_owner(self):
        import pwd
        from unittest import mock
        from saddleup import helper
        owner = pwd.struct_passwd(("alex", "x", 1234, 2345, "", "/home/alex", "/bin/sh"))
        calls = []
        with mock.patch.object(helper.os, "geteuid", return_value=0), \
                mock.patch.object(helper.os, "setgroups", lambda g: calls.append(("groups", g))), \
                mock.patch.object(helper.os, "setgid", lambda g: calls.append(("gid", g))), \
                mock.patch.object(helper.os, "setuid", lambda u: calls.append(("uid", u))):
            seen = helper.as_user(owner, lambda: calls + [os.environ["HOME"]])
        # Groups first, then group, then user (after setuid, setgid would be refused)
        self.assertEqual(seen, [["groups", []], ["gid", 2345], ["uid", 1234], "/home/alex"])
        self.assertEqual(calls, [])              # the parent stayed as it was

    def test_child_errors_come_back(self):
        import pwd
        from saddleup import helper
        me = pwd.getpwuid(os.geteuid())

        def fail():
            raise PermissionError("no way")
        with self.assertRaises(helper.HelperError) as cm:
            helper.as_user(me, fail)
        self.assertIn("no way", str(cm.exception))


class BackupValidation(unittest.TestCase):
    def test_settings(self):
        good = bk.validate_settings({"dir": "/home/alex/Backups/", "every": "1w", "keep": "5"})
        self.assertEqual(good, {"dir": "/home/alex/Backups", "every": "1w", "keep": 5,
                                "secrets": False, "enabled": True})
        for bad in ({"dir": "relative"}, {"dir": "/etc"}, {"dir": "/usr/share/x"},
                    {"dir": "/home/a\nb"}, {"dir": "/x", "every": "2d"},
                    {"dir": "/x", "keep": 0}, {"dir": "/x", "keep": "many"}):
            with self.assertRaises(ValidationError, msg=bad):
                bk.validate_settings(bad)

    def test_conf_section(self):
        text = "[gdrive]\ntype = drive\ntoken = t\n\n[gdrive--abc]\ntype = crypt\n"
        self.assertEqual(bk.conf_section(text, "gdrive"), "[gdrive]\ntype = drive\ntoken = t\n")

    def test_passcode_and_key_checks(self):
        for bad in (None, "", "short", "line\nbreak passcode"):
            with self.assertRaises(ValidationError, msg=bad):
                vault.validate_passcode(bad)
        key = test_key()
        self.assertEqual(vault.check_key(key)["fingerprint"], key["fingerprint"])
        for bad in (None, {}, {**key, "secret": key["public"]},
                    {**key, "public": key["secret"]}, {**key, "public": "x" * 10}):
            with self.assertRaises(ValidationError):
                vault.check_key(bad)
        box = vault.lock(key, b"hello")
        self.assertEqual(vault.unlock(box, PASSCODE), b"hello")
        for broken in ({**box, "data": "x"}, {**box, "kind": "other"}, None):
            with self.assertRaises(ValidationError):
                vault.unlock(broken, PASSCODE)

    def test_vaults_from_before_still_open(self):
        """Until 2026-12-24 the secret half was a key with GnuPG's own passphrase."""
        with vault._home() as home:
            vault._gpg(home, ["--quick-generate-key", "old", "rsa2048", "cert,encr", "never"],
                       passcode=PASSCODE)
            public = vault._gpg(home, ["--armor", "--export"]).decode()
            secret = vault._gpg(home, ["--armor", "--export-secret-keys"],
                                passcode=PASSCODE).decode()
        self.assertTrue(secret.startswith(vault.SECRET_BEGIN))
        key = vault.check_key({"public": public, "secret": secret, "made": "2026-12-23"})
        box = vault.lock(key, b"hello")
        self.assertEqual(vault.unlock(box, PASSCODE), b"hello")
        with self.assertRaises(vault.WrongPasscode):
            vault.unlock(box, "not the passcode")

    def test_a_key_its_passcode_cannot_open_is_replaced(self):
        """GnuPG makes one now and then; a backup locked with it could never be restored."""
        good = test_key()
        real, asked = vault.unlock, []

        def unlock(box, passcode):
            asked.append(box["fingerprint"])
            if box["fingerprint"] != good["fingerprint"]:
                raise vault.WrongPasscode("no")
            return real(box, passcode)

        bad = {**good, "fingerprint": "AB" * 20}
        with unittest.mock.patch.object(vault, "unlock", unlock):
            with unittest.mock.patch.object(vault, "_make_key", side_effect=[bad, bad, good]):
                self.assertEqual(vault.make_key(PASSCODE), good)
            self.assertEqual(len(asked), 3)
            with unittest.mock.patch.object(vault, "_make_key", return_value=bad), \
                    self.assertRaisesRegex(ValidationError, "nothing was saved"):
                vault.make_key(PASSCODE)

    def test_read_file_explains_unreadable(self):
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "saddle-up-backup-x-20260101-000000.json")
            with open(path, "w") as f:
                json.dump({"format": bk.FORMAT, "connections": []}, f)
            self.assertEqual(bk.read_file(path)["connections"], [])
            if os.geteuid() != 0:                # root reads it anyway
                os.chmod(path, 0)
                with self.assertRaises(ValidationError) as cm:
                    bk.read_file(path)
                self.assertIn("only its owner may read it", str(cm.exception))
                os.chmod(path, 0o600)
            with open(path, "w") as f:
                f.write("not json")
            with self.assertRaises(ValidationError):
                bk.read_file(path)

    def test_load(self):
        for bad in (None, [], {"format": "x"}, {"format": bk.FORMAT}):
            with self.assertRaises(ValidationError):
                bk.load(bad)


class RcdBackupSchedule(RcdTestCase):
    def test_cron_entry(self):
        self.prepare()
        res = self.helper("backup-settings", data={
            "dir": os.path.join(self.root, "b"), "every": "6h", "keep": 4})
        self.assertTrue(res["ok"], res)
        cron = read(os.path.join(self.paths.cron_dir, "saddle-up-backup"))
        self.assertIn("10 */6 * * *\troot\t", cron)
        self.assertIn("saddle-up-helper backup-run", cron)
        self.assertNotIn("systemctl", self.calls())
        self.helper("backup-settings", data={
            "dir": os.path.join(self.root, "b"), "enabled": False})
        self.assertFalse(os.path.exists(os.path.join(self.paths.cron_dir, "saddle-up-backup")))



class UninstallTests(unittest.TestCase):
    """uninstall.sh with its folders moved into a test root and no need to be root."""

    def run_uninstall(self, helper):
        root = tempfile.mkdtemp(prefix="saddle-up-uninstall-")
        self.addCleanup(subprocess.run, ["rm", "-rf", root])
        repo = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        text = read(os.path.join(repo, "uninstall.sh"))
        for path in ("/usr/local/", "/etc/systemd/system"):
            self.assertIn(path, text)
            text = text.replace(path, root + path)
        text = text.replace("$EUID -ne 0", "1 -eq 0")
        units = os.path.join(root, "etc/systemd/system")
        crond = os.path.join(root, "usr/local/etc/cron.d")
        bin_dir = os.path.join(root, "bin")
        for d in (units, crond, bin_dir):
            os.makedirs(d)
        with open(os.path.join(bin_dir, "systemctl"), "w") as f:
            f.write(f'#!/bin/sh\necho "$@" >> {root}/calls\n')
        os.chmod(os.path.join(bin_dir, "systemctl"), 0o755)
        self.schedule = [os.path.join(units, "saddle-up-backup.service"),
                         os.path.join(units, "saddle-up-backup.timer"),
                         os.path.join(crond, "saddle-up-backup")]
        for path in self.schedule:
            with open(path, "w") as f:
                f.write(f"ExecStart=/usr/bin/python3 -I {helper} backup-run\n")
        self.mount = os.path.join(units, "var-mnt-x.mount")
        open(self.mount, "w").close()
        self.calls = os.path.join(root, "calls")
        res = subprocess.run(["bash", "-c", text], capture_output=True, text=True,
                             env={**os.environ, "PATH": bin_dir + ":" + os.environ["PATH"]})
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertTrue(os.path.exists(self.mount))
        return res.stdout

    def test_backup_schedule_removed(self):
        for prefix in ("/usr/local", "/var/usrlocal"):      # regular and Atomic Fedora
            out = self.run_uninstall(prefix + "/libexec/saddle-up/saddle-up-helper")
            self.assertIn("Scheduled backups are off", out)
            self.assertEqual([p for p in self.schedule if os.path.exists(p)], [])
            self.assertIn("disable --now saddle-up-backup.timer", read(self.calls))

    def test_packages_schedule_kept(self):
        out = self.run_uninstall("/usr/libexec/saddle-up/saddle-up-helper")
        self.assertNotIn("Scheduled backups", out)
        self.assertTrue(all(os.path.exists(p) for p in self.schedule))
        self.assertFalse(os.path.exists(self.calls))


if __name__ == "__main__":
    unittest.main()
