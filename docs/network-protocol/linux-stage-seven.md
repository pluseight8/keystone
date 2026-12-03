# Linux application and dedicated-VM scopes

The local Arch/Omarchy package continues to launch applications in isolated network namespaces. The system adapter is an opt-in installation for a dedicated VM with a local console and one fixed underlay. The guard requires VM detection. An ordinary workstation, including a physical Omarchy installation, remains outside the tested system scope.

## Protected applications

The Stage Seven x86-64 package includes the GTK launcher and Rust worker from `30425004def089b5afa2915cb132dbb41ca6161e`. Its package version is `0.1.0.r105.g30425004def0-1`. A private pacman root upgraded r92 to r105 and removed the application while preserving a private user profile. Both installed versions had 393 checked entries, all intact. The packaged application verified IPv4 and IPv6 UDP replies, displayed a measured path RTT and external reply, and stopped after loss of the exit. [Source](https://github.com/pluseight8/keystone/commit/30425004def089b5afa2915cb132dbb41ca6161e) · [Hashes and package receipt](evidence/arch-package-stage-seven.json) · [Reproduction and removal](linux-stage-six.md)

The subsequent local r107 package uses the same worker with launcher revision `c11fea7891057939c886256df94aa5f2f3f726b6`. It adds a manual outbound rate limit. An upgrade from r105 retained package integrity. Running the packaged GUI test with `--paced` selected 2,600 kbit/s, checked the TBF and FQ-CoDel queues inside the application's namespace and repeated the dual-stack and exit-loss tests. [Launcher source](https://github.com/pluseight8/keystone/commit/c11fea7891057939c886256df94aa5f2f3f726b6) · [Paced package receipt](evidence/arch-package-paced-stage-seven.json)

## Move a test application into a whole-VM deployment

1. Verify the pinned exit, both assigned addresses and external replies in the scoped launcher. Close the test application with **Stop**. Keep its user profile private.
2. Take a snapshot of a separate, console-accessible guest. Provision a dedicated worker identity there and authorize that identity at the exit. Review the guest's interface name, fixed contacts, allowed egress policy, assigned addresses and protected resolvers. Avoid copying private identity files between running nodes.
3. From the **guest console**, provision the separate worker account, root-owned profile and three system units. Verify the underlay is ready before starting the service. A wrong profile can block IP connectivity. [System provisioning](../../net/platforms/linux/README.md#whole-system-scope-in-a-dedicated-linux-vm)
4. Check an authenticated round trip to the pinned exit and independent IPv4, IPv6 and DNS application replies. Confirm that worker loss stops direct access using the disconnected test below. Test early boot separately before enabling any startup units. A manually started service gives no guarantee about the next boot.

## System console

The optional GTK 4 console controls the guest's provisioned systemd units. Install only these additional files in that guest. The GUI runs as the ordinary desktop user. Systemd uses the guest's normal Polkit authorization for service operations. An interactive desktop authorization agent may be required. The console never opens the worker's private control file or handles its bearer token.

```sh
sudo install -m755 net/platforms/linux/system_gui.py /usr/local/lib/keystone/
sudo install -m644 net/platforms/linux/keystone-system-restore.service /etc/systemd/system/
sudo install -Dm644 net/platforms/linux/org.keystone.Network.System.desktop \
  /usr/local/share/applications/org.keystone.Network.System.desktop
sudo systemctl daemon-reload
```

Open **Keystone VM** from the desktop. **Start connection** starts the worker and its required guard services. **Stop worker and keep filter** stops the worker. **Restore previous network** requires explicit confirmation and stops the three units before restoring the owned routes, resolver and firewall state. This can allow direct IP traffic again. Service state alone does not establish an authenticated exit or a verified external application reply. **Refresh status** reads the current service states.

When a reserved rule conflicts with other network policy, use the VM console and inspect the guard journal. Reconcile the conflicting entries with their owner before releasing protection. For removal, first release protection and verify restoration. Disable any boot units enabled for the experiment, remove the guest's explicitly provisioned service and launcher files, then run `sudo systemctl daemon-reload`. Decide separately whether to retain the private profile, ledger and identity. The per-application Arch package operates independently. [Console recovery](linux-stage-six.md#recovery-when-system-routing-policy-changes)

## Disconnected guest acceptance

Use the standard Debian seed procedure with `--check-network-manager`. Supply verified Debian guest packages and dependencies for nftables, NetworkManager, dnsmasq-base, systemd-resolved, Polkit, GTK 4 introspection, python3-gi, Xvfb, xauth and a font. Keep QEMU snapshot mode and `-nic none`. The seed contains a test-only marker. A temporary Polkit rule authorizes the guest test account to start and stop the fixed worker unit and start the explicit restoration unit. This rule is confined to the marked acceptance guest. It is absent from the production service and launcher installations. [Seed and QEMU commands](../../net/platforms/linux/README.md#qemu-vm-acceptance)

The fixture first acquires DHCPv4 and IPv6 RA configuration on two successive private links and checks DNS via systemd-resolved. Enforcement then runs on a fixed NetworkManager profile, with a separate systemd-networkd rule and an unrelated firewall table. The dynamic-link observations precede protection. Separate seeds exercise the networkd acquisition case and early lockdown on reboot. Physical Wi-Fi roaming, live DHCP rebinding under protection, suspend-to-RAM, hibernation, graphical administrator authentication and a live user's firewall require further acceptance.

## Recorded observations

Two Debian 13.8 guests with NetworkManager 1.52.1 and systemd-resolved passed the full runtime checks on the r105 worker. Each obtained two DHCPv4 leases, two IPv6 RA prefixes, both default routes and both resolver updates before enforcement. During protection, the first guest reapplied its fixed profile. The second also deactivated and reactivated that profile. Protected application traffic stopped during the disconnection and recovered on both families. A separate carrier cycle, guard restart, worker crash and policy conflicts were exercised. Neither guest observed a direct application or DNS control packet during the protected phases. [Aggregate receipts and fixture hashes](evidence/linux-manager-stage-seven.json)

An ordinary guest user started and paused the worker, canceled the release dialog, then confirmed restoration from the real GTK window. A different account's release request was refused. Routes, resolver and the separate networkd and nftables policy were preserved. Both guests removed all four systemd units after release and kept the private profile and worker state directory. The observers received 621 and 746 frames respectively, with zero socket drops. An independent reboot observed 36 frames with zero drops and recorded lockdown before `network-pre.target`. A fourth guest repeated the two-link networkd acquisition test. The receipt retains three earlier fixture failures and identifies the executable used for each.
