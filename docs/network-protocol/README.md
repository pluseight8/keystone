# Keystone Network Protocol

KNP is the experimental participant, relay and internet-exit protocol in this repository. A locally generated device identity works across transports and peers. An application can reach a pinned device or an explicitly selected exit. A network partition limits the set of reachable peers. No activation server, account directory or Yggdrasil component is involved.

Linux applications have exchanged TCP and DNS through an authenticated client, relay and consenting exit. A second relay has carried traffic after failure of the first. Linux and Android have a separate internet-exit mode that captures IPv4 and IPv6 default routes for their stated scope. Android retains its two-address participant mode. Windows checks include native CI and Wine. iOS and macOS have a shared packet provider and containing app. The verification record gives the exact scope of each result. [Stage-three checks](verification-stage-three.md) · [Stage-two checks](verification-stage-two.md) · [Historical baseline](verification-and-testbed.md) · [Platform matrix](platforms-and-ui.md)

[Stage-eight journal](verification-stage-eight.md) · [Bazzite and Fedora](bazzite-stage-eight.md) · [Dedicated VM](linux-vm-stage-eight.md) · [Current audit packet](audit-stage-eight.md) · [Cryptographic dependencies](cryptography-stage-eight.md)

- [Producer backlog](transport-stage-eight.md) · [TCP receive queue](tcp-drain-stage-eight.md) · [Voluntary relay budgets](relay-budget-stage-eight.md) · [Transit scheduling](relay-pacing-stage-eight.md) · [Wi-Fi consent](relay-consent-stage-eight.md) · [Transit accounting](ledger-stage-eight.md)
- [Android device guide](phone-stage-eight.ru.md) · [Relay recovery](android-relay-stage-eight.md) · [Gateway capacity](android-capacity-stage-eight.md) · [Open sockets on handover](android-handover-stage-eight.md) · [Android screen-off traffic](android-idle-stage-eight.md) · [Forced Doze](android-doze-stage-eight.md) · [UDP probe order](udp-stage-eight.md) · [UDP recovery](udp-recovery-stage-eight.md)

[Stage-seven verification and build receipts](verification-stage-seven.md) · [Transport delays](latency-stage-seven.md) · [Application delays](applications-stage-seven.md) · [Independent test procedure](wan-stage-seven.md) · [Earlier audit packet](audit-stage-seven.md)

[Stage-six hardening and exact builds](verification-stage-six.md) · [Auditor packet](audit-stage-six.md) · [Historical UDP timeout](udp-stage-six.md) · [Protected Linux installation](linux-stage-six.md)

[Stage-five verification and build digests](verification-stage-five.md) · [Fresh-key confirmation](confirmation-stage-five.md) · [Resource limits](admission-stage-five.md) · [Safe native API](ffi-stage-five.md) · [Scoped introductions](introductions-stage-five.md) · [Performance](performance-stage-five.md) · [Local Linux updates](updates-stage-five.md)

[Stage-four verification](verification-stage-four.md) · [Controlled discovery](discovery-stage-four.md) · [Security source review](security-stage-four.md) · [Performance audit](performance-stage-four.md) · [Update verification](updates-stage-four.md) · [Governance proposal](governance.md)

## Architecture and ownership

