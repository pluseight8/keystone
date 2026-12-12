#!/usr/bin/env bash
# Cross-build from Linux or a MinGW-w64 development shell.
set -euo pipefail
windows_src=$(cd -- "$(dirname -- "$0")" && pwd)
cd "$windows_src/../.."
target=x86_64-pc-windows-gnu
output=${CARGO_TARGET_DIR:-target}/$target/release
cargo build --locked --target "$target" --release -p keystone-node -p keystone-ffi
cargo build --locked --target "$target" --release -p keystone-node --example nearby_windows
cp -- "$output/examples/nearby_windows.exe" "$output/nearby_windows.exe"
cc=${MINGW_CC:-x86_64-w64-mingw32-gcc}
flags=(-std=c17 -O2 -Wall -Wextra -Werror)
if [[ $(uname -s) == Linux ]]; then
    scratch=$(mktemp -d)
    trap 'rm -rf -- "$scratch"' EXIT
    "${HOST_CC:-cc}" "${flags[@]}" "$windows_src/tests/host_pair.c" -o "$scratch/host-pair-test"
    "$scratch/host-pair-test"
fi
"$cc" "${flags[@]}" -municode -mwindows "$windows_src/nearby.c" \
    -liphlpapi -lole32 -lws2_32 -lgdi32 -o "$output/Keystone.exe"
"$cc" "${flags[@]}" "$windows_src/neighbor_cost.c" -lole32 -lws2_32 -o "$output/neighbor-cost.exe"
"$cc" "${flags[@]}" "$windows_src/wintun_broker.c" -lws2_32 -lbcrypt -ladvapi32 -o "$output/wintun-broker.exe"
"$cc" "${flags[@]}" "$windows_src/ip_participant.c" -I crates/keystone-ffi/include -L "$output" \
    -lkeystone_ffi -lcrypt32 -ladvapi32 -o "$output/ip-participant.exe"
