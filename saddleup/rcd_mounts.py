"""The rc.d mount system (FreeBSD): see mountsys for the methods every mount system has.

Each mount is an always-on rc.d service, /usr/local/etc/rc.d/saddleup_<folder>_<hash>,
that runs the script's own `watch` loop under daemon(8). The loop runs `rclone mount`,
starts it again 30 seconds after it exits, and stops it when the server has been gone for
a while: rclone would keep the folder mounted, and programs that look in it would hang
until the server is back. So there's no automount and no network hook (FreeBSD has no
NetworkManager). The script enables itself (its
rcvar defaults to YES), so nothing is written to /etc/rc.conf and removing the script
removes the service. rclone's output goes to /var/log/saddle-up/<service>.log, which
anyone can read, so the app shows logs and status without a password.

rclone mounts through the fusefs kernel module, which rc.subr loads (required_modules).

NFS is mounted by the kernel (mount_nfs), so its `watch` loop has nothing to keep running:
it mounts the share once the server answers on port 2049, and unmounts it when the server has been
gone for a while, so programs that look in the folder don't stay frozen. The scripts need
nothing from Saddle Up, so they work after it's uninstalled.
"""

from __future__ import annotations

import hashlib
import os
import re
import shlex
import shutil
import subprocess

from . import common as c
from .common import Mount, Paths
from .sysutil import (cli_flag_list, is_mounted, remote_spec, remove_file,
                      remove_mount_folder, run, write_file)

RESTART_DELAY = 30          # seconds daemon(8) waits before restarting rclone
NFS_PORT = 2049
NFS_CHECK = 10              # seconds between looks at the NFS server
NFS_RETRY = 30              # seconds before trying again after the server refused a mount
NFS_GONE = 3                # looks without an answer before the share is unmounted
PING_CHECK = 10             # seconds between looks at an rclone mount's server, by ping
PORT_CHECK = 60             # the same where pings aren't answered: these cost the server more
NFS_FAILED = "Couldn't mount"    # starts the log line that means "failed" (see status)


# Shell code both kinds of service share
SH_BASE = r"""su_log()
{
	echo "$(date '+%Y-%m-%d %H:%M:%S') $*"
}

su_mounted()
{
	# mount_nfs records the folder with the links in its path resolved
	su_real="$(realpath "$(dirname "$su_dir")" 2>/dev/null)/$(basename "$su_dir")"
	mount | grep -qF -e " on $su_dir (" -e " on $su_real ("
}

"""
SH_RUN = r"""# Run something in the background and wait for it, so a stop isn't held up by it
su_run()
{
	"$@" &
	su_child=$!
	wait $su_child
	su_result=$?
	su_child=
	return $su_result
}

"""


def service_name(mount_dir: str) -> str:
    """A shell-safe rc.d name for a folder: readable, plus a hash so /a-b and /a_b differ."""
    slug = re.sub(r"[^A-Za-z0-9]+", "_", mount_dir).strip("_")
    if len(slug) > 60:
        slug = slug[-60:].lstrip("_")
    digest = hashlib.sha256(mount_dir.encode()).hexdigest()[:8]
    return f"saddleup_{slug}_{digest}" if slug else f"saddleup_{digest}"


# Linux mount options with no FreeBSD counterpart (or that are its default): left out
NFS_LINUX_ONLY = {
    "ac", "async", "atime", "bg", "clientaddr", "cto", "dev", "diratime", "exec", "fg",
    "fsc", "local_lock", "lock", "lookupcache", "max_connect", "migration", "mountaddr",
    "mounthost", "mountproto", "mountvers", "namlen", "nodev", "nodiratime", "nofsc",
    "nomigration", "norelatime", "nosharecache", "nostrictatime", "rdma", "relatime",
    "retry", "sharecache", "softreval", "strictatime", "suid", "trunkdiscovery",
    "notrunkdiscovery", "xprtsec"}


