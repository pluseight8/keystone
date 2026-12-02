# Stage six Linux installation and system acceptance

Arch Linux and Omarchy can install the protected-application client with their native package manager. The local package provides the GTK menu entry, saved-profile launcher and x86-64 Rust worker. Installing the package starts no service. The application opens its network and mount namespaces when the user explicitly launches a scoped process.

## Build and use the local Arch package

Run the builder as an ordinary user in an Arch or Omarchy checkout with `makepkg`, base-devel, desktop-file-utils and the locked Cargo dependencies cached. Select the trusted Linux binary's complete source commit and SHA-256 from its separately obtained build record. Build with the matching Rust toolchain and its standard-library license documentation.

```sh
python3 net/platforms/linux/arch/build_package.py \
  --binary "$KNP_NODE_BINARY" --worker-commit "$KNP_WORKER_COMMIT" \
  --worker-sha256 "$KNP_WORKER_SHA256" --output "$KNP_PACKAGE_DIR"
pacman -Qip "$KNP_PACKAGE"
pacman -Qlp "$KNP_PACKAGE"
```

Set `KNP_PACKAGE` to the exact archive printed by the builder before the pacman commands. The builder checks the copied ELF architecture and bytes. It resolves the worker's dependency inventory against its committed Cargo workspace, includes dependency license and notice files and records the hashes of the packaged Python modules. Arch's normal `.BUILDINFO` also records installed build-host packages. This is an unsigned local package. Public distribution requires an independent clean build, notice review and a trusted signing and delivery channel. [Builder and recipe](../../net/platforms/linux/arch)

The package version and its build record identify the launcher and recipe revision. This defaults to the current checkout's `HEAD` and can be pinned with `--package-commit "$KNP_PACKAGE_COMMIT"`. The builder verifies the packaging inputs against that commit. Installed directories and commands have mode 0755, and data files have mode 0644. The builder applies those modes to the archive payload while its temporary workspace remains private.

For an installation on a machine you administer, use the local package policy already configured in pacman. Install a replacement with the same command after checking its provenance. Avoid changing the system's signature policy just to install an unsigned archive.

```sh
sudo pacman -U "$KNP_PACKAGE"
keystone-scope --profile "$KNP_PRIVATE_PROFILE"
```

The desktop menu also contains **Keystone**. Use **Choose** to select a saved private profile. Create a profile using the arguments from the platform guide with `keystone-scope-profile --save-profile`. The client needs working unprivileged user/network/mount namespaces, a TUN device, Python 3.12 or later, GTK 4, libadwaita, iproute2, nftables and util-linux. The application command must start a process inside the scope. A desktop application that redirects commands to an existing outside process uses that process's connection. [Profile creation and application scope](../../net/platforms/linux/README.md#saved-application-connections)

To release a running scope, select **Stop** and close the scoped application. Its namespace, private resolver mounts and tunnel end when the supervised processes exit. Uninstall with `sudo pacman -R keystone-scope`. pacman removes the package-owned files. The user's profile and private identity live outside the package. The package includes no systemd unit or pacman hook. For the separately provisioned VM-wide service, use the documented console restoration procedure before disabling its units. [VM console restoration](../../net/platforms/linux/README.md#whole-system-scope-in-a-dedicated-linux-vm)

## Verified builds and scope

