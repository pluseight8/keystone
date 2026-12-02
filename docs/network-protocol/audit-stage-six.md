# External review packet for KNP 1.0

The frozen stage-six Linux and Android sources include both the cutover fix and a follow-up that keeps ready-but-unpolled provisional keys under the retirement timer. [Frozen audit tree](https://github.com/pluseight8/keystone/tree/4b91c8b5ad8664e624ce68ad0b8511681833c711) · [Initial cutover change](https://github.com/pluseight8/keystone/commit/a7f80f954f72a934499c403894981c4302b8547d) · [Key ownership correction](https://github.com/pluseight8/keystone/commit/d9ded9b) The threat model assumes pinned signing identities and independently authorized peers and exits. A relay or transport can delay, reorder, discard or replay records. A transient disclosure of a session ratchet and theft of an identity signing key require different recovery procedures. [Wire specification](specification.md) · [Threat model](threat-model.md) · [Reference encoding and independent checker](../../net/conformance)

| Review question | Source and evidence |
| --- | --- |
| What authenticates a fresh session, counters and the negotiated security floor? | [Cryptographic record implementation](../../net/crates/keystone-proto/src/session.rs), [symbolic authentication and secrecy model](../../net/conformance/models/pinned_handshake.pv), [model assumptions and prior results](crypto-stage-five.md) |
| Which candidate owns a proof? When can applications use new keys? | [Provisional initiator](../../net/crates/keystone-node/src/initiation.rs), [responder admission](../../net/crates/keystone-node/src/admission.rs), [local retirement](../../net/crates/keystone-node/src/session_lifecycle.rs), [normal node entry points](../../net/crates/keystone-node/src/node.rs) |
| What happens when confirmation, application paths or the process fail? | [Transitions and data-flow behavior](session-stage-six.md), [loss model](../../net/conformance/models/confirmation_loss.py), [real socket tests](../../net/crates/keystone-node/src/session_boundary_tests.rs), [Internet TUN regressions](../../net/crates/keystone-node/tests/internet_tun.rs), [exit-stream checks](../../net/crates/keystone-node/tests/e2e_verification.rs) |
| What evidence supports long-running delivery and routing? | [IPv6 timeout investigation](udp-stage-six.md), [receipt acceptance contract](day-stage-six.md), [graph oracle, workload and seeds](routing-stage-six.md) |

## Secrecy and identity

The existing ProVerif 2.05 model assumes ideal cryptography, fixed pinned signing keys and fresh DH contributions. A full handshake is reachable. A disclosed symmetric ratchet exposes its own next epoch. The previous run kept the new independently established session secret under its assumptions and established three non-injective authentication correspondences. Inspect each query and its positive controls. Actual memory erasure, key theft, RNG behavior and parser correctness require implementation review. [Stage-five queries and results](crypto-stage-five.md)

## Local timers, loss and concurrency

The standard-library Python checker exhaustively traverses three small transition systems. In the confirmation system an authenticated record can be delivered late, reordered or withheld forever. Repeated delivery of an accepted sequence number has no further effect. Three send opportunities carry one logical challenge under independent counters. A valid echo is available only after the responder installed the candidate. At the proof deadline the initiator stops accepting echoes. At the retirement deadline its prior traffic key becomes unusable. Both deadlines use the initiator's monotonic clock.

| Bounded check | With the implementation rule | With that rule removed |
| --- | --- | --- |
| Opposite live session IDs after the retirement deadline | 0 of 195 reachable states | 19 of 195 reachable states |
| Stale competing proof overwrites a newer inbound installation | 0 of 5 states | 2 of 5 states |
| No outbound initiator survives two overlapping authenticated offers | 0 reachable terminal states with that outcome | 1 terminal state with that outcome |

The checker also forces a lost first echo and a delivered retry with both endpoints on the fresh key. Permanent loss can leave one endpoint with disabled keys and the other with a live session. Progress requires another authenticated exchange and a usable path. The crossed-offer check covers both delivery orders after two outstanding starts. The three systems are separate bounded abstractions. They do not prove global liveness across arbitrary numbers of peers, starts, crashes or timer schedules. The duplicated-record abstraction assumes the Rust AEAD and replay checks accept each sequence number at most once. Records already sealed before retirement and application work already accepted can finish later.

```sh
python3 net/conformance/models/confirmation_loss.py
proverif net/conformance/models/pinned_handshake.pv
node net/conformance/check.mjs
cargo test --locked --manifest-path net/Cargo.toml -p keystone-proto -p keystone-node
```

## Questions for independent review

1. Examine races between cancellation, stream creation, a responder proof and an already queued or sealed packet. Check lock ownership and release on shutdown.
2. Assess persistent identity compromise, version floors across restarts, bounded table saturation and clock/suspend behavior under resource pressure.
3. Review the composition of the signed transcript, directional derivations, replay windows and symmetric epoch rotation. Validate mixed-version loss cases using independent implementations.
4. Evaluate the residual loss of connection continuity for real applications and whether a future negotiated change is needed before enabling periodic fresh ECDHE. Periodic replacement remains disabled by default.

IKEv2 discusses simultaneous rekey and separate security associations. QUIC describes the effect of acknowledgment loss on key transitions. These provide engineering comparisons for this independent protocol. External cryptographic review remains open. [RFC 7296 §2.8](https://www.rfc-editor.org/rfc/rfc7296.html#section-2.8) · [RFC 9001 §6](https://www.rfc-editor.org/rfc/rfc9001.html#section-6)
