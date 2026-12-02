# Local portable updates on Linux

`keystone-node update` manages a portable copy of the Linux node under an ordinary user account. The active path is `STORE/current/keystone-node`. Running instances continue on their original executable until their owner restarts them. Distribution packages, privileged helpers and system services have separate installation authorities. The CLI uses local files only.

## Provision one release channel

The operator selects a release channel independently of KNP neighbors, contacts and internet exits. Its UTF-8 policy contains `policy_version` (initially 1), `initial_floor` (the independently established release counter), `threshold`, `keys` (pairs of unique labels and 64 hex public-key digits) and `revoked` (known signer labels). At least two distinct active Ed25519 keys must meet the configured threshold. Operational control of those keys by independent people or systems requires a distributor procedure.

Obtain the SHA-256 of the precise policy file over an independently authenticated channel. The existing private parent and new store both belong to the installing account. Use a local filesystem with reliable file/directory fsync, atomic rename and advisory locking. Symlinked directory components and group-writable parents are rejected. The following commands illustrate a provisioned operator workflow. No Keystone distributor production policy or signing secret is included.

```sh
parent="$HOME/.local/share/keystone-portable"
install -d -m 0700 "$parent"
keystone-node update init --store "$parent/channel" \
    --policy "$policy_file" --policy-sha256 "$independent_policy_digest"
keystone-node update install --store "$parent/channel" \
    --manifest "$signed_postcard_file" --artifact "$portable_elf_file"
keystone-node update status --store "$parent/channel"
```

The exact signed target label is `linux-x86_64-portable-keystone-node` or `linux-aarch64-portable-keystone-node`. Metadata freshness uses the system wall clock at verification. KNP's existing verifier checks distinct unrevoked signatures, the release counter, exact artifact size and SHA-256. A metadata envelope is limited to 128 KiB and each binary to 256 MiB. The installer checks the ELF class, byte order, executable type and machine. A valid publisher signature and the architecture fields alone cannot make distributed code trustworthy or runnable on every distribution.

## Commit, interruption and key succession

1. An OS file lock serializes changes. Open verifies the current private slot, floor, policy, archived signed manifest and active executable digest. The archived signature is checked at its issue time so a previously valid installed release remains inspectable after metadata expiry. New candidates always undergo a current-time check. An incomplete or inconsistent active slot requires independent recovery.
2. The inactive slot receives a bounded copy and is reopened for verification. The installer writes its authenticated manifest and policy and derives the new floor after rereading the installed slot's signed release counter. This checks the package metadata and exact executable bytes. It does not interpret an internal application version by running candidate code.
3. The executable, metadata, floor and slot directory are flushed. A single atomic rename of a relative symlink selects the entire generation. The parent directory is flushed before success. Reopening also flushes the observed selection before recycling the inactive slot. A killed writer releases the lock. Its unfinished inactive files are replaced on the next verified attempt. The CLI never automatically rolls back to an older generation.
4. To change authority, supply the independently obtained successor policy digest and a newer release manifest authenticated under **both** old and new thresholds. `update rotate` publishes that policy, binary and rollback floor in the same commit. The policy counter advances exactly one, preserves its bootstrap floor and cannot lower the signature threshold. Every historical key/label remains represented and a revoked label stays revoked. This bounds a channel to 32 historical keys. An unavailable old quorum needs an independent recovery procedure.

```sh
keystone-node update rotate --store "$parent/channel" \
    --policy "$successor_policy_file" --policy-sha256 "$independent_successor_digest" \
    --manifest "$jointly_signed_manifest" --artifact "$new_portable_elf_file"
```

The out-of-band digest authenticates the successor policy itself. The two sets of release signatures authorize the exact transition artifact. This offline flow has no TUF timestamp/snapshot or online root-metadata client. TUF 1.0.37 defines those distinct roles and sequential root updates. An online distributor still needs its own trusted root and reviewed delivery integration. A malicious process running as the same user, privileged modification or restoration of the entire storage volume and its floor are outside the local access-control boundary. [TUF specification](https://theupdateframework.github.io/specification/latest/)

## Reproduction

```sh
cargo test --locked --manifest-path net/Cargo.toml -p keystone-proto update::tests
cargo test --locked --manifest-path net/Cargo.toml -p keystone-node --test update_lifecycle
```

Run the lifecycle test as an ordinary Linux user. It creates a private temporary directory and ephemeral release signers, then drives the shipped CLI in independent processes. On x86-64 Linux it executed an authenticated system-provided ELF fixture, rejected a changed same-length file, and received `SIGXFSZ` when the kernel interrupted a writer mid-copy. The old release remained usable. Two concurrent retries produced one activation. Later cases checked both succession quorums, bad policy pins, signer revocation, stale releases, and a missing active floor. These tests cover process termination on a live filesystem. Storage power loss, long-term distributor custody, native package installation and aarch64 Linux runtime acceptance still need independent testing.
