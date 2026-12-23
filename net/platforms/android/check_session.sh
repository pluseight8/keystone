#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0 OR MIT
# Run from the repository root on a Linux host with private user namespaces.
set -euo pipefail
profile=()
mode=normal
if [[ $# -gt 0 ]]; then
    if [[ $1 != --load && $1 != --endurance ]]; then
        echo 'Use --load for the JVM test, --endurance for repeated policy changes, or omit all arguments.' >&2
        exit 2
    fi
    mode=$1
    shift
    profile=(--release)
fi
driver=$(
    cargo test --locked --manifest-path net/Cargo.toml -p keystone-android --lib \
        "${profile[@]}" --no-run --message-format=json-render-diagnostics |
        jq -ers '[.[] | select(.reason == "compiler-artifact" and .target.name == "keystone_android"
                    and .profile.test and .executable != null) | .executable]
                 | if length == 1 then .[0] else error("Expected one Android native test executable") end'
)
test -x "$driver"
if (( ${#profile[@]} )); then
    export KNP_OUTER_NETNS
    KNP_OUTER_NETNS=$(readlink /proc/self/ns/net)
    if [[ $mode == --endurance ]]; then
        exec timeout --kill-after=5s 86600s unshare --user --map-root-user --net --pid --fork --mount-proc --kill-child -- \
            /usr/bin/python3 -IB net/platforms/android/session_endurance.py run "$@" --test-binary "$driver"
    fi
    exec timeout --kill-after=5s 420s unshare --user --map-root-user --net --pid --fork --mount-proc --kill-child -- \
        /usr/bin/python3 -IB net/platforms/android/latency-test/session_load.py "$@" --client "$driver"
fi
timeout --kill-after=5s 100s unshare --user --map-root-user --net -- \
    /usr/bin/python3 -IB net/platforms/android/session_lab.py --test-binary "$driver"
