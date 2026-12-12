"""Compare two open transit ledgers across one power cut in a private Debian guest."""

import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import shutil
import signal
import subprocess
import tempfile
import time

import pycdlib

CONFIG = """#cloud-config
package_update: false
package_upgrade: false
ssh_pwauth: false
disable_root: true
ssh_genkeytypes: []
bootcmd:
  - [ bash, -ec, "mkdir -p /mnt/knp-ledger && mount -o ro,exec /dev/sr0 /mnt/knp-ledger && bash /mnt/knp-ledger/probe" ]
"""
GUEST = r"""#!/bin/bash
set -euo pipefail
exec >/dev/ttyS0 2>&1
trap 'echo KNP_LEDGER_FAILED' ERR
base=/var/lib/knp-ledger-cut
seed=/mnt/knp-ledger
user=(setpriv --reuid=65534 --regid=65534 --clear-groups --no-new-privs)
if [[ ! -e "$base" ]]; then
    install -d -o 65534 -g 65534 -m 0700 "$base"
    systemctl mask systemd-networkd-wait-online.service
    # Only the empty directory and boot configuration are synced here.
    # After the writes begin all signalling stays on tmpfs or the serial port.
    sync
    "${user[@]}" "$seed/exact" debit >/run/knp-exact &
    a=$!
    "${user[@]}" "$seed/reserved" debit >/run/knp-reserved &
    b=$!
    while [[ ! -s /run/knp-exact || ! -s /run/knp-reserved ]]; do
        kill -0 "$a"
        kill -0 "$b"
        sleep 0.01
    done
    read -r exact </run/knp-exact
    read -r reserved </run/knp-reserved
    kill -0 "$a"
    kill -0 "$b"
    printf 'KNP_LEDGER_READY [%s,%s]\n' "$exact" "$reserved"
    wait "$a" "$b"
    exit 1
else
    exact=$("${user[@]}" "$seed/exact" reopen)
    reserved=$("${user[@]}" "$seed/reserved" reopen)
    printf 'KNP_LEDGER_REOPENED [%s,%s]\n' "$exact" "$reserved"
    systemctl --no-block poweroff
fi
"""


def digest(path):
    if not path.is_file():
        raise ValueError("the VM fixture requires regular input files")
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def seed(work, args):
    files = {"exact": args.exact, "reserved": args.reserved}
    for name, value in {
        "probe": GUEST,
        "user-data": CONFIG,
        "meta-data": "instance-id: knp-ledger-cut\nlocal-hostname: knp-ledger-test\n",
        "network-config": "version: 2\nethernets: {}\n",
    }.items():
        files[name] = work / name
        files[name].write_text(value)
    iso = pycdlib.PyCdlib()
    iso.new(interchange_level=3, rock_ridge="1.09", vol_ident="CIDATA")
    try:
        for index, (name, path) in enumerate(files.items()):
            iso.add_file(str(path), iso_path=f"/ENTRY{index:02}.DAT;1", rr_name=name,
                         file_mode=0o100555 if name in ("exact", "reserved") else 0o100444)
        iso.write(str(work / "seed.iso"))
    finally:
        iso.close()


def boot(work, args, *, cut):
    marker = "KNP_LEDGER_READY " if cut else "KNP_LEDGER_REOPENED "
    console = work / ("debit.log" if cut else "reopen.log")
    console.write_bytes(b"")
    command = [
        args.qemu, "-no-user-config", "-nodefaults", "-L", args.firmware, "-bios", args.bios,
        "-accel", "kvm", "-machine", "q35", "-cpu", "host", "-smp", "1", "-m", "768",
        "-display", "none", "-monitor", "none", "-nic", "none", "-no-reboot",
        "-serial", f"file:{console.name}",
        "-drive", "file=guest.qcow2,format=qcow2,if=virtio,cache=none",
        "-drive", "file=seed.iso,media=cdrom,format=raw,readonly=on",
        "-sandbox", "on,obsolete=deny,elevateprivileges=deny,spawn=deny,resourcecontrol=deny",
    ]
    with subprocess.Popen(command, cwd=work, stdin=subprocess.DEVNULL) as child:
        try:
            deadline = time.monotonic() + 210
            while time.monotonic() < deadline:
                output = console.read_text(encoding="utf-8", errors="replace")
                if "KNP_LEDGER_FAILED" in output:
                    raise RuntimeError("guest ledger check failed")
                for line in output.splitlines(keepends=True):
                    if line.startswith(marker) and line.endswith("\n"):
                        if cut:
                            child.kill()
                        expected = -signal.SIGKILL if cut else 0
                        if child.wait(timeout=45) != expected:
                            raise RuntimeError("unexpected QEMU exit status")
                        return json.loads(line.removeprefix(marker))
                if child.poll() is not None:
                    raise RuntimeError(f"guest stopped before {marker}")
                time.sleep(0.02)
            raise TimeoutError(f"guest did not report {marker}")
        finally:
            if child.poll() is None:
                child.kill()
                child.wait()


def verify(live, reopened):
    expected_live = [{"mode": mode, "live": [160, 304]} for mode in ("exact", "reserved")]
    expected_reopened = [
        {"mode": mode, "recovered": counts, "remaining": 66000 - sum(counts),
         "limit": 66000, "daily_and_monthly_rejected_over_limit": True}
        for mode, counts in [("exact", [160, 304]), ("reserved", [32778, 32772])]
    ]
    if live != expected_live or reopened != expected_reopened:
        raise RuntimeError("unexpected live debits, recovered counters or quota decisions")
    return sum(reopened[1]["recovered"]) - sum(live[1]["live"])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("base", "exact", "reserved", "qemu", "bios", "firmware", "scratch"):
        parser.add_argument("--" + name, type=lambda s: Path(s).resolve(strict=True), required=True)
    parser.add_argument("--base-sha256", required=True, help="trusted standalone Debian genericcloud digest")
    args = parser.parse_args()
    if os.geteuid() == 0:
        parser.error("run the lab as an ordinary user")
    os.umask(0o077)
    net = Path(__file__).resolve().parents[2]
    policy = net / "crates/keystone-policy"
    sources = [Path(__file__), net / "Cargo.lock", policy / "Cargo.toml",
               policy / "examples/ledger_cut.rs", policy / "src/accounting.rs",
               policy / "src/accounting/reservations.rs"]
    inputs = {path.name: path for path in sources}
    inputs.update(base=args.base, exact=args.exact, reserved=args.reserved, qemu=args.qemu, bios=args.bios)
    hashes = {name: digest(path) for name, path in inputs.items()}
    if hashes["base"] != args.base_sha256 or hashes["exact"] == hashes["reserved"]:
        parser.error("check the guest digest and the two distinct probe builds")
    with tempfile.TemporaryDirectory(dir=args.scratch, prefix="knp-ledger-") as directory:
        work = Path(directory)
        disk = work / "guest.qcow2"
        shutil.copyfile(args.base, disk)
        if digest(disk) != args.base_sha256:
            raise RuntimeError("guest copy digest mismatch")
        seed(work, args)
        live = boot(work, args, cut=True)
        reopened = boot(work, args, cut=False)
        extra = verify(live, reopened)
    if hashes != {name: digest(path) for name, path in inputs.items()}:
        raise RuntimeError("inputs changed during the test")
    print(json.dumps({
        "finished_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "sha256": hashes, "guest": "Debian amd64, KVM, q35, 768 MiB, 1 vCPU, no NIC, sandbox on",
        "power_cuts": 1, "live": live, "reopened": reopened,
        "unused_credit_charged_bytes": extra,
    }, indent=2))


if __name__ == "__main__":
    main()
