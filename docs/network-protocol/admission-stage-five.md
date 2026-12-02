# Stage five endpoint handshake admission

Each incoming KNP 1.0 handshake reaches the endpoint over an authenticated neighbor. The immediate neighbor's NodeId supplies the ingress limit, including after reconnects. An outer source ID is only a claim until the endpoint verifies the signature in the inner handshake. The two limits therefore account for different resources. The change preserves the handshake encoding, signed transcript, negotiation and proof of key possession.

| Responder resource | Local ceiling |
| --- | --- |
| Signature verification and key agreement jobs, including queued blocking jobs | Four total, two per ingress |
| Admitted first flights per rolling second, including failed authentication | 32 total, eight per ingress |
| Unconfirmed first flights, including verification jobs and sessions awaiting proof | 128 total, 16 per ingress, two per claimed endpoint |
| Session proof | 12 monotonic seconds from installation |
| Recently authenticated handshake IDs | Most recent 4,096 endpoint/session pairs |
| Established endpoint sessions | 256, checked before verification, before proof installation and at promotion |

The node checks the target, version, outer/inner session and origin, signature length, duplicate IDs and capacity before it calculates capabilities or submits verification work. Capability calculation reuses the announcement policy logic and does not sign a throwaway announcement. A synchronous reservation covers the provisional state and CPU slot before dispatch. The blocking worker owns the reservation until it returns, including when a link reader has already been cancelled. Over-limit first flights are dropped. There is no queue of waiting endpoint requests.

A verified result rechecks the original active session under the session-map lock. A concurrent change or a full session table prevents installation. Conversion from work to a pending proof preserves the ingress and endpoint quotas. An unsuccessful signature releases the slot without adding the unauthenticated ID to replay history. A failed or cancelled response send drops its own pending proof. The first valid encrypted record promotes a completed session, removes older provisional sessions for that endpoint and preserves the existing session on invalid data. Pending proofs expire on a node-owned timer, including in the absence of further traffic. A dormant node with no pending proof has no periodic handshake-expiry wakeup.

## Local verification

Run from the repository root with the pinned lockfile.

```sh
cargo test --locked --offline --manifest-path net/Cargo.toml -p keystone-node --lib admission::tests
cargo test --locked --offline --manifest-path net/Cargo.toml -p keystone-node --lib node::session_boundary_tests
```

The admission test holds two worker permits on one ingress and rejects 1,024 further synthetic endpoint labels from it. Two different ingresses can still reserve the remaining worker slots. Another test fills all 128 proof slots across eight ingresses, checks the per-ingress cap, then verifies refusal at the global limit and cleanup on shutdown. Deterministic clock inputs exercise the rolling-window reset. A shortened fixture deadline exercises idle expiry in the production timer loop.

A separate node test passes three invalid signed envelopes and 64 duplicate attempts to its local delivery method. With two responder reservations held on that fixture ingress, another client establishes a fresh session over a real loopback TLS connection and delivers authenticated application bytes. This tests bounded local pressure and progress for a separate ingress. It does not measure internet capacity, guarantee service behind a saturated shared relay, or protect against enough independent ingresses filling the global allowance. An invalid pre-authentication claim may temporarily consume a claimed endpoint slot. Existing TLS admission, initiated handshake responses, routing, data decryption, operating-system resources and bandwidth have distinct costs. No public target or external load generator is required.
