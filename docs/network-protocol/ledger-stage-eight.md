# Cost of durable transit accounting

On Bazzite 45.20261207 a private relay and an exit replaced their usage files about 10,500 times during two 2 MiB HTTPS downloads. On Btrfs the two transfers took about 24 seconds in total. The optional Unix accounting experiment reduced that to 0.72 and 1.15 seconds in two runs. **The installed client and regular builds retain exact per-debit persistence.** The experiment can charge unused allowance after an interrupted shutdown.

## What changed

The [ledger](../../net/crates/keystone-policy/src/accounting.rs) checks UTC, daily and monthly limits against live debits for each request. Failed transmissions may already count against usage. A build with `keystone-policy/transit-reservations` can [reserve ahead](../../net/crates/keystone-policy/src/accounting/reservations.rs) on a file-backed, unmetered transit debit. The reservation adds 32 KiB per direction to the on-disk daily and monthly transit totals. File sync, replacement and parent directory sync must all succeed before those bounds can authorize reuse. A failed write invalidates prior credit.

The same bounds apply only in the same UTC second, day and month while both directional totals remain covered. With less than 64 KiB left after the debit in either period, a metered debit, a clock rollback or a quota refusal, the ledger writes the live counts. Explicit persistence and successful close also write live counts. Existing reader format, resource policy, exit consent, wire protocol and device defaults remain unchanged.

An unclean stop can consume up to **64 KiB extra per ledger** in each accounting period. Daily and monthly counters describe the same bytes. This penalty can accumulate across repeated crashes. Reopening retains the persisted upper bound. Non-transit statistics may lag until the next write. The [tests](../../net/crates/keystone-policy/src/accounting/persistence_tests.rs) cover an actual child exit before close, a simulated sync error after rename, explicit saves, exhaustion, saturated counters, period changes, rollback and changing budgets. A 384-step trace compares live decisions against exact in-memory accounting. Physical power loss and filesystem failure remain untested.

## Measurements

Each of the [eight runs](evidence/ledger-stage-eight.jsonl) used separate Linux namespaces, a new fixture and a pinned release worker. The second pass reversed the order. The host ran other tests concurrently. The elapsed times measure curl and payload verification for IPv4 followed by IPv6. The [inotify observer](../../net/platforms/linux/ledger_lab.py) covers the longer interval from client readiness through DNS, UDP and both downloads. It counts moves to `usage.json` across the relay, gateway and client directories, including background activity. A move alone cannot prove storage durability. The entire transient fixture moved between filesystems.

| Trial | Filesystem | Build | IPv4 s | IPv6 s | Replacements |
|---:|---|---|---:|---:|---:|
| 1 | tmpfs | Default | 0.117 | 0.109 | 10,432 |
| 2 | Btrfs | Default | 11.530 | 12.228 | 10,485 |
| 3 | tmpfs | Reserved | 0.054 | 0.057 | 293 |
| 4 | Btrfs | Reserved | 0.350 | 0.371 | 294 |
| 5 | Btrfs | Reserved | 0.597 | 0.557 | 292 |
| 6 | Btrfs | Default | 12.170 | 12.146 | 10,488 |
| 7 | tmpfs | Reserved | 0.205 | 0.298 | 331 |
| 8 | tmpfs | Default | 0.123 | 0.110 | 10,452 |

Both Btrfs pairs improved. The second tmpfs pair got slower despite fewer replacements. The runs establish no universal speedup or public-network throughput. All 16 payload hashes matched. The capture reported zero dropped packets and zero direct fixture packets in each run. This short workload ends after the downloads and UDP checks. Use the regular full IP fixture for failure recovery.

## Reproduce

Use the [Bazzite lab prerequisites](bazzite-stage-eight.md) with a cached Rust 1.99.1 toolchain. Choose fresh private scratch directories on the two intended filesystems. The reported filesystem and binary digest are checked against the selected pair when assembling the table. These commands produce both binaries and one trial per combination. Run the combinations in reverse order with new result filenames for the second pass.

```bash
set -euo pipefail
umask 077
out=$(mktemp -d)
disk=$(mktemp -d "$HOME/knp-lab-XXXXXXXX")
export RUSTUP_TOOLCHAIN=1.99.1
for build in default reservations; do
  flags=()
  if [[ $build == reservations ]]; then flags=(--features keystone-policy/transit-reservations); fi
  cargo build --offline --locked --release --manifest-path net/Cargo.toml \
    -p keystone-node --bin keystone-node "${flags[@]}"
  install -m 500 net/target/release/keystone-node "$out/$build"
  for fs in tmpfs btrfs; do
    scratch=/dev/shm
    if [[ $fs == btrfs ]]; then scratch=$disk; fi
    test "$(stat -f -c %T "$scratch")" = "$fs"
    TMPDIR="$scratch" python3 net/platforms/linux/full_ip_lab.py --binary "$out/$build" \
      --saved-profile --ledger-cost --result "$out/$build-$fs.json"
  done
done
cargo test --offline --locked --release --manifest-path net/Cargo.toml \
  -p keystone-policy --features transit-reservations
```
