# Endpoint key lifetime and peer continuity

A long-running KNP node can retire a peer's traffic keys, replay windows and authenticated return hop while retaining the constraints for its next handshake. Previously each retired peer continued to occupy one of the 256 endpoint session slots. This change affects local ownership and admission in KNP 1.0. The wire messages and fresh key-possession proof are the existing stage-six exchange. [Session owner](../../net/crates/keystone-node/src/session_lifecycle.rs) · [Handshake transitions](session-stage-six.md)

## State and capacity

| State | What the node retains | End of state |
|---|---|---|
| Configured peer | An explicit IP endpoint, static contact or discovery pin reserves capacity in both tables. Overlapping pins count once. | Node shutdown |
| Signed offer awaiting proof | A provisional handshake in the existing bounded initiator or responder admission table | Confirmation, supersession, cancellation or deadline |
| Confirmed session | Traffic keys, replay state and the last authenticated return hop, plus a separate continuity record | Replacement, uncertainty deadline, idle expiry or shutdown |
| Idle session | Keys stay available for up to 15 monotonic minutes since installation, the last successfully opened peer record or a locally sealed application record. | Authenticated activity renews the idle deadline. Otherwise the timer removes the live record. |
| Replacement with uncertain confirmation | Original keys, subject to the earlier of the idle deadline and the original three-second uncertainty deadline | Successful installation or key retirement |
| Retired session | Local and remote identity, most recently committed session ID, protocol version and negotiated capabilities | A verified replacement updates the record. Shutdown clears the node's memory. |

At most 256 committed key sets and 4,096 nonsecret peer records can exist at once. Distinct configured static contacts, discovery pins and the IP endpoint reserve at most 65 slots within each limit. A reservation grants no permissions. Pending handshakes consume neither budget. When the live table reaches its usable capacity, admission reclaims expired records under the session lock. It refuses new sessions if the remaining keys are still live. An exhausted continuity budget refuses a previously unknown, unreserved peer. Previously committed peers and unfilled reserved slots remain eligible subject to the live limit. [Node configuration and admission](../../net/crates/keystone-node/src/node.rs)

The continuity record prevents a retired peer from becoming a first contact again. A replacement must preserve both identities, use a different session ID, keep the protocol major version, retain or advance the negotiated version and keep key rotation if previously negotiated. Both handshake directions compare the remembered baseline before promotion. In particular, a delayed first-contact proof still sees an intervening installation after its keys have expired. There is no automatic eviction of the security floor. These records belong to one running node. Restarting even with the same identity starts a new in-memory continuity history. Persisting a floor across restarts would require a separately managed trust store. [Replacement checks](../../net/crates/keystone-proto/src/session.rs) · [Responder proof ownership](../../net/crates/keystone-node/src/admission.rs)

## Activity and retirement

Key lookup enforces the deadline even while the retirement task is waiting for CPU time or the session lock. The existing task sleeps until the next idle, uncertainty, old-epoch or provisional-initiator deadline. A new session wakes it. A successful inbound record refreshes the deadline and its return hop under the same lock. For an initiating peer, the provisional echo carries its ingress through to installation. A canceled attempt cannot overwrite the previous session's return hop. An authenticated path probe counts as received activity. Status reads, failed authentication, replay and transmitting an unanswered maintenance probe leave the idle deadline alone. A locally sealed application record can renew the session even if its eventual transport delivery fails.

Periodic fresh ephemeral replacement remains disabled. After retirement a caller can prepare the same pinned peer again using independently generated ephemeral keys and the existing proof. Application messages are never replayed by this transition. Current activity can keep a session live indefinitely. The separate previous-epoch and ambiguity deadlines still apply. Key erasure remains subject to the implementation limits described in the [key ownership review](crypto-stage-five.md).

## Checks

The churn regression generates 4,096 distinct signed peer identities and verifies encrypted probes in both directions. It advances the paused Tokio clock through successive idle windows while holding the session lock, checks both admission limits and admits the configured pin at the reserved boundary. It refuses an unseen identity at capacity and a returning peer that drops key rotation, then accepts a fresh matching handshake for that peer. Separate tests exercise idle retirement by the scheduled owner, a replay just before expiry, a delayed proof across retirement, the nonrenewable uncertainty deadline and shutdown. These are deterministic local timing tests with real cryptographic operations. Real socket and stream recovery is exercised by the node integration suite. [Lifecycle tests](../../net/crates/keystone-node/src/session_lifecycle.rs) · [Boundary tests](../../net/crates/keystone-node/src/session_boundary_tests.rs)

```sh
cargo test --locked --manifest-path net/Cargo.toml -p keystone-node --lib session_lifecycle
cargo test --locked --manifest-path net/Cargo.toml -p keystone-node -p keystone-proto
node net/conformance/check.mjs
```
