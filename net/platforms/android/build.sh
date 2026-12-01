#!/usr/bin/env bash
# Produce a locally signed testing APK. No installation or release signing.
set -euo pipefail
src=$(cd -- "$(dirname -- "$0")" && pwd)
: "${ANDROID_HOME:?SDK root containing platforms/android-35 and build-tools/35.0.0}"
: "${ANDROID_NDK_HOME:?Android NDK r28c directory}"
: "${KOTLIN_LIB:?Gradle 8.13 lib directory containing Kotlin 2.0.21 compiler and stdlib}"
out=${1:?Usage: build.sh path/to/debug.apk}
mkdir -p "$(dirname -- "$out")"
out=$(realpath -m "$out")
work=$(mktemp -d)
trap 'rm -rf -- "$work"' EXIT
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
        cargo build --locked --release --target "$target" --manifest-path "$src/native/Cargo.toml"
    llvm-strip -o "$work/lib/$abi/libkeystone_android.so" "$CARGO_TARGET_DIR/$target/release/libkeystone_android.so"
done
java -cp "$KOTLIN_LIB/*" org.jetbrains.kotlin.cli.jvm.K2JVMCompiler \
    -no-jdk -no-stdlib -no-reflect -jvm-target 1.8 -classpath "$android:$stdlib" \
    -d "$work/classes.jar" "$src"/KeystoneVpnService.kt "$src"/MainActivity.kt
"$tools/d8" --min-api 29 --lib "$android" --output "$work" "$work/classes.jar" "$stdlib"
"$tools/aapt2" link -I "$android" --manifest "$src/AndroidManifest.xml" \
    --version-code 2 --version-name 0.1.1-lab -o "$work/unsigned.apk"
(cd "$work" && zip -q -0 -r unsigned.apk classes.dex lib)
"$tools/zipalign" -P 16 -f 4 "$work/unsigned.apk" "$work/aligned.apk"
keytool -genkeypair -keystore "$work/test-signing.p12" -storepass android -keypass android \
    -alias lab -keyalg RSA -keysize 2048 -validity 30 -dname "CN=Keystone Local Test" >/dev/null
"$tools/apksigner" sign --ks "$work/test-signing.p12" --ks-pass pass:android --out "$work/signed.apk" "$work/aligned.apk"
"$tools/apksigner" verify --verbose "$work/signed.apk"
cp -- "$work/signed.apk" "$out"
sha256sum "$out"
