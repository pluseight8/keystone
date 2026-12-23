# Keystone for Linux

Start with [Bazzite GNOME installation, Fedora RPM and removal](../../../docs/network-protocol/bazzite-stage-eight.md). The [Arch package](../../../docs/network-protocol/linux-stage-seven.md) remains available. All three support [local participation](#participants-nearby) and the option to launch one application through a selected exit. Install the separate system guard only in a dedicated VM.

`ip_client.py` starts the supplied command as the current user in a separate network and mount namespace. That scope has only a loopback interface and the `ks0` tunnel, with IPv4 and IPv6 default routes and explicit DNS addresses. The launcher writes the resolver settings to private mount bindings and uses DNS plus the hosts file for libc name lookups. The unprivileged Keystone worker receives a TUN descriptor and opens its encrypted neighbor transport in the caller's network namespace. A second kernel output filter on the application side accepts only loopback and `ks0`. Neither the user's main network namespace nor its resolver file is rewritten.

The namespace covers processes launched inside it. A browser or desktop app that hands a new window to a pre-existing process runs that window where the older process lives. Use a separate browser profile or a fresh instance when needed. Host services reachable over shared filesystem sockets, desktop portals and other IPC keep their own networking policy. The launcher doesn't isolate the application's filesystem. The Linux client does not install a system-wide or boot-persistent policy.

## Existing VPN

Open the VPN before starting Keystone. The launcher detects active TUN, WireGuard and AmneziaWG links. With several links, select one in **Settings**. Use **Participation** for one to eight approved personal contacts or **Keystone VPN for one app** for a separately approved exit. See [selection, consent, loss and scoped launch options](../../../docs/network-protocol/existing-vpn-stage-eight.md#bazzite-and-fedora). A proxy alone does not provide a supported link.

**App via existing VPN** only needs your active VPN, its own DNS and `pasta` from the passt package. Choose an application, then **Open via VPN**. A separate process is required. This mode does not start a KNP session. You can also use the [launcher](vpn_application.py) directly. Substitute the current interface name for `vpn0`.

```sh
python3 net/platforms/linux/vpn_application.py --vpn-interface vpn0 -- dbus-run-session -- /usr/bin/epiphany --private-instance
```

## Protected application launch

Build the binary and create a private profile. Provide the client's public pin to the exit operator and get its exit pin, source address assignments, supported ports, numeric DNS server addresses and one or more trusted first-hop contacts. The first hop may be the exit or a permitted relay.

Use the `keygen` line below only to provision a new device. After an OS reinstall, restore the original state directory from a trusted private backup. The directory must belong to the current account and its `identity.seed` must remain a private regular file (normally modes 0700 and 0600 respectively). The launcher checks file metadata before starting the application. The Linux IP client reads an existing identity at every start and refuses to generate one, including during automatic recovery. If the original is gone, a new identity needs separate enrollment and a matching exit assignment.

```sh
cargo build --locked --manifest-path net/Cargo.toml -p keystone-node
net/target/debug/keystone-node keygen --state-dir /path/to/private/client
python3 net/platforms/linux/ip_client.py \
  --state-dir /path/to/private/client --exit-id "$KNP_EXIT_PIN" \
  --assigned 10.77.0.2 --assigned fd42:77::2 \
  --dns "$KNP_SELECTED_RESOLVER" --contact "$KNP_FIRST_HOP_PIN@-,$KNP_FIRST_HOP_TCP" \
  --control-port 0 -- curl https://example.test/
```

The example host and variables must refer to the operator's reachable service and addresses. `--control-port 0` prints a private per-run bearer token and loopback URL to the launching terminal. The dashboard identifies the encrypted path to the exit and reports whether it is blocked. A connected KNP path can coexist with an unavailable destination or broken exit egress. A kill or path failure leaves scoped applications without an alternate route. The launcher restarts the worker twice by default. Exit the application or press Ctrl-C to release the scope. To intentionally return to the ordinary network, launch a new instance normally. The two-address peer-only tools remain available.

## Saved application connections

Save the settings once after verifying the exit and first-hop pins with their operators. The containing directory must exist. The launcher creates a new owner-only file and keeps the device seed in the selected state directory. Each launch of the saved profile starts a protected application and its unprivileged worker.

```sh
python3 net/platforms/linux/ip_client.py --save-profile "$KNP_PRIVATE_DIR/home.json" \
  --state-dir "$KNP_PRIVATE_DIR/device" --exit-id "$KNP_EXIT_PIN" \
  --assigned "$KNP_IPV4" --assigned "$KNP_IPV6" --dns "$KNP_RESOLVER" \
  --contact "$KNP_FIRST_HOP_PIN@-,$KNP_FIRST_HOP_TCP"
python3 net/platforms/linux/ip_client.py --profile "$KNP_PRIVATE_DIR/home.json" \
  --binary "$KNP_NODE_BINARY" --control-port 0 -- firefox --no-remote -P keystone
```

The example requires an existing separate Firefox profile named `keystone`. Use any ordinary application command after `--`. Multiple pinned contacts, signed invitation references, explicit discovery pins and scoped introduction rules persist in schema 1. Invitation files remain local; the worker verifies them against the independently supplied pin on each launch. Use a new profile filename to change the selected exit or permissions. Connection settings and the control bearer belong in private storage. [Profile loader](app_profile.py)

## Graphical application launcher

Open **Keystone** from GNOME as your regular user. The [English and Russian client](client_gui.py) needs Python with PyGObject, GTK 4 and libadwaita. It starts disconnected. Choose **Connect** to start the selected mode and **Disconnect** to stop it. Closing the window also stops the session. Switch under **Settings → Connection type** while disconnected.

### Participants nearby

The initial mode uses a local Wi-Fi or Ethernet segment with a private IPv4 address and multicast. **Local announcements expose your IP and a fresh session key in the desktop app. Private links and the default CLI use the device ID.** Connect only on a network where you want to participate. **Connect** starts an independent host. **Your network is active** means the local listener is running with zero direct neighbors. **Networks joined** means one or more neighbors have authenticated. If all leave, the original host continues listening. Reachable local groups rejoin automatically. System routes, internet access and DNS stay unchanged. Transit and internet exit service remain disabled.

On a new device, **Connect** creates a dedicated identity in `$XDG_STATE_HOME/keystone/participant` and a private sibling enrollment record. After reinstalling the OS, first restore your original state and record or select the original private key folder in **Settings** before enrolling. If earlier profiles or a device folder remain, Keystone asks before creating a separate identity. Keep both the device folder and enrollment record when backing up. [Participant lifecycle](participant.py)

On two separate, mutually reachable private subnets, one Linux participant per site may opt into a [reciprocal link](../../../docs/network-protocol/nearby-stage-eight.md#joining-two-private-networks). All other participants can use the normal button. A paired connection leaves application routes, transit and exit permissions unchanged.

On the two Linux devices chosen to link the networks, connect locally once and disconnect. Open **Settings → Link two networks…**. Exchange **Copy my ID and address** contacts privately and compare both full device IDs independently. Both sides choose **Allow**, then **Connect**. The selection only lasts while this window is open. To clear it earlier, disconnect and choose **Review linked contact… → Remove**. A local neighbor can keep the counter positive even when the remote contact is offline. See [address requirements](../../../docs/network-protocol/nearby-stage-eight.md#joining-two-private-networks).

### Application via exit

1. Choose **Keystone VPN for one app** and select a saved private profile, **Enter connection code…** or **Configure manually…**. You can also start the window with an explicit profile.

   ```sh
   python3 net/platforms/linux/client_gui.py --binary "$KNP_NODE_BINARY" --profile "$KNP_PRIVATE_DIR/home.json"
   ```

2. For a new connection, choose your private key folder and **Show public device ID**. Only share the public ID with your trusted operator. If you have never provisioned a device, explicitly create a key and confirm. Paste the code issued to this exact public ID. Saving creates a new private profile under `$XDG_CONFIG_HOME/keystone/profiles` without dialing or replacing an existing profile.

   ```text
   KNP1|client_id|exit_id|host|port|ipv4|ipv6|dns
   ```

   The code carries a direct TLS endpoint, both assigned addresses and a resolver. Use lowercase 64-digit hexadecimal IDs and unbracketed numeric addresses. The code does not establish trust. The CLI also supports multiple contacts, relays, QUIC or invitations.

   The operator can [create an Android setup document](../android/README.md#prepare-a-setup-file-on-linux) using the same validator. With `--output` the writer saves one private text file and refuses to overwrite existing files. Without that option it prints the code.

3. When installed, native GNOME Web opens a private instance on a separate D-Bus session. Otherwise choose a local executable that starts a fresh process. A window handed to an already running application can use that application's ordinary connection. The scope covers only the newly launched application. **Disconnect** closes it.
4. Choose **Connect**. Verify the full exit ID through a separate trusted channel, check the address and DNS, and approve or cancel. Keystone asks again if the profile changes. The next launch can use **Connect** directly. A private mode-0600 file at `$XDG_CONFIG_HOME/keystone/launcher/last.json` remembers the approved profile path and digest, application selection and mode. Manual commands and their arguments are never saved. Switching to nearby mode preserves the selected exit.

**Connected** in this mode requires a verified exit and an observed external reply. Expand **Connection details** for path state, RTT and counters for the current worker and UTC day. The control credential stays on a dedicated pipe and in process memory.

The supervisor keeps the private resolver bindings linked through application exit. This allows sandboxed GNOME Web subprocesses to bind them again. A normal stop removes the temporary directory. If the supervisor is killed before cleanup, its private temporary files may survive until the OS removes them.

The GTK selector starts in Economy. Normal and Low Latency need an active primary Wi-Fi or Ethernet connection with explicit unmetered status and full connectivity from NetworkManager. Guessed cost, unavailable libnm, captive portals and mobile links keep Economy active. The active mode comes from the authenticated worker. Low Latency changes path scoring and probe preferences. The optional upload limit requires `tc` and remains independent of the mode. No choice grants transit or exit service.

## Linux network status

`network_status.py status` reads default routes, policy rule counts, link carrier, resolver configuration and visible Keystone nftables table names in the calling namespace. `watch` emits the first observation and subsequent changes. A default gateway or resolver change is observable even when the count remains constant. `--system-services` explicitly includes machine system-bus unit states and watches systemd-resolved's per-link DNS configuration. System services can have a different scope from the calling namespace.

```sh
python3 net/platforms/linux/network_status.py status --system-services
python3 net/platforms/linux/network_status.py watch --interval 2
```

A JSON null marks an unavailable observation. Running as an ordinary user often hides the firewall inventory. A table's presence reports only its name. For endpoint verification use the authenticated dashboard, and for leak coverage use independent traffic observation. [Acceptance and distribution coverage](../../../docs/network-protocol/linux-stage-five.md)

## Exit provisioning

Run a dedicated, named Linux network namespace containing a reachable KNP listener address and one chosen fixed unmetered egress interface. Keep administrative services elsewhere. Choose and own a per-client unused IP pair. Provision the route to that client's device on the exit and prepare a reviewed [exit policy](../../crates/keystone-proto/src/wire.rs) before exposing any listener. Configure a separate non-root service account with access to a private state directory and read access to that policy. The operator must supply exclusions for locally routed ranges and site translation prefixes that the OS address inventory cannot identify.

Use the provisioner in that named namespace. The worker consumes only the TUN descriptor and runs with a non-root identity, no capabilities, no new privileges and a 1 GiB virtual address-space limit. The provisioner sets up a dedicated nftables input/output/forwarding table, exact client-source rules, return conntrack, source NAT and related path-MTU replies. It drops traffic from the tunnel to the exit's own sockets. The core also applies its own packet, destination, policy and flow checks. The exit offers one pinned client assignment in this release.

```sh
sudo ip netns exec knp-egress python3 net/platforms/linux/ip_gateway.py \
  --namespace knp-egress --egress wan0 --assigned 10.77.0.2 --assigned fd42:77::2 \
  --worker-uid "$KNP_UID" --worker-gid "$KNP_GID" \
  --binary net/target/debug/keystone-node --exit-policy /path/to/reviewed-policy.json -- \
  --state-dir /path/to/private/gateway --client-id "$KNP_CLIENT_PIN" \
  --bind-tls-tcp "$KNP_BIND_TCP" --bind-quic "$KNP_BIND_UDP" --confirm-unmetered
```

The helper verifies the current named namespace before applying rules. The fingerprint and assignment are fixed to the client's configuration. The confirmation is for a known fixed unmetered path. Keep the namespace and fixed egress provisioned separately. An operator changing the path or its cost must stop the gateway and confirm the new policy. The low-level `ip-gateway` subcommand expects identical OS isolation if invoked with a manually provisioned descriptor.

The protocol forwards TCP and UDP over plain IPv4 or IPv6 packets through the selected exit. The inner MTU is 1,280 bytes. Standard IPv4 fragmentation-needed and IPv6 Packet Too Big replies may pass when related to an admitted flow. Fragmented packets, IP options, IPv6 extension headers, arbitrary ICMP and other upper-layer protocols are unsupported. For datagrams near the MTU, the base header leaves 1,252 IPv4 and 1,232 IPv6 UDP payload bytes. A smaller external path may impose a tighter limit. App TLS and HTTPS certificate verification remain application-level functions.

## Reproducible local acceptance

```sh
cargo build --locked --manifest-path net/Cargo.toml -p keystone-node --bin keystone-node
python3 net/platforms/linux/full_ip_lab.py --result /tmp/knp-full.json
python3 net/platforms/linux/full_ip_lab.py --soak 86400 --result /tmp/knp-day.json
```

Requirements are Linux, Python 3.12+, iproute2, nftables, util-linux, curl, OpenSSL and enabled unprivileged user/network namespaces. The soak uses the netem qdisc. `--browser` adds headless Chromium and NSS certutil. It creates a private test-only certificate authority and installs it only in the temporary NSS database inside the mount namespace. `--http3` adds a Python environment with `aioquic==1.3.0` and curl built with HTTP/3. The default runs never need a public network or real routing privileges. [Stage-two verification](../../../docs/network-protocol/verification-stage-two.md)

## Whole-system scope in a dedicated Linux VM

The deny-first unit blocks outbound and forwarded IP before the guard reads its profile. The guard owns TUN creation, the dedicated nftables and IPv4/IPv6 policy tables, and temporary DNS/NSS bindings. Only after setup is complete does it remove the deny-first table and use the fully configured filter. The worker attaches to the TUN as its own UID with no capabilities. Physical worker sends must match a configured numeric endpoint and port on the nominated interface. The configured guard permits loopback and limited adjacent IPv6 neighbor discovery. The scope covers local IP applications in the guarded VM. The fixed-underlay profile needs administrator-provisioned static connectivity. DHCP renewal, interface roaming, privileged packet generators and unrelated namespaces are outside the profile.

The installed guard also requires nftables netdev egress support on the dedicated Ethernet interface. The device filter and IP filter install together. The former permits ARP, limited IPv6 neighbor discovery and worker traffic to the configured peers. Automatic DHCP on an alternate profile will not obtain a lease. Restore the authorized static profile to reconnect. The early boot lockdown has its own IP policy and precedes this per-device setup. Before upgrading an older guest guard, use its explicit restoration procedure to release its existing state.

Install the following only in an explicitly designated, console-accessible VM. Keep a second console open for intentional restoration. Use a reserved worker UID created by the commands. Choose a root-owned reviewed configuration readable by that UID.

```sh
sudo useradd --system --no-create-home --user-group keystone-tunnel
sudo install -d /etc/keystone /usr/local/lib/keystone
sudo install -m755 net/target/release/keystone-node /usr/local/bin/keystone-node
sudo install -m755 net/platforms/linux/system_client.py /usr/local/lib/keystone/
sudo install -m644 net/platforms/linux/keystone-system-lockdown.service \
  net/platforms/linux/keystone-system-guard.service net/platforms/linux/keystone-system-client.service /etc/systemd/system/
sudo install -m644 /path/to/reviewed-profile.json /etc/keystone/system-client.json
sudo systemctl daemon-reload
sudo systemctl start keystone-system-client
```

The configuration uses these fields.

```json
{
  "interface": "under0",
  "exit_id": "<full pinned KNP exit ID>",
  "assigned": ["10.77.0.2", "fd42:77::2"],
  "dns": ["11.77.0.10", "2001:4860:fe::10"],
  "contacts": ["<full pinned first hop ID>@-,198.18.11.2:34823"]
}
```

The addresses above belong to the acceptance fixture. Supply only authorized endpoints and DNS for your own tests. The worker's pinned profile and the exit must agree on assignments. `sudo systemctl status keystone-system-guard keystone-system-client` shows the guard and worker as separate services. The worker writes its private local dashboard bootstrap JSON to `/run/keystone-system/control.json`. Read it via the VM console as root and protect the bearer token. The dashboard identifies the system scope and distinguishes exit path from external observation. The system service does not become an exit or volunteer relay.

```sh
sudo systemctl stop keystone-system-client
sudo systemctl stop keystone-system-guard keystone-system-lockdown
sudo /usr/local/lib/keystone/system_client.py restore
```

Stopping services leaves the kernel filter engaged. Explicit `restore` returns the original local routing and resolver while the deny-first table covers teardown. A guard restart reapplies the deny-first table and resumes the same configuration after checking the installed routes and resolver bindings. If startup fails after arming, the deny-first table remains engaged. Use the VM console to restore the previous network state before replacing a live profile or upgrading from the stage-three service.

For boot protection on the dedicated fixed-underlay VM, enable `keystone-system-lockdown.service` and `keystone-system-client.service`. The lockdown unit is ordered before `network-pre.target`. Coverage begins when its kernel rules commit. The profile assumes that the guest network manager orders its work after that target. Initramfs networking and earlier software outside this systemd ordering require separate controls. Disabling the units changes future boot behavior. Use the explicit restoration sequence above to release the active filter.

## QEMU VM acceptance

For Fedora Cloud 45 use `--fedora-cloud` in place of `--offline-debs DIR`. The [disconnected Fedora procedure](../../../docs/network-protocol/linux-vm-stage-eight.md#fedora-cloud-45) covers the service lifecycle, `--check-fixed-network-manager` and the separate reboot test. Require SELinux Enforcing. Use a fresh output filename. The fixed profile test requires both device disconnect and an automatic profile fallback attempt followed by recovery. The Debian options below retain their offline package inputs.

The NoCloud seed generator requires Python with pycdlib 1.14.0, a compatible x86_64 Debian 13 genericcloud image, and locally downloaded amd64 nftables packages with their Debian runtime dependencies. The tested guest used nftables 1.1.3. On a matching Debian release, use `apt download nftables libnftables1 libnftnl11 libmnl0 libxtables12 libjansson4` from the directory passed below and use the Debian project's published image checksum. The QEMU invocation uses snapshot mode and gives the VM no QEMU NIC. The guest fixture builds the controlled underlay with veth links inside the disposable VM.

```sh
python3 net/platforms/linux/vm_seed.py --binary net/target/release/keystone-node \
  --offline-debs /path/to/debian-debs --output /tmp/knp-system-seed.iso

qemu-system-x86_64 -accel kvm -machine q35 -cpu host -smp 2 -m 1200 \
  -display none -monitor none -serial stdio -nic none -snapshot \
  -drive file=/path/to/debian-13-genericcloud-amd64.qcow2,if=virtio,format=qcow2 \
  -drive file=/tmp/knp-system-seed.iso,media=cdrom,format=raw,readonly=on
```

Debian's wait-online unit can take about two minutes with no QEMU NIC. The seed shuts down the guest after printing its result. Require `KNP_VM_FINISHED=0` and the JSON on the `KNP_VM_RESULT` line for the lifecycle test. To run the separate reboot fixture, add `--check-boot-lockdown` when building the seed. It reboots the guest with the unit enabled and emits `KNP_VM_BOOT_RESULT` after comparing systemd ordering and running the independent IPv4, IPv6 and DNS capture with a reachable direct control. [Stage-four report](../../../docs/network-protocol/verification-stage-four.md)

### Dynamic underlay observation in the Debian guest

Use the same disconnected QEMU image with `--check-managed-underlay` on the seed command. Include Debian's `dnsmasq-base`, `libnetfilter-conntrack3`, `libnfnetlink0` and their installed/runtime dependencies in the offline package directory. The dedicated guest scenario creates a temporary systemd-networkd configuration and two successive veth uplinks. Each has a DHCPv4/IPv6 RA server constrained to its own otherwise disconnected namespace. The test verifies real leases, default routes, SLAAC prefixes, DHCP DNS and RDNSS changes as seen by networkd. Require `KNP_MANAGED_UNDERLAY` and `KNP_VM_FINISHED=0`. Run the fixed-interface guard matrix with the default seed separately. [Managed-link fixture](vm_managed_underlay.py)

## Mixed workload and progress

The 24-hour runner records version identity, UTC start, final exit and observable progress. Use an unused output directory for each run. Its private test topology has no public destination.

```sh
python3 net/platforms/linux/day_run.py \
  --binary net/target/release/keystone-node --output /path/to/knp-day --seconds 86400
```

In a user systemd environment a transient one-shot unit can keep the process alive after the launching terminal closes. Monitor `lifecycle.json`, `mixed.status.json` and `mixed.log`; `mixed.json` is written only on successful fixture completion. A worker restart or underlay disruption affects the living TCP stream when recovery cannot preserve its existing state. The mix records any such failure as a failure or interruption. The process does not survive host shutdown.

`mixed.status.json` reports the client's sampled CPU time, resident memory peak, current and peak neighbor counts, scheduler bytes by class, and sampled KNP overhead and path-maintenance bytes. Recovery time starts when the supervisor removes the loss rule and ends at the next verified reply to the existing scheduled IPv6 UDP probe. The measurement includes the wait for that scheduled probe. It adds no network requests. A pending observation stays explicit in the live status until a reply is recorded. Keep the per-transaction journal in the test environment when sharing aggregate results.
