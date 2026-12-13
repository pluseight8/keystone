# Using an existing VPN with Keystone

Open your usual VPN first. Then open Keystone and press **Connect**. The first time, enter a personal contact from a participant you trust. Check the full public ID through a separate channel. After saving a verified contact, press **Connect** to use it again.

A contact looks like `KNPPEER1|<64 lowercase hex characters>|<numeric IP>|<TLS port>`. Use an unbracketed IPv6 address in this code. A listening participant must be reachable through the VPN and accept the connection. A VPN subscription, a server address alone or an internet-exit code cannot identify a Keystone peer.

Keystone sends the device's public ID to that peer. The VPN provider can see transport destinations. Your normal VPN remains responsible for its own routing, DNS, access rules and protection during a disconnect. The application leaves that VPN's configuration alone. No automatic transit, public directory or internet exit is enabled. KNP frames and cryptographic primitives are unchanged.

## Bazzite and Fedora

The GTK launcher detects one active Linux TUN or WireGuard link. Interface names alone do not identify a VPN. A TUN used for another purpose can also match. Several active candidates, an unreadable link table or a missing required VPN stop connection setup. Proxy-only configurations and TAP are outside this mode.

* For a personal connection, choose **Settings → Participation**. Review the ID and numeric endpoint. Local multicast and private LAN links stay off during this connection. The saved setting is private to the user. **Settings → VPN contact → Forget** clears the address. The enrollment keeps the previous public pin for confirmation on replacement.
* For an application, choose **Application via exit** and approve its profile independently. Only the new process and its descendants in the application scope use the Keystone exit. The exit and profile DNS still require your consent. The outer KNP connection uses the existing VPN. Opening a window in a process outside the scope does not bring it inside.
* The launcher remembers **Require VPN** across restarts. On loss, reconnect your VPN, then start a fresh Keystone session. An application can stay open to save work in its isolated namespace. Disconnecting the launcher ends the scope. To return to ordinary LAN participation after leaving the VPN, clear **Require VPN**. This clears the saved VPN contact.
* To require a VPN from a command line, use `ip_client.py --profile FILE --require-vpn -- APPLICATION`. With several VPNs, select the intended one with `--vpn-interface NAME`. A CLI launch without these options detects an active tunnel at that launch only. GTK preferences do not apply to a separate CLI invocation.

The [Linux selector](../../net/platforms/linux/vpn_underlay.py) resolves a live interface name and kernel index. Before launching, it checks the ordinary path to explicit contacts with a local route lookup. The [worker](../../net/crates/keystone-node/src/main.rs) repeats the route check for parsed bootstrap contacts, including verified invitations. The [transport](../../net/crates/keystone-transport/src/vpn.rs) sets [SO_BINDTODEVICE](https://man7.org/linux/man-pages/man7/socket.7.html) and verifies the index on every outgoing KNP socket before use, including a TLS retry after QUIC. The supervisor stops a participant or retires the application's worker on observed loss of the selected interface. A replacement with the same name needs a fresh launch.

These checks cannot establish whether a third-party tunnel is encrypted or which provider operates it. They do not enforce a system firewall. Route checks are snapshots. A routing policy change, an in-place provider change, or a late kernel reply after a socket closes can fall outside the application's control. Use the VPN's own system protection when it matters that all traffic stops with that VPN. The system-wide Keystone adapter remains restricted to its dedicated VM tests.

## Android

Android permits [one active VPN service per user or profile](https://developer.android.com/develop/connectivity/vpn). With a VPN visible as the app's active network, Keystone participates in the foreground through that network. It does not open a second packet tunnel, take over other apps or enable a second internet exit. A VPN that excludes Keystone from its app list may be invisible to it. Check your VPN's app list first.

Choose **Connect once** or **Connect and remember**. The latter saves the contact for this device after the authenticated peer appears. The next explicit connection can use a different active VPN. Leaving Keystone, losing the peer or a network change ends the foreground connection. If a saved VPN contact is selected, absence of the VPN blocks reconnect. **Settings → Forget VPN peer** removes the selection after confirmation. The previous ordinary profile stays intact. Android's system Always-on policy still applies.

The [Android participant](../../net/platforms/android/LocalParticipant.kt) checks the active network and route to the numeric address and calls [Network.bindSocket](https://developer.android.com/reference/android/net/Network#bindSocket(java.io.FileDescriptor)) before TCP connect. The [native worker](../../net/platforms/android/native/src/lib.rs) requires the expected KNP identity before reporting a neighbor. Keep the screen open for this mode. See the [Russian device guide](phone-stage-eight.ru.md).

## Controlled verification on 13 December 2026

[Linux results](evidence/vpn-linux-stage-eight.json) use a disposable user namespace and two TUN interfaces joined by a test packet pump. The fixture emulates routing only. The worker, TLS and QUIC paths, scoped process and dual-stack TCP and UDP echoes are real. A separate direct path to the same endpoint was available and checked independently.

An earlier candidate produced one direct TCP reset after a tunnel address was reused while the kernel preferred the direct route. There was no direct SYN or UDP. This negative result remains in the record. The corrected build refused both the application and worker launches before sending anything. When the test provider restored the VPN route, the reset stayed inside the tunnel in all three runs. All three kept the protected application isolated after tunnel loss. The separate GNOME Web run exercised HTTP and HTTPS without the test VPN.

```bash
work=$(mktemp -d)
worker="$PWD/net/target/release/keystone-node"
for transport in quic tls fallback; do
  unshare -Urn python3 -B net/platforms/linux/vpn_underlay_lab.py \
    --binary "$worker" --transport "$transport" --reuse-address --split-route \
    --output "$work/$transport.json"
done
python3 -B net/platforms/linux/client_gui_lab.py --existing-vpn --binary "$worker"
```

[Android results](evidence/vpn-android-stage-eight.json) cover code 19 in a disposable API 35 x86-64 emulator with a [separate test VPN](../../net/platforms/android/vpn_fixture/AndroidManifest.xml). Four authenticated sessions used that VPN. Four direct control connections succeeded, with zero extra direct connections observed. The test rejected an excluded destination and an incorrect public ID, checked explicit consent after a restart, observed ten seconds after loss and confirmed that forgetting the contact kept the device ID. Reproduction instructions are in the [emulator driver](../../net/platforms/android/emulator_existing_vpn.py).

Physical Android devices, third-party VPN clients, carrier networks, VPN provider encryption and system-wide leak protection remain outside these results.
