import argparse
import os
import shutil
import tempfile
from pathlib import Path

import pycdlib

parser = argparse.ArgumentParser(
    description="Build a private Debian or Fedora NoCloud ISO containing the KNP VM acceptance fixture"
)
parser.add_argument("--binary", type=Path, required=True)
guest = parser.add_mutually_exclusive_group(required=True)
guest.add_argument("--offline-debs", type=Path, help="Debian 13 offline dependency directory")
guest.add_argument("--fedora-cloud", action="store_true", help="Fedora 45 Cloud with SELinux enforcing")
parser.add_argument("--output", type=Path, required=True)
scenarios = parser.add_mutually_exclusive_group()
scenarios.add_argument("--check-boot-lockdown", action="store_true")
scenarios.add_argument("--check-managed-underlay", action="store_true",
                       help="test dynamic DHCP/RA on two isolated links; needs dnsmasq-base debs")
scenarios.add_argument("--check-network-manager", action="store_true",
                       help="exercise NetworkManager, resolved, GTK and the system guard in the guest")
scenarios.add_argument("--check-fixed-network-manager", action="store_true",
                       help="reapply and reconnect a fixed NetworkManager profile on Fedora Cloud")
args = parser.parse_args()
if args.fedora_cloud and (args.check_managed_underlay or args.check_network_manager):
    parser.error("the dynamic and GTK scenarios require the Debian offline packages")
if args.check_fixed_network_manager and not args.fedora_cloud:
    parser.error("--check-fixed-network-manager requires --fedora-cloud")
repo = Path(__file__).resolve().parent
output = args.output
if output.exists() or output.is_symlink():
    parser.error("use a new seed filename")
guest_flag = " --fedora-cloud" if args.fedora_cloud else ""
with tempfile.TemporaryDirectory() as d:
    base = Path(d)
    for fname in (
        "cli_lab.py",
        "full_ip_lab.py",
        "internet_fixture.py",
        "ip_gateway.py",
        "netns_lab.py",
        "network_status.py",
        "system_client.py",
        "system_gui.py",
        "vm_system_gui_lab.py",
        "vm_network_manager.py",
        "vm_system_lab.py",
        "vm_managed_underlay.py",
        "keystone-system-guard.service",
        "keystone-system-client.service",
        "keystone-system-lockdown.service",
        "keystone-system-restore.service",
    ):
        shutil.copyfile(repo / fname, base / fname)
    shutil.copyfile(args.binary, base / "keystone-node")
    if args.fedora_cloud:
        (base / "knp-fedora-cloud").touch()
    else:
        debs = sorted(args.offline_debs.glob("*.deb"))
        if not debs:
            parser.error("--offline-debs must contain Debian amd64 nftables and required dependencies")
        for f in debs:
            shutil.copyfile(f, base / f.name)
    (base / "meta-data").write_text(
        "instance-id: knp-system-scope-test\nlocal-hostname: knp-system-test\n"
    )
    (base / "network-config").write_text("version: 2\nethernets: {}\n")
    if args.check_managed_underlay:
        (base / "knp-managed-underlay").write_text("disconnected QEMU guest test\n")
    if args.check_network_manager:
        (base / "knp-nm-acceptance").write_text("disconnected managed QEMU guest test\n")
    if args.check_fixed_network_manager:
        (base / "knp-fixed-nm-acceptance").write_text("fixed profile only\n")
    if args.check_boot_lockdown:
        (base / "knp-boot-proof.service").write_text(f"""[Unit]
Description=Keystone isolated reboot acceptance probe
Wants=network-pre.target
After=network-pre.target
Before=multi-user.target

[Service]
Type=oneshot
ExecStart=/usr/bin/python3 /usr/local/lib/keystone/vm_system_lab.py --boot-lockdown{guest_flag}
ExecStartPost=/usr/bin/echo KNP_VM_BOOT_FINISHED=0
ExecStopPost=/usr/bin/systemctl --no-block poweroff
StandardOutput=tty
StandardError=tty
TTYPath=/dev/ttyS0

[Install]
WantedBy=multi-user.target
""")
    (base / "user-data").write_text("""#cloud-config
package_update: false
package_upgrade: false
ssh_pwauth: false
disable_root: true
ssh_genkeytypes: []
runcmd:
  - [ bash, -c, 'mkdir -p /mnt/knp-seed && mount -o ro /dev/sr0 /mnt/knp-seed && bash /mnt/knp-seed/test.sh || { echo KNP_VM_BOOTSTRAP_FAILED >/dev/ttyS0; systemctl --no-block poweroff; }' ]
""")
    (base / "test.sh").write_text("""#!/bin/bash
set -euxo pipefail
systemctl stop serial-getty@ttyS0.service || true
log=/run/keystone-vm-acceptance.log
exec >"$log" 2>&1
finish() {
  rc=$?
  set +ex
  echo "KNP_VM_FINISHED=$rc"
  cat "$log" >/dev/ttyS0
  systemd-run --quiet --on-active=5s systemctl --no-block poweroff || systemctl --no-block poweroff
}
trap finish EXIT
mountpoint -q /mnt/knp-seed
systemd-detect-virt --vm --quiet
guest=()
if test -f /mnt/knp-seed/knp-fedora-cloud; then
  . /etc/os-release
  test "$ID" = fedora && test "$VERSION_ID" = 45 || exit 1
  test "$(getenforce)" = Enforcing
  guest=(--fedora-cloud)
else
  dpkg -i /mnt/knp-seed/*.deb
fi
id keystone-tunnel >/dev/null 2>&1 || useradd --system --no-create-home --user-group keystone-tunnel
install -d /usr/local/lib/keystone
install -m755 /mnt/knp-seed/keystone-node /usr/local/bin/keystone-node
install -m755 /mnt/knp-seed/*.py /usr/local/lib/keystone/
install -m644 /mnt/knp-seed/*.service /etc/systemd/system/
if (( ${#guest[@]} )); then
  restorecon /usr/local/bin/keystone-node
  restorecon -R /usr/local/lib/keystone
  for unit in /mnt/knp-seed/*.service; do restorecon "/etc/systemd/system/${unit##*/}"; done
  systemctl start systemd-networkd.service
fi
sha256sum /usr/local/bin/keystone-node
systemctl daemon-reload
set +x
if test -f /mnt/knp-seed/knp-boot-proof.service; then
  systemctl enable keystone-system-lockdown.service knp-boot-proof.service
  echo KNP_VM_REBOOT_DEFERRED >>"$log"
  cat "$log" >/dev/ttyS0
  systemd-run --quiet --on-active=5s systemctl --no-block reboot
  trap - EXIT
  exit 0
fi
if test -f /mnt/knp-seed/knp-managed-underlay; then
  /usr/bin/python3 /usr/local/lib/keystone/vm_managed_underlay.py
  exit 0
fi
# Keep confined utilities from inheriting a writable descriptor to the private log.
/usr/bin/python3 /usr/local/lib/keystone/vm_system_lab.py "${guest[@]}" 2>&1 | cat || {
  systemctl status keystone-system-{guard,client} --no-pager || true
  journalctl -u keystone-system-guard -u keystone-system-client --no-pager -n 40 || true
  exit 1
}
""")
    iso = pycdlib.PyCdlib()
    iso.new(interchange_level=3, rock_ridge="1.09", vol_ident="CIDATA")
    for index, f in enumerate(sorted(base.iterdir())):
        iso.add_file(os.fspath(f), iso_path=f"/ENTRY{index:02}.DAT;1", rr_name=f.name)
    iso.write(os.fspath(output))
    iso.close()
