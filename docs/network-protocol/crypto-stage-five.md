# Stage five endpoint session review

KNP 1.0 uses fresh signed X25519 exchanges when endpoints establish sessions. The regular record-count and age rotations within a session derive later epochs from the current symmetric ratchet. Capturing that ratchet permits deriving subsequent epochs for that session. Creating a fresh independent session can recover confidentiality after a transient compromise if endpoint signing keys, the random generators and the endpoints are trustworthy again. A stolen identity key requires independent revocation and re-pinning. [Wire profile](specification.md) · [Earlier review](security-stage-four.md)

## Idle retirement and replacement policy

The reference implementation asks HKDF to fill three stable, separately allocated zeroizing 32-byte buffers. Moving a session moves ownership of each allocation. The retained directional and ratchet keys have a zeroizing destructor. The previous sending key and former ratchet are wiped on epoch installation. Only the prior receive key and replay state survive for delayed records, for up to 120 seconds of the receiver's monotonic clock. The AEAD context supplied by ring is constructed for one record. Stack spills, compiler temporaries, cipher-library internals, OS swap, snapshots, hibernation and dumps are outside the erasure claim. [Key ownership](../../net/crates/keystone-proto/src/session.rs)

An epoch change wakes one node task. The task finds the earliest deadline among at most 256 active sessions and sleeps until that deadline or a later rotation notification. It sends no packets. When there is no previous epoch, it waits indefinitely. A record operation independently enforces the deadline. The timer drops idle keys when scheduled. Process suspension, a busy executor and mutex contention can delay actual erasure. Shutdown clears the active session map, and later installation observes the shutdown flag under the same map lock. Standalone library users must drive retirement from their own clock. [Runtime owner and timer regression](../../net/crates/keystone-node/src/session_lifecycle.rs)

On a live replacement, both node installation paths check the endpoint identities, fresh session ID, current major version, a monotonic negotiated minor version, and retention of an already negotiated age-rotation capability. A peer can withdraw service roles. A cold start uses the configured pin and policy. This continuity check keeps no persistent per-device floor across reinstall or restart. The signed offer and reply, independent counters/directional keys, replay and crash tests also pass with frozen 1.0 vectors. [Rust checks](../../net/crates/keystone-proto/tests/session_recovery.rs) · [Independent conformance check](../../net/conformance/check.mjs)

## Fresh exchange and open streams

TLS 1.3 distinguishes symmetric KeyUpdate from a new ephemeral handshake. CertificateVerify and Finished provide authentication and transcript confirmation. A candidate for reviewed periodic renewal is a fresh, mutually authenticated full TLS 1.3 handshake to the pinned endpoint over a bounded reliable E2E control channel. The existing neighbor TLS terminates at the first hop. A resumed PSK-only handshake cannot supply the required independent ephemeral contribution. IKEv2 also specifies competing rekeys and overlap between security associations. These precedents identify state transitions that an endpoint design must specify. [RFC 8446 §§4.4, E.2](https://www.rfc-editor.org/rfc/rfc8446.html#appendix-E.2) · [RFC 7296 §2.8](https://www.rfc-editor.org/rfc/rfc7296.html#section-2.8)

Today the responder installs a pending candidate after receiving an authenticated record under its key. The initiator installs a verified signed response, then probes the peer. The establishment API returns success after the matching authenticated probe reply. Other callers can observe the candidate during that interval. Recovery of a restarted endpoint uses an existing fresh handshake. Automatic, periodic full-session replacement remains open. [Installation paths](../../net/crates/keystone-node/src/node.rs)

A relay change inside one live E2E session can preserve an open TCP flow. The exit indexes TCP flows by source, session ID and flow ID, and checks return packets against the original session. A full endpoint session replacement does not migrate that flow. Before enabling periodic renewal, implement provisional ownership on both ends, authenticate the new transcript and pin before promotion, deterministically arbitrate simultaneous attempts, bound retries/timeouts and reserve an old receive-only slot with an expiry. Give each existing flow a tested drain or explicit reset policy. Independent external cryptographic and implementation review is still required. [Flow ownership and route tests](../../net/crates/keystone-node/tests/e2e_verification.rs)

## Symbolic handshake model

ProVerif 2.05 checked unbounded concurrent sessions between two pinned honest signing keys over a public adversary-controlled channel. The model includes both signed transcript domains, independent DH contributions and nonces, a full or declined rotation profile, distinct directional key derivations, a challenge, and an authenticated return proof. One set of runs reveals the current ratchet on the public channel. A full response profile is required for the modeled live replacement. [Keystone model](../../net/conformance/models/pinned_handshake.pv) · [ProVerif project](https://bblanche.gitlabpages.inria.fr/proverif/)

Three secrecy queries succeeded for the two epoch-zero markers and a later-epoch marker of a fresh unexposed handshake. Three non-injective correspondence queries succeeded for accepting the signed reply, installing the responder, and the initiator's establishment function receiving confirmation. Two positive controls produced reachable outcomes. A handshake can complete, and a disclosed ratchet exposes its own next-epoch marker. The model treats primitives and typed transcripts as ideal and nonces as fresh. It abstracts the counter, AAD and ratchet schedule, assumes fixed uncompromised signing keys, and omits parser bytes, timer behavior, simultaneous replacement arbitration, endpoint scheduling, memory, resources, and application-flow continuity. The correspondence for the function returning does not establish that all senders wait for confirmation. [ProVerif source and package checksum](https://opam.ocaml.org/packages/proverif/proverif.2.05/)

## Record processing cost

Six alternating release-build pairs on one logical x86-64 CPU compared the stage-four protocol crate at `0e7a32890f469471554998dfbf2f671203ee9d40` with the revised key storage. Each sample authenticates and decodes each record locally, checks equal payload bytes, and includes Postcard encoding/decoding and allocations. The fixtures process 250,000, 100,000 and 10,000 records after 1,024 warmups at each size respectively. Rust 1.99.1 and the same locked dependencies and example were used for both revisions. The median time per seal/open pair increased by about 62 ns for small records. These measurements cover the in-process record implementation. Network latency, jitter, transport scheduling and physical-device battery require different measurements.

| Payload | Before, median ns | After, median ns | Change |
| --- | ---: | ---: | ---: |
| 64 bytes | 489.9 | 551.7 | +12.6% |
| 1,200 bytes | 2,503.6 | 2,550.1 | +1.9% |
| 12,000 bytes | 21,328.2 | 21,551.4 | +1.0% |

Benchmark binary SHA-256 values were `27c604ecbc572158e9f9eab67db769ed0a490dd31ed83362c346c9cc9b16fd17` before and `84fec031fc0c7596b13c4b0b2ad6a955fddecefcc0d7708a7ab52239e440d459` after. The benchmark executable is separate from the Linux node and Android APK. [Benchmark source](../../net/crates/keystone-proto/examples/session_records.rs) · [All paired samples](evidence/session-records-stage-five.json)

## Reproduction

```sh
cargo test --locked --offline --manifest-path net/Cargo.toml -p keystone-proto
cargo test --locked --offline --manifest-path net/Cargo.toml -p keystone-node timer_retires_idle_key
node net/conformance/check.mjs
proverif net/conformance/models/pinned_handshake.pv
cargo build --locked --offline --release --example session_records --manifest-path net/Cargo.toml
net/target/release/examples/session_records
```

For the baseline copy the same example into a separate checkout of the specified stage-four commit and build using the same profile. Pin both executables to the same available logical CPU, run each once per pair and reverse the order for each subsequent pair. The example prints payload size, record count and total elapsed nanoseconds.