def freebsd_nfs_options(details: dict, read_only: bool) -> str:
    """The connection's NFS options (kept in Linux's words) as mount_nfs(8) takes them."""
    opts = [o.partition("=")[::2] for o in
            c.clean_nfs_options(details.get("options") or c.NFS_DEFAULT_OPTS).split(",")]
    values = dict(opts)
    vers = values.get("vers") or values.get("nfsvers") or "4"
    if vers == "4" and values.get("minorversion"):
        vers = "4." + values["minorversion"]
    major, _, minor = vers.partition(".")
    out = [f"nfsv{major}"] + ([f"minorversion={minor}"] if minor else [])
    # Version 3 locks need three more services on this computer, so they stay local
    nolock = major == "3"
    for key, value in opts:
        if key in ("vers", "nfsvers", "minorversion", "hard") or key in NFS_LINUX_ONLY:
            continue
        if key == "nconnect" and vers not in ("4.1", "4.2"):
            continue                            # refused with other versions
        if key == "proto" and value.startswith("rdma"):
            continue
        if key == "timeo":
            key = "timeout"
        if key in ("nolock", "nolockd"):
            nolock = True
            continue
        if key in ("soft", "softerr", "intr"):
            # mount_nfs(8), BUGS: with these, version 4 is only fairly safe without locks
            nolock = True
            key = "soft" if key == "softerr" else key
        out.append(f"{key}={value}" if value else key)
    if ":" in details.get("host", "") and not any(o.startswith("proto=") for o in out):
        out.append("proto=tcp6")
    # One try each time: the watch loop does the retrying
    return ",".join(out + ["nolockd"] * nolock + ["retrycnt=1"] + ["ro"] * read_only)


def nfs_script_text(svc: str, script: str, name: str, m: Mount, details: dict,
                    pidfile: str, logfile: str, errfile: str) -> str:
    q = shlex.quote
    host = details.get("host", "")
    # See rc_script_text for -f and the quoting
    args = (f"-f -P {q(pidfile)} -R {RESTART_DELAY} -o {q(logfile)} -m 3 "
            f"/bin/sh {q(script)} watch")
    return f"""#!/bin/sh
# Generated by Saddle Up for connection '{name}'
#
# PROVIDE: {svc}
# REQUIRE: LOGIN NETWORKING
# KEYWORD: shutdown

su_host={q(host)}
su_what={q(c.nfs_what(host, m.remote))}
su_dir={q(m.dir)}
su_opts={q(freebsd_nfs_options(details, m.read_only))}
su_err={q(errfile)}
""" + r"""
# Nothing here may look inside $su_dir while it's mounted (not even mkdir -p or realpath):
# that hangs for as long as the server is gone. `mount -p` can hang too; plain mount can't.

@BASE@su_answers()
{
	nc -z -w 3 "$su_host" @PORT@ >/dev/null 2>&1
}

@RUN@su_unmount()
{
	su_mounted || return 0
	# Properly first, which saves what's still to be written; by force if it's in use
	if su_answers; then
		su_run timeout 20 umount "$su_dir" 2>/dev/null
		su_mounted || return 0
		su_run timeout 60 umount -f "$su_dir"
		su_mounted || return 0
	fi
	# The server is gone: -N drops the mount without asking it
	su_run timeout 120 umount -N "$su_real"
}

su_watch()
{
	PATH=/sbin:/bin:/usr/sbin:/usr/bin:$PATH
	su_child= su_said= su_missed=0
	trap '[ -n "$su_child" ] && kill $su_child 2>/dev/null; exit 0' TERM INT
	while :; do
		su_wait=@CHECK@
		if su_answers; then
			su_missed=0
			if ! su_mounted; then
				mkdir -p "$su_dir"
				if su_run timeout 60 mount_nfs -o "$su_opts" "$su_what" "$su_dir" >"$su_err" 2>&1; then
					su_log "Mounted $su_what"
					su_said=
				else
					su_wait=@RETRY@
					su_why="$(grep -v 'Warning, options' "$su_err" | tail -n 1)"
					su_why="@FAILED@ $su_what: ${su_why:-no reason given}"
					[ "$su_why" = "$su_said" ] || su_log "$su_why"
					su_said="$su_why"
				fi
			fi
		else
			su_missed=$((su_missed + 1))
			if su_mounted; then
				if [ $su_missed -ge @GONE@ ]; then
					su_log "$su_host stopped answering: unmounting"
					su_unmount
					su_said=waiting
				fi
			elif [ "$su_said" != waiting ]; then
				su_log "Waiting for $su_host (NFS, port @PORT@)"
				su_said=waiting
			fi
		fi
		su_run sleep $su_wait
	done
}

if [ "$1" = watch ]; then
	su_watch
	exit
fi

""".replace("@BASE@", SH_BASE).replace("@RUN@", SH_RUN).replace("@PORT@", str(NFS_PORT)).replace("@CHECK@", str(NFS_CHECK)).replace(
        "@RETRY@", str(NFS_RETRY)).replace("@GONE@", str(NFS_GONE)).replace(
        "@FAILED@", NFS_FAILED) + f""". /etc/rc.subr

name={svc}
rcvar={svc}_enable
desc={q(f"NFS Mount: {name} {m.remote}")}

load_rc_config $name
: ${{{svc}_enable:=YES}}

pidfile={q(pidfile)}
procname=daemon
command=/usr/sbin/daemon
command_args={q(args)}
stop_postcmd=su_unmount

run_rc_command "$1"
"""


