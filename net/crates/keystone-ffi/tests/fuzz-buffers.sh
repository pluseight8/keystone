#!/usr/bin/env bash
# Linux, matching LLVM/Clang sanitizer runtimes. RUSTC_BOOTSTRAP opts this
# individual build of stable Rust into experimental ASan instrumentation.
set -euo pipefail
cd "$(dirname "$0")/../../.."
target=$(rustc -vV | sed -n 's/^host: //p')
export CARGO_TARGET_DIR="${CARGO_TARGET_DIR:-$PWD/target/ffi-sanitized}"
export RUSTC_BOOTSTRAP=1 RUSTFLAGS=-Zsanitizer=address
build="$CARGO_TARGET_DIR/$target/debug"
cargo rustc --locked --target "$target" -p keystone-ffi --lib -- \
    -Cpasses=sancov-module -Cllvm-args=-sanitizer-coverage-level=3 \
    -Cllvm-args=-sanitizer-coverage-inline-8bit-counters \
    -Cllvm-args=-sanitizer-coverage-pc-table
scratch=$(mktemp -d)
trap 'rm -rf -- "$scratch"' EXIT
clang -pthread -std=c17 -Wall -Wextra -Werror -fsanitize=fuzzer,address \
    -I crates/keystone-ffi/include crates/keystone-ffi/tests/fuzz_buffers.c \
    -L "$build" -Wl,-rpath,"$build" -lkeystone_ffi -o "$scratch/fuzz-buffers"
mkdir "$scratch/corpus"
printf '%s' '{"link_type":"Cellular","metered":true,"roaming":false,"os_data_saver":false,"captive_portal":false,"interface_id":"fixture","battery_percent":80,"charging":false,"thermal":"Nominal","own_app_active_load":false}' > "$scratch/corpus/underlay"
head -c 32 /dev/zero > "$scratch/corpus/seed-length"
head -c 4097 /dev/zero > "$scratch/corpus/large"
"$scratch/fuzz-buffers" -seed=1 -runs="${1:-20000}" -max_len=4097 \
    -timeout=10 -rss_limit_mb=512 -artifact_prefix="$scratch/" "$scratch/corpus"
