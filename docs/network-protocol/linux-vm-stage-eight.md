# Stage eight · Dedicated Linux guest

The [worker unit](../../net/platforms/linux/keystone-system-client.service) now gets a private device tree with the guest's `/dev/net/tun` bound back for read/write access. The guard still creates `ks0` for the worker account, owns routing and requires VM detection. The worker requests read-only kernel tunables and cgroups, hides other users' processes and restricts namespace and mount operations. [systemd execution controls](https://manpages.debian.org/trixie/systemd/systemd.exec.5.en.html) · [Device access](https://manpages.debian.org/trixie/systemd/systemd.resource-control.5.en.html)

The [guest fixture](../../net/platforms/linux/vm_system_lab.py) checks the running worker's four UIDs, capability masks, no-new-privileges flag and seccomp mode. It checks for a distinct `/dev`, the same TUN device, no top-level block devices and read-only `/proc/sys` and `/sys/fs/cgroup`. It repeats these observations after a guard restart and automatic worker replacement. A seccomp mode check alone cannot establish every filter rule.

## Disconnected checks on 12 December 2026

Bazzite 45.20261207 hosted Debian 13.8 with kernel 6.12.121+deb13-cloud-amd64, systemd 257.13 and NetworkManager 1.52.1. All three table rows used the [recovered Rust worker](verification-stage-eight.md#12-december-2026--recovery) from `cf5a129c52bc6eb5af110ac629b981176fdaeda9`. Each QEMU/KVM snapshot had two CPUs, 1,440 MiB RAM and `-nic none`. Reproduce with the [guest seed instructions](../../net/platforms/linux/README.md#qemu-vm-acceptance) and [offline dependencies](linux-stage-seven.md#disconnected-guest-acceptance). Use separate seeds for `--check-network-manager` and `--check-boot-lockdown`.

| Guest run | Capture received | Socket drops | Result |
| --- | ---: | ---: | --- |
| Baseline NetworkManager | 739 | 0 | Terminal status 0, fixed profile reconnected, routes and resolver restored |
| Baseline boot | 34 | 0 | Reboot receipt confirmed lockdown before `network-pre.target` |
| Isolated worker, NetworkManager | 739 | 0 | QEMU and guest status 0, all three worker isolation checks passed |

Both NetworkManager guests exercised GTK start, pause, canceled restoration and confirmed restoration. The fixed profile reconnected, protected traffic resumed on both address families, and unit removal preserved the profile file and worker state directory. The observer saw no direct application or DNS control packets during protected phases. The boot run exercised the unchanged lockdown unit separately.

The guest's temporary Polkit rule authorizes specific test actions. Physical roaming, suspend, interactive administrator authentication and whole-host Bazzite protection remain unverified. Keep system integration confined to a dedicated VM.

The same NetworkManager and worker isolation test was repeated with [c6042ed](https://github.com/pluseight8/keystone/commit/c6042edd02be118abd5110215c30317489f33115) after the dependency update. QEMU and the guest returned zero. The observer received 738 frames and dropped none. All three running-worker checks, restart, reconnect, GTK, protected traffic, DNS, restoration and removal assertions passed.

## Fedora Cloud 45

The [Fedora 45 key](https://fedoraproject.org/security/) fingerprint was `4F50A6114CD5C6976A7F1179655A4B02F577861E`. We checked the [signed checksum](https://dl.fedoraproject.org/pub/fedora/linux/releases/45/Cloud/x86_64/images/Fedora-Cloud-45-1.4-x86_64-CHECKSUM) with the matching distribution key using gpgv. Fedora Cloud Base Generic 45-1.4 x86-64 had SHA-256 `50bdc5e70f6a24f540932d15411c1c6ae9fcfa40fb990d876d83c5cc823b2ad0`. The guest supplied kernel 7.2.11-300.fc45.x86_64, systemd 262 and the required networking packages. No external NIC, extra RPM, host policy change or physical system installation was used.

### Resolver labels

The guard mounts replacement resolver and NSS files from a private runtime directory. In a [controlled comparison](evidence/fedora-labels-stage-eight.jsonl), both appeared as `var_run_t` while mounted. Network checks still passed, yet the guest journal reported 28 SELinux denials for `resolv.conf` and 21 for `nsswitch.conf`. After copying the destination labels onto just the two temporary files with [chcon --reference](https://www.man7.org/linux/man-pages/man1/chcon.1.html), the guest observed `net_conf_t` and `etc_t` respectively before, during and after protection, including a guard restart. The second journal query returned no matching denials. These counts cover available journal entries through the query time only.

The pair used an adapted Fedora fixture from ccd18d9, with identical observer code and output through a pipe in both runs. An earlier diagnostic had let confined tools inherit a descriptor to the private test log, resulting in unrelated log denials. The pair changed only the handling of the two runtime copies. The maintained guard additionally compares the resulting extended attributes with their targets before mounting. Failure leaves lockdown in place. The original resolver, NSS files, credentials, parent directory and policy retain their labels.

### Repeat the tests

Use the [NoCloud prerequisites](../../net/platforms/linux/README.md#qemu-vm-acceptance), a verified image in `image`, the worker in `bin` and private output storage. Run the following in Bash. Do not mount the ISO on a machine that you use for regular work. It contains privileged provisioning commands for this disposable VM only.

```bash
set -euo pipefail
umask 077
out=$(mktemp -d)
for scenario in lifecycle boot; do
  flags=()
  if [[ $scenario == boot ]]; then flags=(--check-boot-lockdown); fi
  python3 net/platforms/linux/vm_seed.py --fedora-cloud --binary "$bin" \
    --output "$out/$scenario.iso" "${flags[@]}"
  timeout -k 5 520 qemu-system-x86_64 -no-user-config -nodefaults -accel kvm \
    -machine q35 -cpu host -smp 2 -m 1440 -display none -monitor none -serial stdio \
    -nic none -snapshot -drive "file=$image,if=virtio,format=qcow2" \
    -drive "file=$out/$scenario.iso,media=cdrom,format=raw,readonly=on" \
    -sandbox on,obsolete=deny,elevateprivileges=deny,spawn=deny,resourcecontrol=deny \
    > "$out/$scenario.log" 2>&1
done
```

Check the logged worker digest, QEMU exit, exactly one matching JSON receipt and the corresponding success marker. Require `KNP_VM_RESULT` followed by `KNP_VM_FINISHED=0` for lifecycle. For boot require `KNP_VM_REBOOT_DEFERRED`, `KNP_VM_BOOT_RESULT` and `KNP_VM_BOOT_FINISHED=0`. Both Fedora results must report Enforcing. Keep serial logs private. The offline guest has no SSH host keys and sshd startup can fail. The lifecycle deliberately exercises refused service starts. A powered-off guest alone establishes no result.

### Integrated runs on the installed worker

All five [independent receipts](evidence/guest-stage-eight.json) use the b5ad524 worker with SHA-256 `52a524232707d0f56170ae9cd10f718d6af3cdc7f97bfc71d1cbf3c6402c1790`. The seed contents were read back to verify the executable and record the precise guest scripts. QEMU 11.1.2 used KVM, a separate snapshot per test and the sandbox options above.

| Guest and scenario | Observations | Coverage |
|---|---|---|
| Fedora lifecycle | 477 received, zero dropped | Enforcing, resolver contexts, restart, worker isolation and explicit restore |
| Fedora boot | 35 received, zero dropped | Enforcing, lockdown before network-pre, both IP families and DNS after restore |
| Debian 13.8 NetworkManager | 738 received, zero dropped | Two dynamic links before protection, fixed reconnect, private GTK and Polkit fixture, restore and removal |
| Debian 13.8 boot | 35 received, zero dropped | Lockdown before network-pre, positive control after restore |
| Debian 13.8 systemd-networkd | Two distinct links | DHCPv4 leases, RA prefixes, both default routes and DNS changes on each link |

During Fedora's live activation, one ordinary IPv4 frame was seen in `lockdown_enabling`, before the harness marked lockdown active. Coverage begins when the filter commits. The protected phases on both guests showed zero direct application or DNS probes. The reboot tests separately cover startup ordering. There is no claim of protection before activation, during initramfs networking or on a physical Bazzite host.

The [Fedora container check](../../net/platforms/linux/fedora/test_guest_seed.py) reads lifecycle, reboot and fixed NetworkManager ISOs back, checks script syntax and executable bytes and requires rejection of incompatible scenarios and reuse of the output path. It leaves boot and network testing to the disconnected guests.

### Fixed NetworkManager profile on Fedora

The [additional scenario](../../net/platforms/linux/vm_network_manager.py) uses the Fedora image's existing NetworkManager and systemd-resolved. Build a fresh lifecycle ISO with both `--fedora-cloud` and `--check-fixed-network-manager` and run it using the same snapshot procedure. It uses no GTK authorization rule. The guest verifies the fixed profile and resolver labels after reapplying the profile, disconnecting the virtual device and reactivating the profile. It also checks refusal of a restoration request from an unrelated account.

The [fixed profile run and baseline](evidence/fedora-fixed-stage-eight.jsonl) received 578 and 460 frames respectively with zero capture drops. The fixed profile disconnected with `nmcli device disconnect under0`. Both address families stopped delivering and then recovered. Enforcing, both service restarts and explicit restoration passed.

**Original fallback failure.** [Two separate controls](evidence/fedora-reconnect-controls-stage-eight.jsonl) that deactivated just the connection each failed the same strict capture check with two unexpected IPv4 frames. The diagnostic replay identified both as UDP 68 to 67 and recorded NetworkManager automatically selecting another wired profile and starting DHCPv4. This is consistent with the distinction between connection and device operations in the [nmcli manual](https://networkmanager.pages.freedesktop.org/NetworkManager/NetworkManager/nmcli.html). The fixed-device test alone did not cover this case.

A [repeat with the integrated scripts](evidence/guest-managed-stage-eight.json) verified the installed worker, the exact launcher and both test modules against the input media. The fixed Fedora scenario observed 584 frames and Debian NetworkManager observed 752. Neither dropped any frames at the capture socket. Both reported recovery, verified the three worker isolation checks and restored the original routes and resolver. These runs precede any further work on automatic fallback.

### Blocking unapproved reconfiguration on the fixed interface

The VM guard now installs an additional [nftables netdev egress chain](https://netfilter.org/projects/nftables/manpage.html) on the configured Ethernet interface. Both tables are created in the same transaction. The new chain requires the same worker UID and numeric transport endpoints. ARP and limited IPv6 neighbor discovery are allowed. A DHCP counter distinguishes an attempted profile switch from a test where NetworkManager never tried. The boot unit continues to apply an independent IP lockdown before interface setup.

The guard records a random ownership label shared by the tables and checks a digest of their stateless rules at restart. A missing table or mismatched digest prevents resumption. Explicit restoration verifies the ownership labels before removing both tables. An older state only claims its original IP table. The profile requires static connectivity and guest support for egress filtering. Keep a console available.

In the [new disconnected trials](evidence/guest-egress-stage-eight.json), Fedora NetworkManager 1.58.1 attempted a different wired profile after the fixed connection was deactivated. The filter counted two denied DHCP requests. During that interval the capture saw one neighbor discovery frame, no unexpected IP frames and no DNS probes. Both IP families worked again after the approved profile returned. The original packet assertions were unchanged. The additional device-disconnect test also passed. Fedora remained Enforcing, receiving 667 frames with no observer drops. One ordinary IPv6 frame appeared during live activation before the active marker. The Debian 13.8 run including GTK, NetworkManager 1.52.1, service restarts and restoration observed 738 frames and no drops.

These trials keep the same virtual Ethernet device. They do not cover removal and replacement of that device, a roaming Wi-Fi client, DHCP renewal during normal operation or a change to the host firewall. The system service stays restricted to the disposable VM.

### Repeat with the restored-device build

[Four disconnected snapshots](evidence/guest-device-id-stage-eight.json) exercised the worker from 687a21f, SHA-256 `1cd55a7c31308c77faf51db0812d319e196a814a79fa908e47732a9428325cf0`. The test read the embedded worker back from each ISO and checked the system client, service and lifecycle scripts against the checkout. The NetworkManager scenarios observed 656 frames on Fedora and 745 on Debian. During live activation Debian recorded one ARP frame. Fedora remained Enforcing and denied two automatic DHCP requests. Both guests recovered their fixed profile, retained isolation on both service restarts and restored the resolver and routes.

The two separate reboot cases recorded 34 and 35 frames on Fedora and Debian respectively. Both entered lockdown before network-pre. All four observers reported zero dropped frames. No direct application or DNS probes reached the observer in the protected phases. IPv4, IPv6 and DNS controls reached it after restore. A terminal query at the start of the Fedora serial completion line caused an initial shell match to fail. Removing that specific control sequence from the transcript left one result followed by a single successful completion marker. The corresponding guest status and packet checks were required on both guests.

### Repeat after TCP receive queue changes

The [next four disconnected runs](evidence/guest-flow-stage-eight.json) used SHA-256 `c2f226e88b9149a384f486b7e6526345e1a2155bf8d2649a5dd959b550b9f43f`. The two NetworkManager observers recorded 664 frames on Fedora and 743 on Debian. Fedora rejected two fallback DHCP requests while enforcing SELinux. Each boot observer recorded 35 frames. Both guests entered lockdown before network-pre. All four observers reported zero dropped frames and zero direct application or DNS probes in the protected phases. IPv4, IPv6 and DNS controls passed after restoration. These guests exercised the raw IP path. The [separate TCP proxy comparison](tcp-drain-stage-eight.md) exercised the queue change.

### Repeat with the DNS flow change

The [four disconnected guests](evidence/guest-dns-stage-eight.json) used worker SHA-256 `ad5e582379775b9a185489ead5f8b2a52b5a09397829fe1aef4510107a93ab8e`. NetworkManager tests recorded 653 frames on Fedora and 741 on Debian. Both retained isolation across guard and worker restarts and restored the resolver and routes. Fedora remained Enforcing and denied two automatic DHCP requests. Both boot tests entered lockdown before network-pre. Boot observers recorded 36 frames on Fedora and 35 on Debian. All four observers reported zero dropped frames and zero direct application or DNS probes in the protected phases. IPv4, IPv6 and DNS controls passed after restoration. These guests verify the system adapter. The [separate emulator tests](android-capacity-stage-eight.md) cover flow pressure during Android relay recovery.