def rc_script_text(svc: str, script: str, name: str, m: Mount, label: str, rclone_bin: str,
                   flags: list[str], pidfile: str, logfile: str, kind: str, host: str,
                   port: int, conf: str) -> str:
    q = shlex.quote
    rclone = " ".join(q(a) for a in
                      [rclone_bin, "mount", remote_spec(name, m), m.dir, *cli_flag_list(flags)])
    # Without an answer to ping. SSH servers log a connection that says nothing, and tools
    # that block attackers count those, so log in properly: 3 is "no such folder"
    if kind == "sftp":
        probe = (f"{q(rclone_bin)} --config {q(conf)} lsf {q(name + ':.saddle-up-check')} "
                 "--contimeout 5s --timeout 10s --retries 1 --low-level-retries 1 "
                 ">/dev/null 2>&1\n\tcase $? in 0|3) return 0 ;; esac\n\treturn 1")
    else:
        probe = f"nc -z -w 3 {q(host)} {port} >/dev/null 2>&1"
    # rc.subr evals command_args, so the quoting inside it is kept by quoting it whole
    # -f: daemon lets go of the caller's output (else `service start` waits for it to
    # close); the output still goes to the log through -o
    args = (f"-f -P {q(pidfile)} -R {RESTART_DELAY} -o {q(logfile)} -m 3 "
            f"/bin/sh {q(script)} watch")
    return f"""#!/bin/sh
# Generated by Saddle Up for connection '{name}'
#
# PROVIDE: {svc}
# REQUIRE: LOGIN NETWORKING
# KEYWORD: shutdown

su_host={q(host)}
su_dir={q(m.dir)}

su_rclone()
{{
	exec {rclone}
}}

su_probe()
{{
	{probe}
}}
""" + r"""
# Nothing here may look inside $su_dir while it's mounted: that hangs for as long as the
# server is gone.

@BASE@@RUN@# Whether the server is there; su_wait is how long to leave it alone after a yes
su_answers()
{
	su_wait=@PING@
	[ -n "$su_host" ] || return 0
	su_run timeout 3 ping -c 1 "$su_host" >/dev/null 2>&1 && return 0
	su_run timeout 20 /bin/sh "$su_script" probe || { su_wait=@PING@; return 1; }
	su_wait=@PORTWAIT@
}

su_unmount()
{
	# With rclone gone this can't hang, and programs waiting in the folder are let go
	su_mounted || return 0
	timeout 60 umount -f "$su_dir" 2>/dev/null || true
}

su_running()
{
	[ -n "$su_pid" ] && kill -0 "$su_pid" 2>/dev/null
}

# rclone keeps files that aren't uploaded yet in its cache, and sends them next time
su_stop_rclone()
{
	if su_running; then
		kill "$su_pid" 2>/dev/null
		su_left=10
		while su_running && [ $su_left -gt 0 ]; do
			sleep 1
			su_left=$((su_left - 1))
		done
		kill -9 "$su_pid" 2>/dev/null
	fi
	[ -n "$su_pid" ] && wait "$su_pid" 2>/dev/null
	su_pid=
	su_unmount
}

su_watch()
{
	PATH=/sbin:/bin:/usr/sbin:/usr/bin:/usr/local/bin:$PATH
	su_child= su_pid= su_said= su_missed=0
	trap '[ -n "$su_child" ] && kill $su_child 2>/dev/null; su_stop_rclone; exit 0' TERM INT
	while :; do
		if su_answers; then
			su_missed=0
			if ! su_running; then
				if [ -n "$su_pid" ]; then
					# It stopped by itself, and has said why: leave that the last line
					wait "$su_pid" 2>/dev/null
					su_pid=
					su_unmount
					su_run sleep @RESTART@
				fi
				su_unmount
				mkdir -p "$su_dir"
				[ "$su_said" = waiting ] && su_log "$su_host answers: mounting"
				su_said=
				su_rclone &
				su_pid=$!
				su_wait=@PING@
			fi
		else
			su_missed=$((su_missed + 1))
			if su_running; then
				if [ $su_missed -ge @GONE@ ]; then
					su_log "$su_host stopped answering: unmounting"
					su_stop_rclone
				fi
			fi
			if ! su_running && [ "$su_said" != waiting ]; then
				su_log "Waiting for $su_host"
				su_said=waiting
			fi
		fi
		su_run sleep $su_wait
	done
}

su_script="$0"
case "$1" in
watch) su_watch; exit ;;
probe) su_probe; exit ;;
esac

""".replace("@BASE@", SH_BASE).replace("@RUN@", SH_RUN).replace(
        "@PING@", str(PING_CHECK)).replace("@PORTWAIT@", str(PORT_CHECK)).replace(
        "@RESTART@", str(RESTART_DELAY)).replace("@GONE@", str(NFS_GONE)) + f""". /etc/rc.subr

name={svc}
rcvar={svc}_enable
desc={q(f"rclone {label} Mount: {name} {m.remote}")}

load_rc_config $name
: ${{{svc}_enable:=YES}}

required_modules=fusefs
pidfile={q(pidfile)}
procname=daemon
command=/usr/sbin/daemon
command_args={q(args)}
stop_postcmd=su_unmount

run_rc_command "$1"
"""