| Boundary | Responsibility, admission and failure behavior |
| --- | --- |
| [Protocol and cryptography](../../net/crates/keystone-proto/src) | Ed25519 device identities, signed capabilities, the ephemeral X25519 handshake, record authentication, replay windows and epoch changes. Invalid input stops before application delivery. Wire values, limits and failure cases are in the [specification](specification.md). |
| [Neighbor transport](../../net/crates/keystone-transport/src) | Authenticated neighbor links over QUIC or TLS/TCP. The transport validates its peer and frames bounded records. The endpoint session authenticates the final participant separately. |
| [Router and queues](../../net/crates/keystone-router/src) | Signed announcements, bounded contact and candidate tables, recent observations, fair transit queues and path selection. Failure or expiry removes a path from consideration. A local requirement and authenticated measurement gate selection. |
| [Policy](../../net/crates/keystone-policy/src) | Relay and exit permissions, cost, resource profiles, per-peer limits and private egress exclusions. The exit operator configures supported protocols, families, ports, concurrency and bandwidth. Local deny prefixes cover site-specific routed ranges and translation prefixes. A separately stored ledger controls daily and monthly allowances. |
| [Node and discovery](../../net/crates/keystone-node/src/node.rs) | Joins the above components, accepts pinned contacts, verifies advertisements, discovers bounded paths to a known destination, maintains sessions and handles failover. The CLI takes manually entered addresses or a signed invitation accompanied by a trusted pin. Fresh discovery and probing run after restart. |
| [System packet adapters](../../net/platforms/README.md) | OS-specific setup owns devices and routes. The Rust worker transfers admitted TCP/UDP IP packets between explicitly assigned addresses. Android uses JNI, Apple and Windows share the bounded C packet ABI, and Linux accepts preconfigured descriptors. |
| [Control and release verification](../../net/crates/keystone-node/src/control.rs) | Local bearer-authenticated status, role/profile changes, observed RTT, counters, limits and route history. A separate [signed manifest verifier](../../net/crates/keystone-proto/src/update.rs) supports a threshold, revocation and installed-version check. The local Linux portable updater activates an artifact and its durable trust policy together. Other platforms use their native distribution authority. |

Read the [wire specification and conformance vectors](specification.md), [threat model](threat-model.md), [OS support and interface](platforms-and-ui.md), and [research on network interference and Russian law](censorship-and-legal.md). The research distinguishes measurements in Russia, foreign evidence, technical hypotheses and role-specific legal questions.

## Repository audit and migration

The working checkout was on `main` at `face91f`. It already contained an untracked Rust workspace and network-protocol drafts. This implementation extends that work. The root package defines Node 22, pnpm 9 and the TypeScript product workspaces. The core uses Hyperswarm, HyperDHT and libsodium for application objects. The object gateway has an explicit, different contract. The Tauri desktop host already uses Rust and separates identity storage from application state. The original build workflow covers product artifacts. The additional network workflow exercises the Rust workspace, independent encoding, Linux namespace tests and unsigned Apple target builds when run on CI. [Product manifest](../../package.json) · [Connectivity](../connectivity.md) · [Product CI](../../.github/workflows/build.yml) · [Protocol CI](../../.github/workflows/network-protocol.yml)

Rust keeps one authenticated packet parser, policy engine and session implementation across OS boundaries. The native extension process can link the C ABI without embedding a JavaScript runtime. Tokio, ring, rustls and Quinn provide established implementations of scheduling, cryptography and protected transport. Their use still leaves the KNP handshake composition, trust decisions and routing policy to review. [Workspace and versions](../../net/Cargo.toml) · [Pinned dependencies](../../net/Cargo.lock)

The existing TypeScript application keeps its object identity, authorization and delivery contract. The next integration step is an opt-in product host that pairs a device, explicitly selects the destinations to capture and reports OS-confirmed routes. An application losing its KNP path must surface that loss. A migration to KNP-backed object transport should negotiate the feature, maintain object signatures and ACLs, and be tested between two independently upgraded clients. Test a five-platform rollout in stages starting with physical Android and native Windows, then provision and exercise the signed Apple extensions. Evaluate independently operated WAN paths after the endpoint, resource and platform boundaries pass local tests.

## Rights and independent implementations

Keystone-owned KNP code uses `Apache-2.0 OR MIT`, the specification uses CC BY 4.0, and the canonical interoperability bytes use CC0. Third-party material keeps its original terms. A separate royalty-free patent commitment for independent implementations remains subject to rights-holder agreement. [Licensing, provenance and distribution notices](licensing.md) · [Frozen vectors](../../net/conformance/v1.json) · [Independent JavaScript check](../../net/conformance/check.mjs)
