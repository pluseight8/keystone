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

For an installation on a machine you administer, use the local package policy already configured in pacman. Install a replacement with the same command after checking its provenance. Avoid changing the system's signature policy just to install an unsigned archive.

```sh
sudo pacman -U "$KNP_PACKAGE"
keystone-scope --profile "$KNP_PRIVATE_PROFILE"
```

The desktop menu also contains **Keystone**. Use **Choose** to select a saved private profile. Create a profile using the arguments from the platform guide with `keystone-scope-profile --save-profile`. The client needs working unprivileged user/network/mount namespaces, a TUN device, Python 3.12 or later, GTK 4, libadwaita, iproute2, nftables and util-linux. The application command must start a process inside the scope. A desktop application that redirects commands to an existing outside process uses that process's connection. [Profile creation and application scope](../../net/platforms/linux/README.md#saved-application-connections)

To release a running scope, select **Stop** and close the scoped application. Its namespace, private resolver mounts and tunnel end when the supervised processes exit. Uninstall with `sudo pacman -R keystone-scope`. pacman removes the package-owned files. The user's profile and private identity live outside the package. The package includes no systemd unit or pacman hook. For the separately provisioned VM-wide service, use the documented console restoration procedure before disabling its units. [VM console restoration](../../net/platforms/linux/README.md#whole-system-scope-in-a-dedicated-linux-vm)

## Verified builds and scope

The Alpha worker for these receipts was built from `a7f80f954f72a934499c403894981c4302b8547d` and has SHA-256 `0b348a0001f1bd53ad399b765ca45628bfc6255de73b5d4291601bdd00bf1879`. The local release-1 Arch package has SHA-256 `c1746f1a298c75275eb44c8b3fbef6d7086cfa49996da26fe812a09f7631e31e`. Its build record also identifies the launcher module hashes. These results belong to this binary. [Worker source](https://github.com/pluseight8/keystone/commit/a7f80f954f72a934499c403894981c4302b8547d) · [Aggregate results](evidence/linux-system-stage-six.json)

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
