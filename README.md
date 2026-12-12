<div align="center">

<img src="branding/logos/logo+text-of-logo.png" alt="Keystone" width="560">

# Keystone Network Protocol

**An open reference protocol for authenticated IP transport between participants, relays and explicitly selected internet exits.**

[Specification](docs/network-protocol/specification.md) · [Clients](net/platforms/README.md) · [Verification](docs/network-protocol/README.md) · [Русская документация](docs/ru/README.md) · [Super App](#super-app) · [Contributing](CONTRIBUTING.md)

</div>

Each participant generates a local identity. Devices use the same KNP wire protocol across transports. Linux and Android can carry ordinary application IP through an explicitly pinned exit. Participants may opt into forwarding encrypted traffic. Exit operators set admission and egress policy separately. Authentication proves identity and route measurements establish reachability. Choosing to trust an endpoint or delegate internet traffic remains a local decision.

| Starting point | Verified scope |
| --- | --- |
| [Linux](net/platforms/linux/README.md) | [Bazzite GNOME installation](docs/network-protocol/bazzite-stage-eight.md), local Fedora RPM and Arch package for a protected application. The system guard is restricted to dedicated VMs. |
| [Android](net/platforms/android/README.md) | Test VPN client with saved profiles, signed contact import, backup recovery, Always-on and Lockdown on an Android 15 emulator. |
| [Windows](net/platforms/windows/README.md) and [Apple](net/platforms/apple/README.md) | Native Rust and build checks. The platform runbooks specify installation, signing and runtime checks still required |
| [Protocol and research](docs/network-protocol/README.md) | Threat model, conformance vectors, bounded discovery, platform measurements and release criteria |

Initial contacts and trust in a device or internet exit are local choices. Signed introductions can supply current addresses for specific authorized neighbors. A prepared exit path can survive a relay change, and the scoped clients stop protected traffic when every authorized path fails. The stage-seven Alpha bounds reliable transport queues, retires idle keys, checks signed authority after clock changes and exposes route quality and traffic counters. Optional Linux IP pacing helped games and voice in an overloaded fixture while dropping much of the offered video. Forwarding other participants' traffic can still hurt local delivery. All clients share KNP 1.0.

[Stage-eight test journal](docs/network-protocol/verification-stage-eight.md) · [Transport measurements](docs/network-protocol/transport-stage-eight.md) · [UDP probe order](docs/network-protocol/udp-stage-eight.md) · [Stage-seven reference](docs/network-protocol/verification-stage-seven.md) · [Audit packet](docs/network-protocol/audit-stage-eight.md)

## Development

Bazzite GNOME is the primary Linux development and test host for KNP. The [Fedora 45 workflow](docs/network-protocol/bazzite-stage-eight.md) keeps build dependencies in a rootless container. Run the protected application tests on the host. The Rust workspace pins 1.99.1 in `net/rust-toolchain.toml`. From the repository root, select the same toolchain explicitly.

```sh
export RUSTUP_TOOLCHAIN=1.99.1
cargo test --locked --manifest-path net/Cargo.toml --workspace
node net/conformance/check.mjs
```

See the [protocol verification guide](docs/network-protocol/assurance-stage-three.md) for controlled Linux, Android and VM checks. The [Network protocol workflow](.github/workflows/network-protocol.yml) tests Rust and wire compatibility, audits dependency locks and builds platform targets. The [open governance proposal](docs/network-protocol/governance.md) describes how to propose wire changes and validate independent clients.

## Super App

The original Keystone local-first application remains in this repository. It includes local identity, search, planning, documents and AI across hardware the user controls. Its application object network and host contracts remain documented alongside KNP.

### Application model

Keystone brings personal information and actions into one object-aware
product. A captured thought can become a task or a Vault note. A web page can
be kept as an offline archive. A PDF is a File viewed through Documents. A
photo remains a media asset, not a second copy in every album. The same
references can be opened from Search, Daily Layer, workspaces, devices or
explicit sharing flows.

The product is useful for one person first. Personal AI, Memory, Vault,
Browser, Web Library, Calendar, Tasks, Workboards, Files, Documents, Photos,
Contacts, Mail, Maps, Subscriptions, Search, Skills and device continuity do
not require another Keystone user. With other people or trusted devices,
Keystone adds messaging, calls, shared folders and spaces, collaboration,
Nearby Exchange and bounded agent interaction. Come for the product. Stay for
the network.

### Available application surfaces

- A local-first core for identity, signed objects, permissions, encrypted
  transport, durable state and offline reconciliation.
- Personal surfaces for Home/Daily Layer, Messages, Calls, external Mail,
  Contacts, Calendar, Tasks, Workboards, Files, Shared Folders, Vault,
  Documents, Photos, Browser, Web Library, Subscriptions, Maps and Capture.
- Local search, Personal Memory, optional local model runtimes, Agents,
  Skills, bounded automation and explicit owner approvals.
- Trusted-device Continuity, Nearby Exchange, collaboration, content-addressed
  transfer and a Keystone Network that can use direct, local, nearby or
  delayed paths when the host and policy allow them.
- Desktop, mobile, web and browser-companion host boundaries. Native capability
  availability is reported honestly; a validation result on one host is not a
  physical-support claim for every platform.

### Application principles

- **Models propose. Policy decides. The user authorizes consequences.** Model
  output, remote content and imported data are untrusted until the relevant
  policy and consent checks pass.
- **Transport is not authority.** A route, relay, content hash, path, Contact
  or nearby endpoint never grants identity, trust or access.
- **One object, one owner.** Surfaces project canonical objects instead of
  creating a new store for every feature.
- **Private by default.** Disclosure, external-provider access, publication,
  device placement and collaboration are explicit actions.
- **Native hosts have native authority.** The shared core is platform-neutral;
  Tauri, Expo and other hosts provide narrow OS capabilities and permissions.
- **Bounded participation.** Queues, caches, retries, relay work and background
  activity have resource limits. OS permission, battery and thermal policy are
  authoritative.
- **No mandatory Keystone service.** Keystone has no required Keystone cloud,
  account service, telemetry collector, model vendor or central social graph.

### Application development

The earlier application checks used Omarchy (Arch Linux-based
distribution) with Node `v22.23.2`, pnpm `9.15.0` and package engine
`>=22 <23`. The project does not require Omarchy at runtime. Check the actual
host before platform-specific work; do not assume GNOME, Flatpak, apt or dnf.

```bash
corepack enable
corepack prepare pnpm@9.15.0 --activate
pnpm install --frozen-lockfile

pnpm tsc
pnpm test
pnpm build
pnpm docs:check
```

Run commands from the repository root. Use `pnpm dev` for the web shell. The
desktop host needs Rust and the Tauri prerequisites; mobile needs a native
development/production build, JDK/Android tooling for Android, and macOS/Xcode
for iOS. Expo Go is not a supported substitute for the custom native modules.

Focused suites, real-network evidence and platform release gates are described
in [Development](docs/development.md) and [Release and evidence](docs/release.md).

### Application documentation

Start with the product model, then use the owner document for the area you are
working on:

| Area | Canonical document |
| --- | --- |
| Product and user model | [Product](docs/product.md) |
| System design and host boundaries | [Architecture](docs/architecture.md) |
| Keystone Network and delivery | [Connectivity](docs/connectivity.md) |
| Experimental distributed IP and exit protocol | [KNP specification, clients and verification](docs/network-protocol/README.md) |
| Trust, authorization and hostile input | [Security](docs/security.md) |
| Local AI, agents and egress | [AI](docs/ai.md) |
| Plugins and Skills | [Plugins](docs/plugins.md) |
| Development and validation | [Development](docs/development.md) |
| Release evidence and readiness | [Release and evidence](docs/release.md) |
| Files, Documents, Photos, Web Library and Capture | [Files](docs/files.md), [Documents](docs/documents.md), [Photos](docs/photos.md), [Web Library](docs/web-library.md), [Capture](docs/capture.md) |
| Tasks, Workboards, Calendar and Inbox | [Tasks](docs/tasks.md), [Calendar](docs/calendar.md), [Universal Inbox](docs/inbox.md) |
| People and external communication | [Contacts](docs/contacts.md), [Mail](docs/mail.md), [Messaging](docs/messaging.md) |
| Maps, feeds and devices | [Maps](docs/maps.md), [Subscriptions](docs/subscriptions.md), [Continuity](docs/continuity.md), [Nearby Exchange](docs/nearby-exchange.md) |

Technical references are linked from those canonical pages. The [Russian
documentation index](docs/ru/README.md) follows the same structure.

### Application release status

This repository contains the current Release 0 development snapshot. Release
readiness is evidence-based and platform-specific; missing signing or provider
credentials remain release configuration, not product behavior. See
[Release and evidence](docs/release.md) for the current boundary. The next
release has not started.

## Contributing

Read [CONTRIBUTING.md](CONTRIBUTING.md) before submitting code, documentation,
tests or design changes. The Keystone product uses the
[Keystone Source-Available License](LICENSE.md). The KNP materials use the
[separate protocol grants](docs/network-protocol/licensing.md).
