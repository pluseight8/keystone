# C ABI v2 for embedded nodes

The shared Apple packet-tunnel provider and the unelevated Windows IP participant use the versioned functions in the [C header](../../net/crates/keystone-ffi/include/keystone_net.h). Android uses a separate JNI bridge. This change keeps the KNP 1.0 wire format.

## Buffer ownership

The caller supplies a byte count and initialized storage that stays valid throughout each call. The native side borrows inputs and writes into exclusive caller-owned outputs. Text results contain exactly the reported number of bytes. They need no terminator or native deallocation. A short status/identity buffer yields an error without a partial write. Each input must occupy one allocation. The embedding remains responsible for pointer validity and aliasing. [Rust slice safety contract](https://doc.rust-lang.org/std/slice/fn.from_raw_parts.html)

| Input | Bound |
| --- | --- |
| Participant name | 1–128 UTF-8 bytes, control characters rejected |
| Underlay document | 1–4,096 UTF-8 JSON bytes |
| Device seed and public ID | Exactly 32 input bytes and 64 hex output bytes |
| Pinned peer configuration | 1–1,024 JSON bytes |
| IP packet | 1–1,280 bytes, receive capacity at least 1,280 |

The legacy entry points remain available for existing binaries. Their raw handle requires the owner to interrupt packet I/O and join every caller before freeing the node. Their two C-string inputs require a reachable NUL and returned strings require exactly one matching `ks_string_free`.

## Close and callback behavior

V2 reserves one of 16 process-wide slots before opening listeners or contacting the configured peer. Slot IDs increase monotonically and cannot wrap. A failed constructor returns its slot. One close claims a live ID, interrupts packet I/O, drains calls already admitted to that node, shuts down the worker runtime and releases the slot. A late call cannot address a replacement node. The handle is an identifier within a trusted process. It carries no cross-process authorization.

One packet reader and one sender may run together. Concurrent same-direction operations return busy. A negative send result must be handled without blindly replaying the packet. Synchronous node calls need a live native thread outside an entered Tokio runtime. Handle operations reject entry from an incompatible thread with `-6`. Close from such a thread leaves ownership available for a correctly dispatched close.

The core schedules no foreign callbacks. Swift invalidates the active channel on its serial lifecycle queue, wakes the native reader, drains registered send/receive work and completes pending stop requests. A late OS packet callback checks the same channel identity before entering native I/O. Windows wakes and joins its pipe/packet pumps before completing participant teardown. Signed Apple extension runtime and a real Wintun host remain separate acceptance checks.

## Reproduction on Linux

```sh
cargo test --locked --manifest-path net/Cargo.toml -p keystone-ffi
RUSTC_BOOTSTRAP=1 RUSTFLAGS=-Zsanitizer=address \
  cargo test --locked --manifest-path net/Cargo.toml \
  --target x86_64-unknown-linux-gnu -p keystone-ffi
bash net/crates/keystone-ffi/tests/fuzz-buffers.sh 50000
bash net/platforms/windows/build-gnu.sh
```

The tests cover malformed/count-limited buffers, unchanged output on errors, registry exhaustion and concurrent constructors, independent replacements, concurrent close/status, a blocked pinned reader, legacy interoperability and actual loopback packet transfer. An execution of the C harness found that glibc can destroy the main thread’s Tokio context before C `atexit` handlers run. V2 now detects that lifecycle condition before entering the runtime. The harness completes close on a live thread.

The final Clang 23.1.3 / Rust 1.99.1 ASan and libFuzzer run completed 50,000 inputs (seed 1, maximum 4,097 bytes). Sanitizer coverage instruments the ABI crate, with AddressSanitizer on Rust target crates and the C harness. It exercises existing allocations, valid and mutated underlay documents, bounded names, packet input lengths and identity output capacities. It does not dial input-controlled addresses. ASan does not establish race freedom or safety for an embedding that breaks the pointer contract.
