#!/usr/bin/env python3
"""Deploy this checkout's relay and helper code to the copies running on this server.

    python3 sync_local.py            # copy files and record MANIFEST.json
    python3 sync_local.py --restart  # ...then restart the relay and console services

bundle/*.py -> /opt/tg-bark-relay, control.py + login_bridge.py -> /opt/tg-bark-console-agent.
Every file is compiled before anything is replaced, and copies are atomic.
"""
import argparse
import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))
from install_remote import AGENT_FILES, RELAY_FILES, UNIT_FILES, release_version, write_manifests  # noqa: E402

RELAY = Path("/opt/tg-bark-relay")
AGENT = Path("/opt/tg-bark-console-agent")
HEALTH = Path("/run/tg-bark-relay/health.json")
UNITS = Path("/etc/systemd/system")


def plan():
    return ([(ROOT / "bundle" / n, RELAY / n) for n in RELAY_FILES]
            + [(ROOT / n, AGENT / n) for n in AGENT_FILES])


def copy_atomic(source, target):
    fd, tmp = tempfile.mkstemp(prefix="." + target.name + ".", dir=target.parent)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(source.read_bytes())
            f.flush()
            os.fsync(f.fileno())
        os.chmod(tmp, 0o644)
        os.replace(tmp, target)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def git_revision():
    try:
        out = subprocess.run(["git", "-C", str(ROOT), "rev-parse", "--short", "HEAD"],
                             capture_output=True, text=True, timeout=10)
        return out.stdout.strip() or None
    except (OSError, subprocess.TimeoutExpired):
        return None


def systemctl(*args, timeout=60):
    subprocess.run(["systemctl", *args], check=True, timeout=timeout)


def main_pid():
    out = subprocess.run(["systemctl", "show", "tg-bark-relay.service", "-p", "MainPID", "--value"],
                         capture_output=True, text=True, timeout=10)
    return int(out.stdout.strip() or 0)


def wait_relay_healthy(previous_pid, seconds=150):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        pid = main_pid()
        try:
            health = json.loads(HEALTH.read_text())
        except (OSError, ValueError):
            health = {}
        if pid and pid != previous_pid and health.get("pid") == pid and health.get("rpc_status") == "ok":
            return pid
        time.sleep(1)
    raise SystemExit("tg-bark-relay did not report healthy within %ss" % seconds)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--restart", action="store_true", help="restart services after syncing")
    args = parser.parse_args(argv)
    if os.geteuid() != 0:
        raise SystemExit("run as root")
    pairs = plan()
    for source, _ in pairs:
        compile(source.read_text(), str(source), "exec")
    changed = []
    for source, target in pairs:
        if not target.exists() or target.read_bytes() != source.read_bytes():
            changed.append(str(target))
        copy_atomic(source, target)
    units_changed = []
    for name in UNIT_FILES:
        source, target = ROOT / "bundle" / name, UNITS / name
        if not target.exists() or target.read_bytes() != source.read_bytes():
            copy_atomic(source, target)
            units_changed.append(name)
    if units_changed:
        systemctl("daemon-reload")
        changed.extend(str(UNITS / n) for n in units_changed)
    version = write_manifests(git_revision())
    print("release %s (%s); fingerprint %s; updated: %s"
          % (release_version() or "unknown", git_revision() or "no git", version, ", ".join(changed) or "nothing"))
    if args.restart:
        previous = main_pid()
        systemctl("--no-block", "restart", "tg-bark-relay.service")
        print("relay healthy, pid %s" % wait_relay_healthy(previous))
        systemctl("restart", "tg-bark-console-agent.service", "tg-bark-console.service")
        print("console restarted")


if __name__ == "__main__":
    main()
