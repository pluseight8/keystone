# Linux portable updater integrity and recovery

The ordinary-user Linux portable store accepts locally supplied threshold-signed artifacts. Three stage-five regressions were reproduced through the shipped CLI. An otherwise consistent older slot passed verification after an accidental reversal of the active symlink. A two-signature release containing only the first 20 bytes of an executable could be activated. A dangling manifest symlink in the bootstrap slot appeared to be absent.

The current store independently commits the selected slot name, strict release counter, SHA-256 of the precise pinned policy and SHA-256 of the authenticated manifest. The manifest authenticates the selected executable's digest and size. The bootstrap check treats dangling links as existing entries. The ELF gate checks the complete native ELF64 header, bounded program-header table, on-disk segment ranges, load-segment alignment and memory bounds, and a file-backed executable entry point. The installer reads candidate bytes without executing them. Dynamic library availability, application semantics and publisher custody require separate checks. [ELF program loading](https://gabi.xinuos.com/elf/07-pheader.html)

## Transaction and repair

1. An exclusive directory lock serializes independent installers and readers. A writer authenticates the old selection, stages the new executable, policy, manifest and floor, then fsyncs the candidate files and directory.
2. It atomically publishes and flushes a prepared selection, switches the relative `current` symlink and flushes the store. Only then does it rename the prepared selection over the committed checkpoint, flush the store and return success.
3. On reopen, a selected, fully verified generation matching the committed checkpoint discards an unused preparation. A newer verified generation matching the prepared selection can finish committing. A different slot, changed policy, manifest or floor fails closed. These rules assume that the local filesystem and storage honor file and directory fsync and atomic rename.
4. If the selector is lost or accidentally reversed, `keystone-node update recover --store "$store"` validates the committed slot and restores its selector under the same lock. Recovery refuses ambiguous pending transactions, a damaged committed generation, or an observed higher verified active release. Try `update status` first so it can resolve an interrupted transaction. Lost checkpoint data, multiple inconsistent records or damage to the committed executable require independently authenticated recovery media and a current externally established release floor.

Stage-five stores retain their original selection and verification behavior on first read. `update status` reports `selection_checkpointed`, `version_floor`, and the active `policy_sha256`. Compare the reported floor and policy digest with an independent record when migrating. The first authenticated installation attempt creates the independent checkpoint from the current verified legacy selection. It cannot retroactively identify a rollback that preceded migration. New and migrated selections use `./slot-a` or `./slot-b`; stage-five clients refuse those selectors. Use the stage-six CLI to manage such a store. A process with the owner's privileges, or restoration of the whole filesystem and its history, remains outside this storage trust boundary.

## Reproduction

Run the CLI integration as an ordinary x86-64 or aarch64 Linux user. Test signers exist only in process memory.

```sh
cargo test --locked --manifest-path net/Cargo.toml -p keystone-node --test update_lifecycle
cargo test --locked --manifest-path net/Cargo.toml -p keystone-proto update::tests
```

The native x86-64 tests exercise both sides of the selector rename by reconstructing on-disk states from real CLI checkpoints and reopening in fresh processes. They exercise truncation at three lengths, legacy migration, changed but parseable policy, revoked signer, independent old/new thresholds, stale releases, 32 retained signer keys including revoked entries, and rejection of the 33rd. A kernel file-size limit terminates a writer mid-copy. Two concurrent retries yield exactly one activation. A changed selector can be repaired from the latest verified checkpoint. Corrupt active trust data or a higher verified selected version blocks repair.

For a separate guest power interruption, use a Debian amd64 genericcloud qcow2, KVM, QEMU, pycdlib and a Linux node binary compatible with the guest. The fixture clones the base image, attaches a read-only NoCloud seed, runs with no network card and starts the updater as an unprivileged user. The host kills the VM process after the guest stops the installer mid-copy and confirms a positive partial size. The second boot opens the store, executes its previously committed test program, retries the complete candidate and verifies execution and the advanced floor.

```sh
inputs=$(mktemp -d)
KNP_UPDATE_VM_INPUTS="$inputs" cargo test --locked --manifest-path net/Cargo.toml -p keystone-node \
  --test update_lifecycle export_power_cut_inputs -- --ignored
python3 net/platforms/linux/vm_update_cut.py --base /path/to/debian-genericcloud-amd64.qcow2 \
  --binary /path/to/keystone-node --inputs "$inputs"
```

The disconnected Debian 13 x86-64 guest base had SHA-256 `9f9426098bc304df13ad8e5009529264f99f2ea5a3c9f0fda9759f74d25ee5a0`. The stage-six updater ELF had SHA-256 `924c912803fd34f7388829ae1abb8853a389588f7f4435092349d4875922e36e`. At the hard stop it had copied 65,536 of 67,108,864 candidate bytes into the inactive slot. After the guest reboot, the previous test program executed at floor 6. Retrying authenticated the complete file and executed the selected program at floor 7. The experiment exercised a virtual power cut during an incomplete write. Other write barriers were exercised by reconstruction in the CLI tests. Physical media power-loss behavior and native aarch64 execution remain unmeasured.

## Delivery scope

The updater has no network retrieval or scheduled execution. A future Linux system package can use the platform's signed repository metadata and package manager. A future portable network channel would require authenticated root succession, freshness and consistent target selection before handing bytes to the existing installer. Rust's tough provides a TUF client for that design. Both routes require a separately provisioned release authority and review of the distribution service. [Debian apt-secure](https://manpages.debian.org/trixie/apt/apt-secure.8.en.html) · [TUF specification](https://theupdateframework.github.io/specification/latest/) · [tough implementation](https://github.com/awslabs/tough)
