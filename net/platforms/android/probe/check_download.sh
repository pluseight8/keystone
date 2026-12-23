#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0 OR MIT
# Exercise the app's download code in a fresh JVM with a loopback-only peer.
set -euo pipefail
umask 077
src=$(cd -- "$(dirname -- "$0")" && pwd)
work=$(mktemp -d)
# A relative TMPDIR must still resolve to the same directory after cd.
if [[ "$work" != /* ]]; then work="$PWD/$work"; fi
trap 'rm -rf -- "$work"' EXIT
cd "$work"
javac --release 8 -d . "$src/LoadProbe.java"
javac --release 17 -cp . -d . "$src/DownloadCheck.java"
PROBE_STORE_PASS=$(openssl rand -hex 24)
export PROBE_STORE_PASS
keytool -genkeypair -alias probe -keyalg EC -groupname secp256r1 -validity 1 \
    -dname 'CN=Loopback test' -ext SAN=ip:127.0.0.1 -keystore probe.p12 \
    -storetype PKCS12 -storepass:env PROBE_STORE_PASS -noprompt
java -cp . org.keystone.net.probe.DownloadCheck
