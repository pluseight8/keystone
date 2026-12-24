# Using an existing VPN with Keystone

Open your usual VPN first. Then open Keystone and press **Connect**. With no saved contact, each participant starts an equal peer host. Discovery requires a shared private IPv4 subnet, a multicast route to 239.255.75.78 and peer UDP and TCP traffic on port 45718. Each session advertises a fresh public key. The VPN interface and index bind discovery, the listener and outgoing streams. No fallback to ordinary LAN discovery occurs during this session. A /32 address, provider isolation, missing multicast support or an unsupported socket binding can prevent automatic joining. Zero neighbors means no authenticated peer yet.

[Android 62 and Linux](evidence/android-62-vpn-discovery.json) joined with one tap through an isolated emulator VPN. The test stopped the tunnel and observed the session end. No direct control connection was used by Keystone. This result applies only to the fixture.

## Previously approved peers

Personal contacts take precedence over discovery. Check each full public ID and address through a separate trusted channel. On subsequent launches press **Connect** to use the saved selection.

Keystone skips destinations without a route through the selected VPN. It tries the remaining contacts in order until one authenticates. Only this contact joins the session. A disconnect, cancellation or loss of the selected VPN ends the attempt. Starting a new search requires another tap. For a list, Linux allows 12 seconds per candidate for the initial authenticated status, plus process setup and shutdown. A single Linux contact keeps its previous waiting behavior.

If a contact refuses an immediate reconnect, wait before pressing **Connect** again. An Economy peer can accept two incoming handshakes in a burst and restores one allowance every ten seconds. Two codes for the same address may use both allowances. In a [controlled loopback check](evidence/economy-reconnect-stage-eight.json) the same test device connected at 0 and 2 seconds, received a budget refusal at 4 seconds and connected at 12 seconds. The [driver](../../net/platforms/linux/manual_reconnect_lab.py) reads the consenting server's counters. A remote client cannot infer the reason from a disconnect alone.

Server settings accept `NodeId@IP:port` with brackets around IPv6 addresses. A listening participant must be reachable through the VPN and accept the connection. A VPN subscription, a server address alone or an internet-exit code cannot identify a Keystone peer.

Keystone sends the device's public ID to that peer. The VPN provider can see transport destinations. Your normal VPN remains responsible for its own routing, DNS, access rules and protection during a disconnect. The application leaves that VPN's configuration alone. No automatic transit, public directory or internet exit is enabled. KNP frames and cryptographic primitives are unchanged.

## Provider compatibility

Start the provider you are authorized to use. Check that it routes Keystone and the intended destinations.

