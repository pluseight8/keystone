# Independent review of the stage-seven Alpha

**External review is outstanding.** Report suspected security issues through [private vulnerability reporting](https://github.com/pluseight8/keystone/security/advisories/new). Prefer a minimal synthetic reproduction. Do not include live identities, private keys or raw network captures.

## Identify the material

The [runtime](https://github.com/pluseight8/keystone/tree/30425004def089b5afa2915cb132dbb41ca6161e) is common to the local Android 0.1.8-alpha-test package and the Linux worker. The [Linux application launcher with pacing](https://github.com/pluseight8/keystone/tree/c11fea7891057939c886256df94aa5f2f3f726b6) and later lab programs have separate source revisions. See [binary and compatibility receipts](evidence/clients-stage-seven.json), [Arch build inputs](evidence/arch-package-paced-stage-seven.json), [performance evidence](applications-stage-seven.md) and [test scope](verification-stage-seven.md). The tar header identifies the full review tree including the later harnesses and documentation.

| Boundary | Review focus |
|---|---|
| Credentials and session state | Trace signed identity, fresh proof, commit and retired keys in [session ownership](session-stage-seven.md). Check cancellation at idle expiry, reservation for configured peers and behavior at both capacity limits. Shutdown removes the in-memory minimum version and capabilities. |
| Key update and replay | Verify direction and counter binding across session replacement. Repeating a key confirmation needs a fresh counter. Deterministic rotation cannot restore secrecy after disclosure of the current ratchet. Periodic fresh exchange stays off. [Previous models and assumptions](audit-stage-six.md) |
| Time and authority | Check withdrawal, introduction validity, eligibility for a cached exit, UTC rollback, restart, ledger storage and update expiry. A forward mistake may raise a persisted UTC floor for longer than the operator expects. [Measured limits](clock-stage-seven.md) |
| Queues and transit | Review semaphore ownership through partial writes and cancellation, per-link frame bounds and limits on simultaneous callers. QUIC credit already advertised cannot be retracted. Inspect the slow receiver and overload trials, including application losses. [Transport](../../net/crates/keystone-transport/src) · [IP workload](applications-stage-seven.md) |
| Endpoint isolation | Check TUN setup, DNS scope, gateway flow restrictions, status bearer lifetime and authorizations separately from network reachability. Compare [system VM](linux-stage-seven.md), [Android](../../net/platforms/android/README.md) and [peer-only adapters](../../net/platforms/README.md). |
| Native boundaries | Review [C ABI lifetimes](../../net/crates/keystone-ffi/src), ordered Apple batches, Windows shutdown propagation and JNI transition cleanup. Check immutable user approval of the exit and diagnostics allowlist. |
| Distribution | Check [license boundaries](licensing.md), source revision, key custody, signer continuity and fail-closed [update policy](updates-stage-six.md). A locally signed Alpha APK provides continuity only for its test signer. |

## Checks an independent reviewer can repeat

```sh
node net/conformance/check.mjs
python3 net/conformance/models/confirmation_loss.py
proverif net/conformance/models/pinned_handshake.pv
cargo test --locked --manifest-path net/Cargo.toml --workspace
cargo test --locked --manifest-path net/platforms/android/native/Cargo.toml
```

ProVerif 2.05 reproduced the [eight scoped queries](evidence/proverif-stage-six.json), including reachable completion and disclosure of future ratchet data as expected controls. The model and verifier hashes are unchanged. The model does not cover memory, operating systems, clocks, admission or transport scheduling. The [build workflow](https://github.com/pluseight8/keystone/actions/runs/47157821043) includes AddressSanitizer on Linux, native profile and broker checks, three dependency lockfiles, source scanning and wire compatibility.

## Reproduce the review copy

Use the tar header's commit as `REVIEW_COMMIT`. The local checksum list is separate so the archive need not embed its own hash. KNP 1.0 remains unchanged. New material consists of project-owned source, private lab procedures and aggregate results. Tool binaries and installer packages are excluded. Deployment in any jurisdiction and redistribution of built packages require separate assessment of permissions, third-party licenses and operating duties. [Existing distribution review](censorship-and-legal.md)

```sh
git archive --format=tar --prefix=keystone-audit/ "$REVIEW_COMMIT" \
  README.md LICENSE.md net docs/network-protocol .github/workflows/network-protocol.yml | gzip -n > keystone-audit.tar.gz
gzip -dc keystone-audit.tar.gz | git get-tar-commit-id
sha256sum keystone-audit.tar.gz
```
