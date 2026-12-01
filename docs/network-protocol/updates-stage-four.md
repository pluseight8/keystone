# Update verification boundary

The protocol crate verifies candidate update metadata and the bytes of its selected artifact. It keeps the existing `keystone:release-update:v1` domain, Postcard encoding of the signed body and Ed25519 signature scheme. Trust comes from a channel-specific key policy installed by the client operator. KNP peer identities authorize network operations separately from release signing. [Rust verifier](../../net/crates/keystone-proto/src/update.rs)

## Metadata, artifact and version checks

1. Load a bounded Postcard record with `SignedUpdateManifest::decode`. The decoder accepts at most 128 KiB and consumes the entire record. The signature envelope accepts up to 32 entries. The metadata accepts up to 32 platform artifacts with unique labels, valid artifact digests and nonzero sizes. Trust policies reject duplicate labels and public keys so aliases cannot evade a revocation or count toward a threshold.
2. Call `verify_target` with a pinned trust policy, the authenticated rollback record, trusted wall clock and exact platform label. The manifest must be valid at that time, signed by the required number of distinct unrevoked keys and strictly newer than both the installed release and stored version floor.
3. Check the exact staged object with `verify_download`. A local size cap rejects an oversized claim before reading bytes. SHA-256 uses an 8 KiB buffer and the checker reads at most the signed size plus one byte. Short input, trailing data and hash mismatches fail. A future downloader owns transport timeouts, an approved HTTPS origin and redirects, and exclusive access to staged bytes through the install transaction.
4. After the platform has committed installation, read the installed version back independently. `record_installation` requires both the proof of verified bytes and a matching installed version. It advances the floor strictly. The 16-byte record contains the `KNPUPD1` tag and the big-endian counter. Its encoding detects malformed records. Authenticity and durable storage require the platform integration.

The independent installed version lets an updater recover the correct floor if a process stops after the platform commits an installation and before its local record is updated. The updater should initialize a new record only through the trusted provisioning path, keep one record per distribution channel and serialize update attempts. Existing records should be held under platform-restricted access with crash-safe atomic replacement and flush. Treat missing or malformed state on an existing installation as a recovery condition. Reverting an authenticated OS snapshot together with its record needs a trusted external or hardware-backed monotonic floor.

## Distribution and recovery

Platform integration must verify signer identity, publisher or bundle identity, channel policy and application signing in addition to the KNP artifact check. Android uses its package signature and the distribution channel's key rules. macOS uses the platform's signing and notarization mechanisms for the chosen channel. Windows and Linux should use the locally authorized installer or package manager and its trust policy. This stage implements the verification library and record encoding. Fetching, durable client storage, installation, key rotation and failed-install recovery remain open. [Android signing](https://developer.android.com/studio/publish/app-signing) · [Apple notarization](https://developer.apple.com/documentation/security/notarizing_macos_software_before_distribution)

Use separate, locally pinned channel trust roots and a threshold of independent release signers. With v1, a verified manifest can exclude a label from that manifest's signatures, and a client can enforce revocations supplied in its trusted policy. A later client must persist authenticated revocations and reject older trust policies. For online delivery, prefer a reviewed TUF client with role-separated root and target keys, authenticated root rotation, timestamp and snapshot freshness, and monotonic metadata versions. Test loss of one release signer, revoked or expired metadata, failed activation and restart during every durable state transition before enabling automatic update delivery. Keep a last verified installation as a recovery image. A separate recovery policy must control any use of an older image while retaining the update floor. [TUF specification](https://theupdateframework.github.io/specification/latest/)

## Regression checks

```sh
cargo test --locked --manifest-path net/Cargo.toml -p keystone-proto update::tests
```

The tests cover distinct threshold signers, revoked signers, wrong platforms, signed-body tampering, malformed or oversized envelopes, local byte caps, short and excess inputs, changed content, version readback at installation and a rollback-state encode/decode cycle. The storage cycle exercises the record format in memory.
