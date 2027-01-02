"""Golden test: exactly what the helper writes and runs on a systemd system.

Each scenario drives the real helper (stub systemctl, findmnt, ssh and rclone, as in
test_helper) and records, after every step, the files under /etc/systemd/system and the
NetworkManager dispatcher folder, the commands it ran, and its JSON answer. The result
must match tests/golden/systemd.json byte for byte, so moving the systemd code around
(or adding other mount systems next to it) can't change what Linux gets.

After an intended change to the systemd output, regenerate the file and review the diff:

    SADDLEUP_GOLDEN_UPDATE=1 python3 -m unittest tests.test_golden_systemd
"""

import json
import os
import pwd
import re
import subprocess
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

from test_helper import HelperTestCase, read  # noqa: E402

GOLDEN = os.path.join(HERE, "golden", "systemd.json")


class GoldenSystemd(HelperTestCase):
    maxDiff = None

    def normalize(self, text):
        if not hasattr(self, "_root_esc"):
            # Unit names hold the temp root systemd-escaped ("tmp-saddle\x2dup...")
            self._root_esc = subprocess.run(["systemd-escape", "-p", self.root],
                                            capture_output=True, text=True).stdout.strip()
        text = text.replace(self._root_esc, "<ROOT-ESC>")
        text = text.replace(self.root, "<ROOT>")
        # Crypt remotes are named after a hash of the mount folder, which holds the root
        text = re.sub(r"--[0-9a-f]{8}\b", "--<HASH>", text)
        text = re.sub(r"\buid=\d+", "uid=<UID>", text)
        text = re.sub(r"\bgid=\d+", "gid=<GID>", text)
        text = re.sub(r"--uid \d+", "--uid <UID>", text)
        text = re.sub(r"--gid \d+", "--gid <GID>", text)
        me = pwd.getpwuid(os.geteuid()).pw_name
        return re.sub(rf"\b{re.escape(me)}\b", "<USER>", text) if len(me) > 2 else text

    def normalize_tree(self, value):
        if isinstance(value, str):
            return self.normalize(value)
        if isinstance(value, list):
            return [self.normalize_tree(v) for v in value]
        if isinstance(value, dict):
            return {k: self.normalize_tree(v) for k, v in value.items()}
        return value

    def snapshot(self, step, result):
        files = {}
        for folder in (self.paths.systemd_dir, self.paths.dispatch_dir):
            for entry in sorted(os.listdir(folder)):
                path = os.path.join(folder, entry)
                if os.path.isfile(path):
                    files[self.normalize(path)] = self.normalize(read(path))
        calls = self.calls()
        new_calls = calls[self._seen_calls:]
        self._seen_calls = len(calls)
        # nfs_utils says whether this computer has mount.nfs, so it isn't the same everywhere
        answer = {k: v for k, v in result.items() if k not in ("pubkey", "nfs_utils")}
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
        # 1) Regular Fedora: SSH connection, automount units, edit, logs, rename, remove
        self.steps, self._seen_calls = [], len(self.calls())
        self.snapshot("prepare", self.prepare())
        home, notes = os.path.join(mnt, "laptop"), os.path.join(mnt, "notes")
        self.snapshot("apply two", self.apply([
            {"dir": home, "remote": "/home/alex", "refresh": "10s"},
            {"dir": notes, "remote": "/home/alex/notes", "read_only": True}]))
        self.snapshot("apply edit and drop one", self.apply([
            {"dir": home, "remote": "/home/alex", "refresh": "1m", "cache": "2G"}]))
        self.snapshot("logs", self.helper("logs", "laptop", home))
        self.snapshot("rename", self.helper("rename", data={"old": "laptop", "new": "devbox"}))
        self.snapshot("remove", self.helper("remove-connection", "devbox"))
        out["automount-ssh"] = self.steps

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
        out["automount-smb"] = self.steps

        # 3) NFS: kernel mounts, always plain units
        self.steps, self._seen_calls = [], len(self.calls())
        self.snapshot("prepare nfs", self.helper("prepare-remote", data={
            "name": "nas", "kind": "nfs", "values": {"host": "[::1]", "options": ""}}))
        self.snapshot("apply nfs", self.helper("apply", data={"name": "nas", "mounts": [
            {"dir": os.path.join(mnt, "media"), "remote": "/mnt/pool/media",
             "read_only": True}]}))
        self.snapshot("remove nfs", self.helper("remove-connection", "nas"))
        out["nfs"] = self.steps

        # 4) Atomic Fedora: one service per rclone mount, switching over from automount
        self.steps, self._seen_calls = [], len(self.calls())
        self.snapshot("prepare", self.prepare("server"))
        srv = os.path.join(mnt, "server")
        self.snapshot("apply automount", self.apply(
            [{"dir": srv, "remote": "/srv"}], name="server"))
        open(self.paths.ostree_flag, "w").close()
        self.snapshot("apply as service", self.apply(
            [{"dir": srv, "remote": "/srv", "refresh": "5m"}], name="server"))
        self.snapshot("rename", self.helper("rename", data={"old": "server", "new": "box"}))
        self.snapshot("remove", self.helper("remove-connection", "box"))
        out["atomic-service"] = self.steps
        return out

    def test_systemd_output_unchanged(self):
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


if __name__ == "__main__":
    unittest.main()
