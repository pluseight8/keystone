#!/usr/bin/env bash
# Produce a locally signed testing APK. No installation or release signing.
set -euo pipefail
umask 077
src=$(cd -- "$(dirname -- "$0")" && pwd)
: "${ANDROID_HOME:?SDK root containing platforms/android-35 and build-tools/35.0.0}"
: "${ANDROID_NDK_HOME:?Android NDK r28c directory}"
: "${KOTLIN_LIB:?Gradle 8.13 lib directory containing Kotlin 2.0.21 compiler and stdlib}"
preview=false
if [[ ${1:-} == --preview ]]; then
    preview=true
    shift
fi
personal=
if [[ ${1:-} == --personal-key ]]; then
    if [[ $preview != true || $# != 4 || -z $2 || ! $3 =~ ^[[:xdigit:]]{64}$ ]]; then
        echo "Usage: build.sh --preview --personal-key key.p12 SIGNER_SHA256 new.apk" >&2
        exit 2
    fi
    if [[ -v KEYSTONE_ANDROID_KEYSTORE || -v KEYSTONE_ANDROID_KEY_ALIAS ||
          -v KEYSTONE_ANDROID_STORE_PASS_FILE || -v KEYSTONE_ANDROID_EXPECTED_SIGNER_SHA256 ]]; then
        echo "Do not combine --personal-key with another signer configuration." >&2
        exit 2
    fi
    personal=$2
    KEYSTONE_ANDROID_EXPECTED_SIGNER_SHA256=$3
    shift 3
fi
if [[ $# != 1 || -z $1 || $1 == -* ]]; then
    echo "Usage: build.sh [--preview [--personal-key key.p12 SIGNER_SHA256]] path/to/test.apk" >&2
    exit 2
fi
out=$1
if [[ -z $personal && -v KEYSTONE_ANDROID_EXPECTED_SIGNER_SHA256 ]]; then
    : "${KEYSTONE_ANDROID_KEYSTORE:?Expected a persistent test signer for the pinned certificate}"
    if [[ ! $KEYSTONE_ANDROID_EXPECTED_SIGNER_SHA256 =~ ^[[:xdigit:]]{64}$ ]]; then
        echo "Expected a SHA-256 certificate fingerprint (64 hex digits)" >&2
        exit 1
    fi
fi
if [[ -z ${KEYSTONE_ANDROID_KEYSTORE:-} &&
      ( -v KEYSTONE_ANDROID_KEYSTORE || -v KEYSTONE_ANDROID_KEY_ALIAS || -v KEYSTONE_ANDROID_STORE_PASS_FILE ) ]]; then
    echo "Incomplete Android signing configuration. No temporary key was generated." >&2
    exit 2
fi
mkdir -p "$(dirname -- "$out")"
parent=$(realpath -- "$(dirname -- "$out")")
out="$parent/$(basename -- "$out")"
if [[ -L $out || ( -e $out && ( ! -f $out || -n $personal ) ) ||
      $out -ef ${KEYSTONE_ANDROID_KEYSTORE:-} || $out -ef ${KEYSTONE_ANDROID_STORE_PASS_FILE:-} ]]; then
    echo "Choose a separate APK output file. Existing signing material must stay unchanged." >&2
    exit 2
fi
work=$(mktemp -d)
pending=
trap 'rm -rf -- "$work"; if [[ -n $pending ]]; then rm -f -- "$pending"; fi' EXIT
if [[ -v KEYSTONE_ANDROID_BOOTSTRAP_FILE ]]; then
    mkdir "$work/assets"
    python3 - "$KEYSTONE_ANDROID_BOOTSTRAP_FILE" "$work/assets/keystone-peer.txt" <<'PY'
import ipaddress
from pathlib import Path
import re
import sys

with Path(sys.argv[1]).open("rb") as src:
    data = src.read(321)
entry = re.fullmatch(rb"KNPPEER1\|[0-9a-f]{64}\|([0-9A-Fa-f:.]+)\|([1-9][0-9]{0,4})\n?", data)
if not entry or len(data) > 320 or int(entry[2]) > 65535:
    sys.exit("Invalid KNPPEER1 file")
try:
    addr = ipaddress.ip_address(entry[1].decode("ascii"))
except ValueError:
    sys.exit("Expected a numeric KNPPEER1 address")
if (addr.is_loopback or addr.is_unspecified or addr.is_multicast or addr.is_link_local
        or str(addr) == "255.255.255.255"
        or getattr(addr, "ipv4_mapped", None)):
    sys.exit("Expected a usable KNPPEER1 address")
Path(sys.argv[2]).write_bytes(data)
PY
fi
tools="$ANDROID_HOME/build-tools/35.0.0"
android="$ANDROID_HOME/platforms/android-35/android.jar"
stdlib="$KOTLIN_LIB/kotlin-stdlib-2.0.21.jar"
export PATH="$ANDROID_NDK_HOME/toolchains/llvm/prebuilt/linux-x86_64/bin:$PATH"
export CARGO_TARGET_DIR="${CARGO_TARGET_DIR:-$work/rust}"
for abi in arm64-v8a x86_64; do
    if [[ $abi == arm64-v8a ]]; then target=aarch64-linux-android; else target=x86_64-linux-android; fi
    triple_var=${target//-/_}
    mkdir -p "$work/lib/$abi"
    env "CC_$triple_var=${target}29-clang" "AR_$triple_var=llvm-ar" \
        "CARGO_TARGET_${triple_var^^}_LINKER=${target}29-clang" \
        python3 -IB "$src/native_build.py" "$target" build
    llvm-strip -o "$work/lib/$abi/libkeystone_android.so" "$CARGO_TARGET_DIR/$target/release/libkeystone_android.so"
done
java -cp "$KOTLIN_LIB/*" org.jetbrains.kotlin.cli.jvm.K2JVMCompiler \
    -no-jdk -no-stdlib -no-reflect -jvm-target 1.8 -classpath "$android:$stdlib" \
    -d "$work/classes.jar" "$src"/DeviceKey.kt "$src"/DocumentIo.kt "$src"/VpnProfile.kt "$src"/KeystoneVpnService.kt \
    "$src"/UnderlayTracker.kt "$src"/LocalParticipant.kt "$src"/UiProtection.kt "$src"/VpnProtection.kt \
    "$src"/ModeTileService.kt "$src"/MainActivity.kt
"$tools/d8" --min-api 29 --lib "$android" --output "$work" "$work/classes.jar" "$stdlib"
manifest="$src/AndroidManifest.xml"
variant=()
if [[ "$preview" == true ]]; then
    # Keep the Java and JNI class names. AAPT2 expands relative component
    # names before assigning a different package and therefore a separate UID.
    sed -e 's/android:label="Keystone"/android:label="Keystone Preview"/' \
        -e 's|android:icon="@mipmap/keystone"|android:icon="@mipmap/keystone_preview"|' \
        -e 's|android:icon="@drawable/keystone_mark"|android:icon="@drawable/keystone_preview_mark"|' \
        "$manifest" >"$work/AndroidManifest.xml"
    manifest="$work/AndroidManifest.xml"
    variant=(--rename-manifest-package org.keystone.net.preview)
fi
"$tools/aapt2" compile --dir "$src/res" -o "$work/resources.zip"
"$tools/aapt2" link -I "$android" --manifest "$manifest" "${variant[@]}" "$work/resources.zip" -o "$work/unsigned.apk"
if [[ "$preview" == true ]]; then
    "$tools/aapt2" dump xmltree "$work/unsigned.apk" --file AndroidManifest.xml >"$work/manifest.txt"
    for value in org.keystone.net.preview "Keystone Preview" org.keystone.net.MainActivity \
                 org.keystone.net.ModeTileService android.permission.BIND_QUICK_SETTINGS_TILE \
                 org.keystone.net.KeystoneVpnService android.permission.BIND_VPN_SERVICE; do
        grep -Fq "\"$value\"" "$work/manifest.txt"
    done
fi
# Use a fixed order and the earliest DOS timestamp accepted by ZIP. Exclude
# host UID, GID and extended timestamps from entries added after aapt2.
(
    cd "$work"
    unset ZIPOPT
    export TZ=UTC
    entries=(classes.dex lib/arm64-v8a/libkeystone_android.so lib/x86_64/libkeystone_android.so)
    if [[ -d assets ]]; then entries+=(assets/keystone-peer.txt); fi
    touch -t 198001010000.00 -- "${entries[@]}"
    zip -q -0 -X unsigned.apk "${entries[@]}"
)
"$tools/zipalign" -P 16 -f 4 "$work/unsigned.apk" "$work/aligned.apk"
if [[ -n $personal ]]; then
    python3 -IB "$src/preview_key.py" sign "$personal" "$KEYSTONE_ANDROID_EXPECTED_SIGNER_SHA256" \
        "$tools" "$work/aligned.apk" "$work/signed.apk"
elif [[ -n ${KEYSTONE_ANDROID_KEYSTORE:-} ]]; then
    : "${KEYSTONE_ANDROID_KEY_ALIAS:?Choose the owner-controlled signing alias}"
    : "${KEYSTONE_ANDROID_STORE_PASS_FILE:?Private file containing the keystore password}"
    "$tools/apksigner" sign --ks "$KEYSTONE_ANDROID_KEYSTORE" --ks-key-alias "$KEYSTONE_ANDROID_KEY_ALIAS" \
        --ks-pass "file:$KEYSTONE_ANDROID_STORE_PASS_FILE" --out "$work/signed.apk" "$work/aligned.apk"
else
    keytool -genkeypair -keystore "$work/test-signing.p12" -storepass android -keypass android \
        -alias lab -keyalg RSA -keysize 2048 -validity 30 -dname "CN=Keystone Local Test" >/dev/null
    "$tools/apksigner" sign --ks "$work/test-signing.p12" --ks-pass pass:android --out "$work/signed.apk" "$work/aligned.apk"
fi
"$tools/zipalign" -c -P 16 4 "$work/signed.apk"
python3 -IB "$src/native_build.py" --check-apk "$work/signed.apk"
report=$("$tools/apksigner" verify --verbose --print-certs "$work/signed.apk")
signer=$(awk '/^Signer #[0-9]+ certificate SHA-256 digest:/ {print $NF}' <<< "$report")
if [[ ! $signer =~ ^[[:xdigit:]]{64}$ ]]; then
    echo "Expected one verified APK certificate" >&2
    exit 1
fi
if [[ -v KEYSTONE_ANDROID_EXPECTED_SIGNER_SHA256 && ${signer,,} != "${KEYSTONE_ANDROID_EXPECTED_SIGNER_SHA256,,}" ]]; then
    echo "APK signer differs from the trusted fingerprint. Existing output left unchanged." >&2
    exit 1
fi
printf 'Verified APK signer SHA-256 %s\n' "$signer"
pending=$(mktemp "$parent/.keystone-apk-XXXXXXXX")
cp -- "$work/signed.apk" "$pending"
if [[ -n $personal ]]; then
    ln -T -- "$pending" "$out"
else
    mv -fT -- "$pending" "$out"
    pending=
fi
sha256sum "$out"
