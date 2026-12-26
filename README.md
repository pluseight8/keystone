# Keystone Network Protocol

Keystone (KNP) is an open protocol for a shared, distributed network. A device keeps its own identity as it changes paths or switches between QUIC and TLS/TCP. The end devices authenticate each other separately from their links to neighboring nodes. A relay can forward encrypted traffic without becoming an internet exit.

[Specification](docs/network-protocol/specification.md) · [Architecture](docs/network-protocol/README.md) · [Clients](net/platforms/README.md) · [Русская документация](docs/ru/README.md) · [Contributing](CONTRIBUTING.md)

## Connect

On KDE or GNOME choose **Keystone — Connect** in the application menu. To review the device identity first, use **Open without connecting** from its context menu. On Android open Keystone and tap **Connect**. On a fresh Linux or Android installation without a VPN, your device starts its own part of the shared network. The first host is active even with zero neighbors. Every other host starts the same way. On the same private LAN, they discover each other, authenticate and join automatically. If the first host leaves, the others keep running. The counter shows direct authenticated neighbors only.

**Already using a VPN?** Leave it on. [Connect through your VPN](docs/network-protocol/existing-vpn-stage-eight.md) starts a peer host on a shared private IPv4 subnet when the VPN carries multicast and allows peer traffic. No central host or enrollment code is needed. A point-to-point VPN or an isolated provider network cannot provide this automatically. If you have approved contacts, they take precedence. Keystone tries them in order and stops at the first verified peer. Linux can also launch a new app through your VPN alone or through a separately approved Keystone exit. Android keeps the current VPN and connects in the foreground.

[Nearby participation](docs/network-protocol/nearby-stage-eight.md) requires multicast and a shared private IPv4 subnet. Ordinary desktop and Android sessions advertise a fresh public key and local IP. Private links still use the enrolled identity. This mode leaves application routing and DNS unchanged. Two Linux participants can [join private routed networks](docs/network-protocol/nearby-stage-eight.md#joining-two-private-networks) by approving each other. Separate networks still need a reachable path. Relaying traffic and offering an internet exit require separate permission.

For internet access through an operator, import a [device-specific setup code](docs/network-protocol/nearby-stage-eight.md#optional-direct-internet-exit) in **Settings**. Verify the complete exit ID independently and approve the profile. Subsequent launches use the saved selection.

Linux and Android prefer hybrid X25519 + ML-KEM-768 for neighbor TLS 1.3. Classical peers remain compatible. Device signatures and the end-to-end v1 handshake remain classical. See [cryptographic scope](docs/network-protocol/cryptography-stage-eight.md).

## How participants reach one another

Each device maintains a small set of direct connections. In a [six-host test](docs/network-protocol/nearby-stage-eight.md#starting-separately-and-joining-automatically), two independent groups of three joined, separated and rejoined without restarting. Five kept all ten links after the first host shut down. In a [nine-device experiment](docs/network-protocol/nearby-stage-eight.md#three-private-networks), three pairs linked three private networks. The eight remaining devices stayed connected at every sampled point when one of those six participants left. A [separate five-device ring](docs/network-protocol/nearby-stage-eight.md#delivery-to-every-other-participant-with-consent) delivered test data in all 20 directions using two neighbors per device, explicit recipient permissions and voluntary relaying.

## Clients

| Client | Current scope |
| --- | --- |
| [Linux](net/platforms/linux/README.md) | Launch a protected application on [Bazzite KDE, GNOME or Fedora](docs/network-protocol/bazzite-stage-eight.md). An [Arch package](docs/network-protocol/linux-stage-seven.md) is also available. The [system guard](docs/network-protocol/linux-vm-stage-eight.md) is restricted to dedicated VMs. |
| [Android](net/platforms/android/README.md) | Reach a paired participant or explicitly route IPv4, IPv6 and DNS through an approved exit. [Device and update guide in Russian](docs/network-protocol/phone-stage-eight.ru.md). |
| [Windows](net/platforms/windows/README.md) and [Apple](net/platforms/apple/README.md) | Native code, build checks and platform test procedures. Driver and signed extension acceptance remains open. |

**Android DNS warning.** In isolated Android 10, 15, 16 and [17](docs/network-protocol/evidence/android-60-api37-setup.json) emulator tests, a separate app received direct DNS answers after a forced stop despite system blocking. This has not been verified on physical phones. Keep Android in closed testing. [Evidence and release gate](docs/network-protocol/daily-readiness.md#17-december-2026--daily-use-decision).

**Controlled alpha.** The current evidence covers isolated networks and an Android emulator. Field reliability, battery use on phones and independent operator interoperability still need testing. Voluntary transit can impair local UDP delivery under load.

[Bazzite KDE and Android 60](docs/network-protocol/recovery-dec23.md) · [Daily-use verification](docs/network-protocol/daily-readiness.md) · [VPN safety regression](docs/network-protocol/verification-dec23-vpn-safety.md) · [Stage eight journal](docs/network-protocol/verification-stage-eight.md) · [Long tests](docs/network-protocol/endurance-stage-eight.md) · [Transport measurements](docs/network-protocol/transport-stage-eight.md) · [UDP recovery](docs/network-protocol/udp-recovery-stage-eight.md) · [Threat model](docs/network-protocol/threat-model.md) · [Review materials](docs/network-protocol/audit-stage-eight.md)

## Implement and test KNP

The [Rust workspace](net/Cargo.toml) provides the protocol, transports, routing, policy, node and native interfaces. Use the pinned toolchain and Node.js 22 for the independent wire check. The checker uses only built-in modules.

```sh
export RUSTUP_TOOLCHAIN=1.99.1
cargo test --locked --manifest-path net/Cargo.toml --workspace
node net/conformance/check.mjs
```

[CI](.github/workflows/network-protocol.yml) checks the workspace, wire vectors, dependency locks and platform builds. The [governance proposal](docs/network-protocol/governance.md) describes compatibility and independent implementations.

Keystone-owned KNP code is available under [Apache-2.0 or MIT](net/LICENSE.md). The [licensing record](docs/network-protocol/licensing.md) covers the specification (CC BY 4.0), [canonical vectors](net/conformance/v1.json) (CC0), third-party components and the scope of the [repository terms](LICENSE.md).