def tail(path: str, lines: int) -> str:
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            return "".join(f.readlines()[-lines:])
    except OSError:
        return ""


class RcdMounts:
    name = "rc.d"
    # Status words that differ from systemd's: here "off" means stopped by hand
    status_text = {"off": "Off (stopped; Mount now starts it)"}

    def __init__(self, paths: Paths):
        self.paths = paths
        self.elevate = "pkexec"     # how start/stop get root: the backend sets pkexec or sudo

    def _script(self, mount_dir: str) -> str:
        return os.path.join(self.paths.rc_dir, service_name(mount_dir))

    def _pidfile(self, svc: str) -> str:
        return os.path.join(self.paths.run_dir, svc + ".pid")

    def _logfile(self, mount_dir: str) -> str:
        return os.path.join(self.paths.log_dir, service_name(mount_dir) + ".log")

    def _service(self, *args: str, timeout: int = 60) -> subprocess.CompletedProcess:
        return run(["service", *args], timeout=timeout)

    # -- root side
    def mode(self) -> str:
        return "service"

    def supports(self, kind: str) -> bool:
        return True

    def _errfile(self, svc: str) -> str:
        return os.path.join(self.paths.run_dir, svc + ".err")

    def _is_nfs(self, mount_dir: str) -> bool:
        try:
            with open(self._script(mount_dir), encoding="utf-8") as f:
                return "\nsu_what=" in f.read()
        except OSError:
            return False

    def in_use(self, mount_dir: str) -> list[str]:
        return [service_name(mount_dir)] if os.path.exists(self._script(mount_dir)) else []

    def install(self, name: str, m: Mount, kind: str, mode: str, label: str,
                flags: list[str], details: dict, rclone_bin: str,
                adopted: bool = False) -> tuple[str, str]:
        """Write one mount's rc.d script; the service is both its start and stop handle."""
        svc = service_name(m.dir)
        os.makedirs(self.paths.rc_dir, exist_ok=True)
        os.makedirs(self.paths.log_dir, mode=0o755, exist_ok=True)
        if kind == "nfs":
            text = nfs_script_text(svc, self._script(m.dir), name, m, details,
                                   self._pidfile(svc), self._logfile(m.dir),
                                   self._errfile(svc))
        else:
            conn = c.read_connection(self.paths, name)
            text = rc_script_text(svc, self._script(m.dir), name, m, label, rclone_bin, flags,
                                  self._pidfile(svc), self._logfile(m.dir), kind, conn.host,
                                  conn.port, self.paths.conf(name))
        write_file(self._script(m.dir), text, 0o755)
        logfile = self._logfile(m.dir)
        if not os.path.exists(logfile):
            write_file(logfile, "", 0o644)
        return svc, svc

    def remove(self, mount_dir: str) -> str:
        """Stop the service and delete its script, log and folder. Returns why the folder
        is still there ("" when it's gone)."""
        svc = service_name(mount_dir)
        nfs = self._is_nfs(mount_dir)
        if os.path.exists(self._script(mount_dir)):
            self._service(svc, "onestop", timeout=240 if nfs else 90)
        if is_mounted(mount_dir):
            # Through timeout: an umount stuck on a server that's gone can't be waited for
            run(["timeout", "60", "umount", "-N", mount_dir] if nfs
                else ["umount", "-f", mount_dir], timeout=70 if nfs else 20)
        for path in (self._script(mount_dir), self._pidfile(svc), self._logfile(mount_dir),
                     self._errfile(svc)):
            remove_file(path)
        return remove_mount_folder(mount_dir)

    def allow_fuse(self) -> None:
        """Root may mount anywhere here."""

    def reload(self) -> None:
        """rc.d reads the scripts each time; nothing to reload."""

    def activate(self, kind: str, mode: str,
                 mounts: list[tuple[Mount, tuple[str, str]]]) -> list[str]:
        """(Re)start each mount with its new script. A mount with something open in it
        can't be unmounted: it keeps running with its old settings, and its folder is
        returned, until it's unmounted."""
        busy = []
        for m, (svc, _) in mounts:
            if is_mounted(m.dir):
                umount = ["umount", m.dir]
                if kind == "nfs":
                    umount = ["timeout", "15", *umount]
                code = run(umount, timeout=20).returncode
                # 124: no answer from the NFS server, so not busy; onestop drops the mount
                if code not in (0, 124) and is_mounted(m.dir):
                    busy.append(m.dir)
                    continue
            self._service(svc, "onestop", timeout=240 if kind == "nfs" else 90)
            self._service(svc, "onestart")
        return busy

    def set_network_hook(self, name: str, host: str, port: int, dirs: list[str],
                         starts: list[str], stops: list[str], kind: str,
                         eager: list[str] = ()) -> None:
        """None: the services watch their server themselves."""

    def mount_soon(self, dirs: list[str]) -> None:
        """Nothing to do: every mount is an always-on service here."""

    def clear_network_hook(self, name: str) -> None:
        pass

    def clear_named_hook(self, filename: str) -> None:
        pass

    def has_named_hook(self, filename: str) -> bool:
        return False

    def reload_network_hooks(self) -> None:
        pass

    def finish(self) -> None:
        pass

    def logs(self, mount_dir: str, lines: int = 80, short: bool = False) -> str:
        return tail(self._logfile(mount_dir), lines)

    # -- scheduled backups
    def _cron_file(self) -> str:
        return os.path.join(self.paths.cron_dir, "saddle-up-backup")

    def set_backup_schedule(self, calendar: str, cron: str, command: list[str]) -> None:
        """A cron entry (FreeBSD's cron reads /usr/local/etc/cron.d) running as root."""
        os.makedirs(self.paths.cron_dir, exist_ok=True)
        line = " ".join(shlex.quote(a) for a in command)
        write_file(self._cron_file(), "# Generated by Saddle Up: configuration backups\n"
                   "SHELL=/bin/sh\nPATH=/sbin:/bin:/usr/sbin:/usr/bin:/usr/local/sbin:"
                   f"/usr/local/bin\n{cron}\troot\t{line} >/dev/null\n")

    def clear_backup_schedule(self) -> None:
        remove_file(self._cron_file())

    def backup_scheduled(self) -> bool:
        return os.path.exists(self._cron_file())

    # -- user side (the app)
    @staticmethod
    def _running(mount_dir: str) -> bool:
        """Whether an `rclone mount ... <folder> --...` process, or an NFS script's watch
        loop, exists (the supervisor's pid file is root-only, but anyone can list
        processes)."""
        try:
            out = subprocess.run(["ps", "-axww", "-o", "args="], capture_output=True,
                                 text=True, timeout=10)
        except (OSError, subprocess.TimeoutExpired):
            return False
        needle, watch = f" {mount_dir} --", f"/{service_name(mount_dir)} watch"
        return any((" mount " in line and needle in line) or line.rstrip().endswith(watch)
                   for line in out.stdout.splitlines())

    def status(self, mount_dir: str) -> str:
        if not self.in_use(mount_dir):
            return "not-applied"
        if is_mounted(mount_dir):
            return "mounted"
        if self._running(mount_dir):
            # The service keeps trying, but the server answered and said no
            last = tail(self._logfile(mount_dir), 1)
            return "failed" if NFS_FAILED in last or "Fatal error" in last else "connecting"
        if "Fatal error" in tail(self._logfile(mount_dir), 5):
            return "failed"
        return "off"

    def _user_service(self, action: str, mount_dir: str) -> None:
        cmd = ["service", service_name(mount_dir), action]
        if os.geteuid() != 0:
            elevate = self.elevate
            if not shutil.which(elevate):
                elevate = next((e for e in ("sudo", "pkexec", "doas") if shutil.which(e)), "")
            if not elevate:
                raise RuntimeError("Starting or stopping a mount needs root: install sudo "
                                   "or polkit (pkexec).")
            cmd = [elevate, *cmd]
        # sudo asks for the password on the terminal, so only the output is captured
        try:
            out = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                 text=True, timeout=120)
        except subprocess.TimeoutExpired:
            raise RuntimeError(f"service {action} didn't finish in time; check the "
                               "mount's log") from None
        if out.returncode != 0:
            raise RuntimeError(out.stderr.strip() or f"service {action} failed")

    def start(self, mount_dir: str) -> None:
        self._user_service("onestart", mount_dir)

    def stop(self, mount_dir: str) -> None:
        self._user_service("onestop", mount_dir)

    def user_logs(self, mount_dir: str) -> str:
        return tail(self._logfile(mount_dir), 80).strip()