The Alpha worker for these receipts was built from `a7f80f954f72a934499c403894981c4302b8547d` and has SHA-256 `0b348a0001f1bd53ad399b765ca45628bfc6255de73b5d4291601bdd00bf1879`. The local release-1 Arch package has SHA-256 `c1746f1a298c75275eb44c8b3fbef6d7086cfa49996da26fe812a09f7631e31e`. Its build record also identifies the launcher module hashes. These results belong to this binary. [Worker source](https://github.com/pluseight8/keystone/commit/a7f80f954f72a934499c403894981c4302b8547d) · [Aggregate results](evidence/linux-system-stage-six.json)

A subsequent package uses the final worker from `4b91c8b5ad8664e624ce68ad0b8511681833c711` (worker SHA-256 `9d8187b634f782a8a4bf93cd51e3c46622af28b7c3bb947bccff74931cd5fce2`). Its local package SHA-256 is `77bcedf3514fac84d4b79a136b5f8cd5e5cf382c783fe10c571eabc23f32d6a3`. A separate pacman transaction upgraded the earlier r74 version to r83, checked both versions and removed r83 while preserving the private profile. The final package's GTK and worker also passed the dual-stack and stopped-exit test. [Final package receipt](evidence/arch-package-release-stage-six.json)

| Exercise | Environment and observations |
| --- | --- |
| Native installation, upgrade and removal | Omarchy 4.6.0rc3 x86-64, rootless mount and network namespaces and a separate temporary pacman root. pacman installed release 1, upgraded to release 2 and verified 393 entries with zero changes each time. The installed worker generated vectors, both launcher commands loaded and the desktop entry validated. Removal preserved a pre-existing private fixture file. |
| Packaged graphical launcher | Xvfb, a private D-Bus session and a disconnected namespace. The actual packaged GTK and worker launched an application, verified separate IPv4 and IPv6 UDP replies, reported measured RTT and an external reply, displayed a stopped protected path when the exit died and handled Stop. |
| Fixed-underlay system lifecycle | Debian 13.8 guest, kernel 6.12.118+deb13-cloud-amd64, QEMU 11.1.3/KVM, snapshot disk, no QEMU NIC. Runtime checks covered an unprivileged worker, initial denial, worker crash, guard restart, altered rules, invalid profile and explicit restoration. Both route families, resolver and unrelated firewall state were restored. The observer received 584 frames with zero socket drops. Direct IPv4, IPv6 and DNS controls were reachable before enforcement and after restoration. |
| Reboot guard | A separate guest reboot confirmed the lockdown unit entered before `network-pre.target`. After boot, direct IPv4, IPv6 and DNS controls were blocked until explicit console restoration. The independent observer received 33 frames with zero socket drops. Traffic predating the tested systemd/kernel boundary remains outside this result. |
| Managed underlay | A separate disconnected guest acquired two real DHCPv4 leases and two IPv6 RA prefixes on successive isolated veth links. Both default-route families and DHCP/RDNSS DNS changes were observed twice. This test exercises networkd acquisition and observation. Live system-wide rebinding to a new physical Wi-Fi link still needs separate testing. |

Use two local package release numbers for the transaction fixture. It mounts the installed files over a read-only runtime only inside its test chroot and performs all pacman transactions against a fresh database.

```sh
python3 net/platforms/linux/arch/build_package.py --binary "$KNP_NODE_BINARY" \
  --worker-commit "$KNP_WORKER_COMMIT" --worker-sha256 "$KNP_WORKER_SHA256" \
  --release 2 --output "$KNP_UPGRADE_DIR"
net/platforms/linux/arch/package_lab.sh "$KNP_PACKAGE" "$KNP_UPGRADE_PACKAGE"
```

To test the archived GTK modules, unpack the package into a new private directory. Add the four fixture modules alongside the packaged launcher and run the existing window test. The scope test creates its own ephemeral contacts and controlled destinations.

```sh
KNP_GUI_TEST=$(mktemp -d)
bsdtar -xf "$KNP_PACKAGE" -C "$KNP_GUI_TEST"
cp net/platforms/linux/{client_gui_lab,cli_lab,full_ip_lab,internet_fixture}.py "$KNP_GUI_TEST/usr/lib/keystone-scope/"
python3 "$KNP_GUI_TEST/usr/lib/keystone-scope/client_gui_lab.py" \
  --binary "$KNP_GUI_TEST/usr/bin/keystone-node" --xvfb "$KNP_XVFB"
```

The three Debian tests use distinct seed ISOs. Run the default fixture, then independently add `--check-boot-lockdown` and `--check-managed-underlay`. Keep QEMU snapshot mode and `-nic none` for every run. The latter case additionally needs dnsmasq-base and its runtime dependencies in the offline package directory. The VM-only system guard remains in effect. Physical Arch/Omarchy sleep and roaming, live NetworkManager/Wi-Fi cutover, native Ubuntu and Fedora boot policy and interaction with a live user's firewall remain acceptance items. [VM commands](../../net/platforms/linux/README.md#qemu-vm-acceptance)

## Recovery when system routing policy changes

The dedicated-VM guard now verifies the effective selectors on its two reserved rules for both address families. Priority 9730 must match exactly the worker UID and look up the main table. Priority 9731 must be an unconditional lookup of table 43792. Each must occur exactly once for a running profile. That table must contain only the configured direct default route over `ks0` with its assigned source address. The check rejects extra selectors, actions, gateways, more-specific routes and competing entries at the same priority. A transient link-down flag on an otherwise correct tunnel route is permitted.

Previously the restart check accepted any rule at those priorities together with a matching default somewhere in the table. The focused negative control replaced the worker rule with a more restrictive `unreachable` rule and the old adapter accepted it. This demonstrates erroneous acceptance of a changed configuration. The firewall is a separate layer of protection. [Guard implementation](../../net/platforms/linux/system_client.py) · [Routing comparison regressions](../../net/platforms/linux/test_system_routing.py)

With the final worker and corrected guard, two disconnected Debian guests exercised an incorrect worker rule, an incorrect IPv6 rule action, a competing rule at the same priority and an extra route in the protected table. In both guests the guard refused restart, retained lockdown and left the conflicting entries available for inspection. After the fixture reconciled those entries, restart and explicit restoration succeeded. The first guest preserved a separately installed kernel rule and observed 590 frames. In the second, systemd-networkd installed its own rule from a `.network` file on a separate interface. That rule and an unrelated nftables table survived the entire test, with 583 frames observed. A third guest confirmed lockdown before `network-pre.target` on reboot, with 35 frames observed. All three observers reported zero socket drops. The aggregate record includes the old-adapter negative control and two unsuccessful fixture preparations. [Runtime and reboot observations](evidence/linux-guard-stage-six.json)

Restart first recreates the owned deny-first table in a single nftables transaction. An unexpected routing policy leaves that table active. Explicit restoration validates both address families before unmounting DNS or deleting owned rules. It accepts a missing owned entry to recover a partially installed profile. A conflicting reserved rule or route causes restoration to stop with the protection filter in place. Rules outside the reserved priorities and unrelated firewall tables remain under the control of their administrators. Linux routing rules expose their selectors but have no persistent per-application owner identity. Identical rules recreated by another privileged process cannot be distinguished by this comparison. Simultaneous changes by another privileged writer can also race separate netlink operations. Rules ahead of the reserved priorities still participate in kernel routing. Validation runs during installation, restart and explicit restoration. A firewall manager that changes both protection tables while the services are running needs separate coordination and native reload testing.

**From the VM console**, stop the three services and arm the deny-first table before reconciling a conflict. Inspect both families. The commands below read only the reserved routing configuration after arming.

```sh
sudo systemctl stop keystone-system-client keystone-system-guard keystone-system-lockdown
sudo /usr/local/lib/keystone/system_client.py arm
ip -4 -N -j rule show
ip -6 -N -j rule show
ip -4 -N -j route show table 43792
ip -6 -N -j route show table 43792
```

If a network manager has claimed a reserved entry, quiesce its changes and reconcile that entry in its own configuration. Leave unrelated routing and firewall policy intact. To intentionally exit the protected system scope, run `sudo /usr/local/lib/keystone/system_client.py restore` after the conflict is resolved. To resume protection, start the lockdown, guard and client services using the fixed-underlay procedure. Restoration is an explicit release of the filter and may restore ordinary network access. [Console guide](../../net/platforms/linux/README.md#whole-system-scope-in-a-dedicated-linux-vm)
