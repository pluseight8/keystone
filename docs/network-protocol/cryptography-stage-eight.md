# Cryptographic dependencies and post-quantum migration

## Linux and Android neighbor TLS

The desktop and Android transport now prefer rustls X25519MLKEM768 through the AWS-LC key exchange implementation. The existing ring provider still supplies record protection and signatures. The test `negotiated_neighbor_group_prefers_hybrid_and_accepts_v1` completes a mutually authenticated TLS 1.3 handshake, checks both negotiated groups and repeats against an X25519 peer. A classical handshake remains possible. Other builds retain their original group list. No post-quantum claim applies to Ed25519 identities, application-level v1 sessions across relays or update signatures.

## Historical v1 inventory

**The original Keystone Network Protocol 1.0 used classical public-key cryptography.** This inventory covers the [4ea8b8e source tree](https://github.com/pluseight8/keystone/tree/4ea8b8ec58c8730f182618c041a891c3907388bc/net), including the Linux worker and Android code 14. The offline measurements below have no effect on a connection or a stored identity.

The [5 December statement from OpenAI and Anthropic](https://openai.com/index/joint-statement-recent-advances-cryptography/) reports mathematical weaknesses in some cryptographic methods. The authors say the findings do not affect NIST's post-quantum standards and describe no immediate threat to the public. They do not identify specific affected algorithms in that statement. It provides no basis for concluding that a particular KNP connection or key has been compromised. The [NSA advisory for US national security systems](https://www.nsa.gov/Press-Room/Press-Releases-Statements/Press-Release-View/Article/4662430/nsa-advises-immediate-transition-to-post-quantum-cryptography-to-protect-nation/) recommends inventorying public-key dependencies and accounting for future resource needs. KNP makes no claim of compliance or certification.

## Where trust is established

| Boundary | Current implementation | What a migration must preserve |
|---|---|---|
| Device and contact | [NodeId](../../net/crates/keystone-proto/src/identity.rs) hashes the v1 domain and the 32-byte Ed25519 public key with SHA-256. [Hello and announcements](../../net/crates/keystone-proto/src/wire.rs) use 64-byte signatures. [Invitations](../../net/crates/keystone-node/src/invitation.rs) require an independently checked ID. | Changing the public key changes the pin. Preserve the old identity, contact authorizations and recovery route until any successor is independently authenticated. A matching display name proves nothing. |
| Neighbor | [TLS material and configuration](../../net/crates/keystone-transport/src/cert.rs) bind a self-signed X.509 certificate to the device's Ed25519 key. TLS/TCP and QUIC use TLS 1.3, ALPN `keystone-knp/1` and the [ring provider](../../net/Cargo.toml). | Record actual negotiated exchange and authentication separately on each transport. An OS OpenSSL upgrade cannot establish what this Rust client negotiated. |
| Endpoint | [KNP E2E v1](../../net/crates/keystone-proto/src/session.rs) uses ephemeral X25519, Ed25519 authentication, HKDF-SHA256 and ChaCha20-Poly1305. The encrypted session spans relays. | Preserve both peer identities, the negotiated version and capabilities, key confirmation, replay limits, and [replacement continuity](../../net/crates/keystone-node/src/session_lifecycle.rs). Changing the adjacent TLS connection alone does not migrate end-to-end sessions. |
| Release | The [Linux update CLI](../../net/crates/keystone-node/src/cli_update.rs) provisions a separately pinned SHA-256 policy and requires at least two active release signers. [Manifest verification](../../net/crates/keystone-proto/src/update.rs) checks Ed25519 signatures, artifact length and SHA-256. | Preserve independent signers, key revocation, version floors and trust through interrupted transitions. The [GNOME archive](../../net/platforms/linux/fedora/portable.py) relies on a separately obtained digest. [APK signing](../../net/platforms/android/build.sh) depends on the application's own certificate. Neither is a KNP session key. |

The endpoint rotation flag advances symmetric key epochs from existing secret material. The age and packet thresholds do not add fresh public-key agreement. The [long-duration tests](verification-stage-eight.md) count epoch transitions separately from replacing a session. Periodic fresh session replacement remains disabled.

The [Unix state directory](../../net/crates/keystone-node/src/cli_state.rs), [Windows DPAPI](../../net/crates/keystone-node/src/cli_state_windows.rs), [Android Keystore wrapping key and encrypted file](../../net/platforms/android/DeviceKey.kt) and [Apple Keychain access group](../../net/platforms/ios/KeystoneDeviceIdentity.swift) protect the device seed differently. Both the [C ABI](../../net/crates/keystone-ffi/src/ip.rs) and [Android bridge](../../net/platforms/android/native/src/lib.rs) expect a 32-byte seed. Restoring a missing file, changing a signing algorithm and enrolling a new device need separate outcomes. No test here reads a user's keys or creates a KNP identity.

## Raw object measurements

The [offline fixture](../../net/conformance/pq_sizing.py) runs library operations on disposable in-memory keys. It serializes and reads back the public key, compares both shared secrets for each encapsulation, verifies a signature on a fixed message and requires rejection of the changed message. It emits [byte counts only](evidence/pq-sizes-stage-eight.json). The two tables use [NIST FIPS 203, table 3](https://nvlpubs.nist.gov/nistpubs/fips/nist.fips.203.pdf) and [NIST FIPS 204, table 2](https://nvlpubs.nist.gov/nistpubs/fips/nist.fips.204.pdf) as references. Parameter sets are samples for sizing. No suite has been selected.

| Key establishment | Encapsulation key (bytes) | Ciphertext (bytes) |
|---|---:|---:|
| ML-KEM-768 | 1,184 | 1,088 |
| ML-KEM-1024 | 1,568 | 1,568 |

| Signing | Verification key (bytes) | Signature (bytes) |
|---|---:|---:|
| ML-DSA-44 | 1,312 | 2,420 |
| ML-DSA-65 | 1,952 | 3,309 |
| ML-DSA-87 | 2,592 | 4,627 |

For example, ML-DSA-65 would need 5,261 raw bytes if a message carried both the key and signature. The v1 announcement limit of 4,096 bytes applies to its **unsigned body**. The signature is a separate field. A combined size comparison against that limit would be misleading. The existing key and signature encodings already rule out a direct substitution. The endpoint envelope limit is 16,448 bytes, the complete frame limit is 65,536 bytes, and the Linux update channel policy is limited to 8,192 bytes. The 1,280-byte inner IP MTU does not cap an ordered handshake stream. Measure actual encodings and peak pending state before proposing any change to these limits.

On 12 December 2026 three runs on Bazzite and three runs in a read-only Fedora 45 container without networking produced identical counts with python3-cryptography 50.0.0 and OpenSSL 4.0.3. These runs share a library implementation. They provide no independent interoperability, mobile performance, side-channel or protocol assurance. The Fedora development image includes the test dependency. No KNP runtime depends on this script.

```bash
set -o pipefail
python3 -IB net/conformance/pq_sizing.py | diff -u docs/network-protocol/evidence/pq-sizes-stage-eight.json -
```

## Evidence needed before rollout

1. **Keep the update path usable.** Demonstrate trust-policy succession, revocation, rollback refusal and recovery across interrupted updates with old and new verifiers. Keep Android signing continuity and device recovery tests separate.
2. **Evaluate a reviewed key-establishment profile.** Prioritize confidentiality of long-lived data. Use a published, independently reviewed protocol and maintained libraries. Record both neighbor and endpoint properties. A key encapsulation mechanism alone does not establish who the peer is.
3. **Version authentication and identity explicitly.** Require authenticated negotiation, stable pin semantics, unambiguous refusal of unsupported requirements, independent test vectors and old/new interoperability. Any previously required protection must survive restart and loss of a route.
4. **Measure end to end.** Check actual stream bytes, memory under bounded parallel handshakes, CPU, retries under loss, low-MTU operation, wake behavior and physical mobile energy. Require independent cryptographic review before enabling the profile. Preserve the [v1 vectors](../../net/conformance/v1.json) as a distinct compatibility target.
