#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0 OR MIT
# Run in a disposable Fedora container on a read-only, full-history source checkout.
set -euo pipefail
test -f /run/.containerenv || test -f /.dockerenv
if (( $# )); then
    test "$#" = 1 && test "$1" = --export || exit 2
    test -d /result && test -z "$(ls -A /result)" || exit 2
fi
cd /src
git config --global --add safe.directory /src
python3 -IB net/conformance/pq_sizing.py | diff -u docs/network-protocol/evidence/pq-sizes-stage-eight.json -
export CARGO_TARGET_DIR=/tmp/knp-target
cargo fetch --locked --target x86_64-unknown-linux-gnu --manifest-path net/Cargo.toml
cargo build --locked --release --manifest-path net/Cargo.toml -p keystone-node --bin keystone-node
binary=$CARGO_TARGET_DIR/release/keystone-node
worker=$(git rev-parse HEAD)
digest=$(sha256sum "$binary" | cut -d' ' -f1)
linux=net/platforms/linux
python3 -B "$linux/fedora/test_modes.py"
python3 -IB "$linux/fedora/test_setup.py"
python3 -B "$linux/test_system_routing.py"
python3 -B "$linux/fedora/test_guest_seed.py" "$binary"
mkdir /tmp/packages
for release in 1 2; do
    for format in portable rpm-source; do
        python3 "$linux/arch/build_package.py" --binary "$binary" --worker-commit "$worker" \
            --worker-sha256 "$digest" --release "$release" --format "$format" --output /tmp/packages
    done
    "$linux/fedora/build_rpm.sh" /tmp/packages/*-"$release".rpm-source.tar /tmp/packages
done
python3 -B "$linux/fedora/test_portable.py" /tmp/packages/*-1.portable.tar /tmp/packages/*-2.portable.tar
python3 -IB "$linux/fedora/test_bundle.py" /tmp/packages/*-1.portable.tar /tmp/packages/*-2.portable.tar
"$linux/fedora/test_rpm.sh" /tmp/packages/*-1.*rpm /tmp/packages/*-2.*rpm
if (( $# )); then
    install -m 0644 /tmp/packages/*.portable.tar /result/
    install -m 0755 "$binary" /result/keystone-node
    cd /result
    sha256sum *.portable.tar keystone-node > SHA256SUMS
fi
