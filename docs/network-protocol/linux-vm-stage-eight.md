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
