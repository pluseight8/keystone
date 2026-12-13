#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0 OR MIT
set -euo pipefail
umask 077
ulimit -c 0
src=$(cd -- "$(dirname -- "$0")" && pwd)
: "${ANDROID_HOME:?Android API 35 SDK}" "${JAVA_HOME:?JDK 17}"
out=$(realpath -m "${1:?new private output directory}")
mkdir -m 700 -- "$out"
work=$(mktemp -d "$out/build-XXXXXXXX")
trap 'rm -rf -- "$work"' EXIT
cd "$work"
env -i HOME="$work" TMPDIR="$work" LANG=C.UTF-8 PATH="$JAVA_HOME/bin:/usr/bin:/bin" \
    JAVA_HOME="$JAVA_HOME" JAVA_TOOL_OPTIONS="-XX:ActiveProcessorCount=2 -Xmx512m" \
    src="$src" out="$out" ANDROID_HOME="$ANDROID_HOME" "$(type -P unshare)" -Urn bash -euo pipefail <<'BUILD'
tools="$ANDROID_HOME/build-tools/35.0.0"
sdk="$ANDROID_HOME/platforms/android-35/android.jar"
javac --release 8 -cp "$sdk" -d . "$src/Consent.java" "$src/TestVpn.java"
"$tools/d8" --min-api 34 --lib "$sdk" --output . org/keystone/testvpn/*.class
"$tools/aapt2" link -I "$sdk" --manifest "$src/AndroidManifest.xml" -o unsigned.apk
zip -q -0 unsigned.apk classes.dex
"$tools/zipalign" 4 unsigned.apk aligned.apk
keytool -genkeypair -keystore test.p12 -storepass android -keypass android \
    -alias fixture -keyalg RSA -keysize 2048 -validity 1 -dname "CN=Disposable VPN fixture" >/dev/null
"$tools/apksigner" sign --ks test.p12 --ks-pass pass:android --out "$out/fixture.apk" aligned.apk
"$tools/apksigner" verify "$out/fixture.apk"
sha256sum "$out/fixture.apk"
BUILD