| Connection | What Keystone can use |
|---|---|
| [Throne](https://github.com/throneproj/Throne) or an [Amnezia client](https://docs.amnezia.org/documentation/instructions/install-configure-protocols/) using VLESS REALITY | An active system tunnel. The provider handles the VLESS session. Proxy-only mode supplies no tunnel. |
| [AmneziaWG](https://docs.amnezia.org/faq/) including version 2 | A live Linux `amneziawg` or TUN interface, or the VPN network visible to Keystone on Android. The provider must support the configured version. |
| WireGuard and OpenVPN | A WireGuard link or a routed TUN. Linux TAP and proxy-only configurations are outside this mode. |
| [Proton VPN Free](https://protonvpn.com/support/wireguard-configurations) or [Cloudflare WARP](https://developers.cloudflare.com/warp-client/get-started/) | Configure the provider's own client or your personal WireGuard profile first. Eligibility depends on the resulting routes and the provider's terms. |
| [Amnezia Free](https://amnezia.org/free) | Selected sites can be routed separately. A general route to a personal KNP peer cannot be assumed. |

These are integration paths, not provider test results. No regional availability is guaranteed. Keystone neither imports provider keys or subscription links nor searches arbitrary addresses. A VPN tunnel, by itself, grants no permission to use another participant as an exit.

## Bazzite and Fedora

If a supported tunnel comes up during ordinary Linux LAN discovery, the worker stops on the interface change. Press **Connect** again to start a new session through the VPN. The launcher remembers the VPN requirement even when no peer was found.

The GTK launcher detects active Linux TUN, WireGuard and AmneziaWG links. A TUN used for another purpose can also match. If several links are active, select one in **Settings**. An ambiguous selection, an unreadable link table or a missing required VPN stops connection setup.

* For a personal connection, choose **Settings → Participation**. Review the ID and numeric endpoint. Local multicast and private LAN links stay off during this connection. The saved setting is private to the user. **Settings → VPN contacts → Forget** clears the list. The enrollment keeps the previous public pin for confirmation on replacement.
* For a KNP exit, choose **Keystone VPN for one app** and approve its profile independently. Only the new process and its descendants in the application scope use the Keystone exit. The exit and profile DNS still require your consent. The outer KNP connection uses the existing VPN. Opening a window in a process outside the scope does not bring it inside.
* To launch a separate application without a KNP exit, choose **App via existing VPN**, select a program and press **Open via VPN**. After launch the app selection is saved in the private `application-vpn.json` file. Manual commands are never saved. This mode needs no KNP contact or device enrollment.
* The launcher remembers **Require VPN** for KNP connections across restarts. On loss, reconnect your VPN, then start a fresh Keystone session. An application can stay open to save work in its isolated namespace. Disconnecting the launcher ends the scope. To return to ordinary LAN participation after leaving the VPN, clear **Require VPN**. This clears the saved VPN contact.
* To require a VPN from a command line, use `ip_client.py --profile FILE --require-vpn -- APPLICATION`. With several VPNs, select the intended one with `--vpn-interface NAME`. A CLI launch without these options detects an active tunnel at that launch only. GTK preferences do not apply to a separate CLI invocation.

The [provider-only launcher](../../net/platforms/linux/vpn_application.py) uses [pasta from passt](https://man.archlinux.org/man/passt.1.en) with outbound interface selection, without listener forwarding or gateway mapping. It creates private network and mount namespaces, checks each selected address family with a local route lookup, and writes a private resolver configuration. The link needs numeric DNS servers available through `resolvectl dns`. The CLI accepts explicit `--dns ADDRESS` from your VPN instead. Use a provider that allows ordinary DNS through the tunnel. Provider DNS encryption settings and per-domain DNS rules cannot be reproduced by this launcher. Missing usable DNS blocks launch. The app can remain open after observed link loss. Save work before closing the session. Desktop portals, other services and existing browser processes stay outside its scope.

The [Linux selector](../../net/platforms/linux/vpn_underlay.py) resolves a live interface name and kernel index. Before launching, it checks the ordinary path to explicit contacts with a local route lookup. The [worker](../../net/crates/keystone-node/src/main.rs) repeats the route check for parsed bootstrap contacts, including verified invitations. The [transport](../../net/crates/keystone-transport/src/vpn.rs) sets [SO_BINDTODEVICE](https://man7.org/linux/man-pages/man7/socket.7.html) and verifies the index on every outgoing KNP socket before use, including a TLS retry after QUIC. The supervisor stops a participant or retires the application's worker on observed loss of the selected interface. A replacement with the same name needs a fresh launch.

These checks cannot establish whether a third-party tunnel is encrypted or which provider operates it. They do not enforce a system firewall. Route checks are snapshots. A routing policy change, an in-place provider change, or a late kernel reply after a socket closes can fall outside the application's control. Use the VPN's own system protection when it matters that all traffic stops with that VPN. The system-wide Keystone adapter remains restricted to its dedicated VM tests.

## Android

Android permits [one active VPN service per user or profile](https://developer.android.com/develop/connectivity/vpn). With a VPN visible as the app's active network, Keystone participates in the foreground through that network. It does not open a second packet tunnel, take over other apps or enable a second internet exit. A VPN that excludes Keystone from its app list may be invisible to it. Check your VPN's app list first.

Choose **Connect once** or **Connect and remember**. The latter saves all reviewed contacts for this device after one peer authenticates. The next explicit connection can use a different active VPN. Leaving Keystone, losing the peer or a network change ends the foreground connection. If a saved VPN contact is selected, absence of the VPN blocks reconnect. **Settings → Forget VPN peers** removes the list after confirmation. A single contact uses the singular label. The previous ordinary profile stays intact. Android's system Always-on policy still applies.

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

[Android code 20 on GitHub Actions](evidence/android-v20-hosted-vpn-stage-eight.json) exercised a two-entry list on an independent test VPN. The first run used a wrong public ID followed by the expected ID. A separate saved list skipped the first endpoint because it had no VPN route. Four connections authenticated. The fixture observed no further attempts for 15 seconds after cancellation, ten seconds after loss and five seconds after replacing the VPN. The four direct control connections were the only direct connections observed at the two test listeners. This guest used a disposable CI signature and paced manual reconnections.

[Additional Linux checks](evidence/vpn-selection-stage-eight.json) used two OpenVPN 2.7.10 processes and disposable certificates without any connection to a public service. The [OpenVPN fixture](../../net/platforms/linux/openvpn_lab.py) required TLS 1.3 and AES-256-GCM. It checked a personal session and a dual-stack application exit over each of QUIC, TLS and fallback. An independent [provider-only launch](../../net/platforms/linux/vpn_application_lab.py) checked IPv4 DNS, TCP and UDP and kept the process open when the tunnel disappeared. The two direct controls were reachable outside the application. No direct packets to the fixture endpoint were counted during these tests.

The [ordered-contact fixture](../../net/platforms/linux/participant_contacts_lab.py) skipped an unrouted address and waited out an unresponsive address. A distinct reachable address with the same ID worked. After losing this verified peer the fixture observed 13 seconds with no automatic switch. A new request reached a different approved ID. The local identity stayed the same.

Physical Android devices, carrier networks, commercial providers and system-wide leak protection remain outside these results.
