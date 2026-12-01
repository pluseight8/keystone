#!/usr/bin/env bash
# A bounded libFuzzer run using the stable Rust LLVM pass on Linux.
set -euo pipefail
cd -- "$(dirname -- "$0")"
target=$(rustc -vV | sed -n 's/^host: //p')
export RUSTFLAGS="-Cpasses=sancov-module -Cllvm-args=-sanitizer-coverage-level=3 -Cllvm-args=-sanitizer-coverage-inline-8bit-counters -Cllvm-args=-sanitizer-coverage-pc-table -Cforce-frame-pointers=yes"
cargo build --locked --release --target "$target" --bin wire
corpus=$(mktemp -d)
trap 'rm -rf -- "$corpus"' EXIT
# Postcard encodings of a one-peer exchange request, keepalive and data envelope.
printf '\002\001' > "$corpus/peer-exchange"
printf '\007\001\002' > "$corpus/keepalive"
printf '\002\000\001\000\001\052' > "$corpus/data"
# A full-size serialized data envelope exercises admission at larger lengths.
# The body is a local parser fixture, unrelated to any active crypto session.
{ printf '\002\000\001\000\200\200\001'; head -c 16384 /dev/zero; } > "$corpus/data-16k"
mkdir -p artifacts
"${CARGO_TARGET_DIR:-target}/$target/release/wire" "$corpus" \
    -seed=1 -runs="${1:-100000}" -max_len=65537 -timeout=5 -rss_limit_mb=512 \
    -artifact_prefix=artifacts/
