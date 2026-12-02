"""Hard-stop and restart a disposable Debian NoCloud guest during a portable install."""

import argparse
import hashlib
import json
import shutil
import signal
import subprocess
import tempfile
import time
from pathlib import Path

import pycdlib

GUEST = """#!/bin/bash
set -euo pipefail
exec >/dev/ttyS0 2>&1
trap 'echo KNP_UPDATE_GUEST_FAILED' ERR
base=/var/lib/knp-update-fixture
seed=/mnt/knp-update-seed
store=$base/store
node=$seed/node
user=(setpriv --reuid=65534 --regid=65534 --clear-groups)
status() { "${user[@]}" "$node" update status --store "$store"; }
install_candidate() { "${user[@]}" "$node" update install --store "$store" --artifact "$1" --manifest "$2"; }
if test ! -f /var/lib/knp-update-first-boot; then
    install -d -o 65534 -g 65534 -m 0700 "$base"
    "${user[@]}" "$node" update init --store "$store" --policy "$seed/channel" --policy-sha256 "$(cat "$seed/pin")"
    install_candidate "$seed/small" "$seed/six"
    cp "$seed/small" "$base/large"
    truncate -s 64M "$base/large"
    chmod 644 "$base/large"
    touch /var/lib/knp-update-first-boot
    # The disposable guest has no NIC. Skip its offline boot wait on restart.
    systemctl mask systemd-networkd-wait-online.service
    sync
    "${user[@]}" "$node" update install --store "$store" --artifact "$base/large" --manifest "$seed/seven" &
    writer=$!
    staged="$store/slot-a/keystone-node"
    while ! test -s "$staged"; do kill -0 "$writer"; done
    kill -STOP "$writer"
    while ! grep -q '^State:[[:space:]]*T' "/proc/$writer/status"; do kill -0 "$writer"; done
    bytes=$(stat -c %s "$staged")
    [[ $bytes -gt 0 && $bytes -lt 67108864 && $(readlink "$store/current") == ./slot-b ]]
    echo "KNP_UPDATE_CUT_READY $bytes"
    sleep infinity
else
    status | python3 -c 'import json,sys; v=json.load(sys.stdin); assert v["version_floor"] == 6 and v["selection_checkpointed"]'
    "${user[@]}" "$store/current/keystone-node"
    install_candidate "$base/large" "$seed/seven"
    status | python3 -c 'import json,sys; v=json.load(sys.stdin); assert v["version_floor"] == 7 and v["selection_checkpointed"]'
    "${user[@]}" "$store/current/keystone-node"
    echo KNP_UPDATE_RESTART_VERIFIED
    systemctl --no-block poweroff
fi
"""


def seed(work, args):
    config = """#cloud-config
package_update: false
package_upgrade: false
ssh_pwauth: false
disable_root: true
ssh_genkeytypes: []
bootcmd:
  - [ bash, -ec, "mkdir -p /mnt/knp-update-seed && mount -o ro,exec /dev/sr0 /mnt/knp-update-seed && bash /mnt/knp-update-seed/probe" ]
"""
    files = {
        "probe": GUEST,
        "user-data": config,
        "meta-data": "instance-id: knp-update-cut-fixture\nlocal-hostname: knp-update-test\n",
        "network-config": "version: 2\nethernets: {}\n",
    }
    sources = {}
    for name, value in files.items():
        path = work / name
        path.write_text(value)
        sources[name] = path
    for name in ("small", "six", "seven", "channel", "pin"):
        sources[name] = args.inputs / name
    sources["node"] = args.binary
    iso = pycdlib.PyCdlib()
    iso.new(interchange_level=3, rock_ridge="1.09", vol_ident="CIDATA")
    try:
        for index, (name, src) in enumerate(sources.items()):
            iso.add_file(
                str(src),
                iso_path=f"/ENTRY{index:02}.DAT;1",
                rr_name=name,
                file_mode=0o100555 if name == "node" else 0o100444,
            )
        iso.write(str(work / "seed.iso"))
    finally:
        iso.close()


def boot(args, work, marker):
    console = work / "console"
    console.write_bytes(b"")
    cmd = [
        str(args.qemu),
        "-accel",
        "kvm",
        "-m",
        "1024",
        "-smp",
        "2",
        "-cpu",
        "host",
        "-display",
        "none",
        "-monitor",
        "none",
        "-nic",
        "none",
        "-no-reboot",
        "-serial",
        f"file:{console}",
        "-drive",
        f"file={work / 'guest.qcow2'},format=qcow2,if=virtio,cache=none",
        "-cdrom",
        str(work / "seed.iso"),
    ]
    if args.firmware:
        cmd.extend(["-L", str(args.firmware)])
    with subprocess.Popen(cmd) as child:
        try:
            until = time.monotonic() + 180
            while time.monotonic() < until:
                output = console.read_bytes().decode(errors="replace")
                for line in output.splitlines():
                    if line.startswith(marker):
                        return line
                if "KNP_UPDATE_GUEST_FAILED" in output or child.poll() is not None:
                    raise RuntimeError(
                        f"guest failed waiting for {marker}: {output[-1800:]}"
                    )
                time.sleep(0.1)
            raise TimeoutError(f"guest did not reach {marker}: {output[-1800:]}")
        finally:
            if child.poll() is None:
                child.send_signal(signal.SIGKILL)
                child.wait()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--base", required=True, type=Path, help="Debian amd64 genericcloud qcow2"
    )
    parser.add_argument(
        "--inputs", required=True, type=Path, help="export_power_cut_inputs output"
    )
    parser.add_argument("--binary", required=True, type=Path)
    parser.add_argument("--qemu", type=Path, default=Path("qemu-system-x86_64"))
    parser.add_argument("--firmware", type=Path)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp)
        # Clone the image so every write and the hard power cut affect our copy only.
        shutil.copyfile(args.base, work / "guest.qcow2")
        seed(work, args)
        cut = boot(args, work, "KNP_UPDATE_CUT_READY ")
        count = int(cut.split()[1])
        if not 0 < count < 64 * 1024 * 1024:
            raise RuntimeError("guest did not confirm a partial copy")
        boot(args, work, "KNP_UPDATE_RESTART_VERIFIED")
        with args.binary.open("rb") as f:
            binary_sha256 = hashlib.file_digest(f, "sha256").hexdigest()
        print(
            json.dumps(
                {
                    "binary_sha256": binary_sha256,
                    "staged_bytes_at_cut": count,
                    "prior_floor_after_guest_restart": 6,
                    "retried_floor": 7,
                }
            )
        )


if __name__ == "__main__":
    main()
