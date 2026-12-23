#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0 OR MIT
set -euo pipefail
umask 077
ulimit -c 0
src=$(cd -- "$(dirname -- "$0")" && pwd)
: "${JAVA_HOME:?JDK 17}" "${ANDROID_HOME:?Android SDK 35}" "${KOTLIN_LIB:?Gradle 8.13 lib directory}"
out=$(realpath -m "${1:?Pass a new private output directory}")
api=${KNP_TEST_API:-35}
accel=${KNP_TEST_ACCEL:-on}
case "$api" in 29|35|36) ;; *) echo "Expected KNP_TEST_API=29, 35 or 36" >&2; exit 2 ;; esac
case "$accel" in on|off) ;; *) echo "Expected KNP_TEST_ACCEL=on or off" >&2; exit 2 ;; esac
client= preview= previous=
if [[ $# != 1 ]]; then
    if [[ $# != 4 && $# != 7 && $# != 9 ]]; then
        echo "Expected OUTPUT [CLIENT_APK APK_SHA256 CERT_SHA256 [PREVIEW_APK APK_SHA256 CERT_SHA256 [OLD_PREVIEW_APK OLD_SHA256]]]" >&2
        exit 2
    fi
    client=$(realpath -e "$2")
    test -f "$client"
    if [[ $# -ge 7 ]]; then
        preview=$(realpath -e "$5")
        test -f "$preview"
    fi
    if [[ $# == 9 ]]; then
        previous=$(realpath -e "$8")
        test -f "$previous"
    fi
fi
mkdir -m 700 -- "$out"
work=$(mktemp -d "$out/guest-XXXXXXXX")
trap 'rm -rf -- "$work"' EXIT
mkdir -p "$work"/{home,tmp,run}
unshare_bin=$(type -P unshare)

# No host adb socket, signing variables, previous AVD or inherited user profile.
env -i HOME="$work/home" TMPDIR="$work/tmp" XDG_RUNTIME_DIR="$work/run" LANG=C.UTF-8 \
    ANDROID_HOME="$ANDROID_HOME" JAVA_HOME="$JAVA_HOME" KOTLIN_LIB="$KOTLIN_LIB" \
    api="$api" accel="$accel" client="$client" apk_digest="${3:-}" client_cert="${4:-}" \
    preview="$preview" preview_digest="${6:-}" preview_cert="${7:-}" \
    previous="$previous" previous_digest="${9:-}" \
    PATH="$JAVA_HOME/bin:$ANDROID_HOME/platform-tools:$ANDROID_HOME/emulator:/usr/bin:/bin" \
    src="$src" out="$out" work="$work" outer="$(readlink /proc/self/ns/net)" \
    "$unshare_bin" -Urnpf --mount-proc --kill-child -- bash -euo pipefail /dev/fd/3 3<<'LAB' </dev/null
test "$$" = 1
test "$(readlink /proc/self/ns/net)" != "$outer"
ip link set lo up
test "$(awk -F: 'NR > 2 {print $1}' /proc/net/dev | xargs)" = lo
cd "$work"
export ANDROID_USER_HOME="$HOME/.android"
export ANDROID_EMULATOR_HOME="$ANDROID_USER_HOME"
export ANDROID_AVD_HOME="$ANDROID_USER_HOME/avd"
export ANDROID_ADB_SERVER_PORT=5183
export JAVA_TOOL_OPTIONS="-XX:ActiveProcessorCount=2 -Xmx512m"
tools="$ANDROID_HOME/build-tools/35.0.0"
android="$ANDROID_HOME/platforms/android-35/android.jar"
stdlib="$KOTLIN_LIB/kotlin-stdlib-2.0.21.jar"
test -r "$ANDROID_HOME/system-images/android-$api/default/x86_64/system.img"
cp "$src/../DeviceKey.kt" DeviceKey.kt
cp "$src/../DocumentIo.kt" DocumentIo.kt
cp "$src/../VpnProfile.kt" VpnProfile.kt
cp "$src/../UnderlayTracker.kt" UnderlayTracker.kt
cp "$src/../UiProtection.kt" UiProtection.kt
cp "$src/../VpnProtection.kt" VpnProtection.kt
java -cp "$KOTLIN_LIB/*" org.jetbrains.kotlin.cli.jvm.K2JVMCompiler \
    -no-jdk -no-stdlib -no-reflect -jvm-target 1.8 -classpath "$android:$stdlib" \
    -d classes.jar DeviceKey.kt DocumentIo.kt VpnProfile.kt UnderlayTracker.kt UiProtection.kt VpnProtection.kt "$src/UnderlayCheck.kt" "$src/IdentityCheck.kt"
"$tools/d8" --min-api 29 --lib "$android" --output . classes.jar "$stdlib"
"$tools/aapt2" link -I "$android" --manifest "$src/AndroidManifest.xml" -o unsigned.apk
zip -q -0 unsigned.apk classes.dex
"$tools/zipalign" 4 unsigned.apk aligned.apk
keytool -genkeypair -keystore disposable.p12 -storepass android -keypass android \
    -alias test -keyalg RSA -keysize 2048 -validity 1 -dname "CN=Disposable identity test" >/dev/null
"$tools/apksigner" sign --ks disposable.p12 --ks-pass pass:android --out identity-test.apk aligned.apk
"$tools/apksigner" verify identity-test.apk
"$tools/aapt2" dump permissions identity-test.apk >permissions
grep -q '^package: org.keystone.identitytest$' permissions
if grep -q '^uses-permission' permissions; then exit 1; fi

avd="$ANDROID_AVD_HOME/KnpIdentityTest.avd"
mkdir -p "$avd"
printf 'avd.ini.encoding=UTF-8\npath=%s\ntarget=android-%s\n' "$avd" "$api" >"$ANDROID_AVD_HOME/KnpIdentityTest.ini"
gpu=off memory=1536 density=320 height=1280 width=720
boot_limit=140 command_limit=45 property_limit=5
if [[ "$accel" == off ]]; then
    export ANDROID_I_WANT_MY_TCG=yes
    gpu=swiftshader memory=3072 density=213 height=854 width=480
    boot_limit=1800 command_limit=300 property_limit=25
elif [[ "$api" == 36 ]]; then
    memory=2560
fi
cat >"$avd/config.ini" <<AVD
AvdId = KnpIdentityTest
PlayStore.enabled = false
abi.type = x86_64
disk.dataPartition.size = 2048M
hw.cpu.arch = x86_64
hw.camera.front = none
hw.camera.back = none
hw.audioInput = no
hw.lcd.density = $density
hw.lcd.height = $height
hw.lcd.width = $width
hw.sdCard = no
image.sysdir.1 = system-images/android-$api/default/x86_64/
tag.id = default
AVD
test "$(emulator -list-avds)" = KnpIdentityTest
adb -P 5183 start-server
guest=(adb -P 5183 -s emulator-5580)
nice -n 10 emulator -avd KnpIdentityTest -port 5580 -no-window -no-audio -no-snapshot \
    -no-boot-anim -no-metrics -gpu "$gpu" -feature -Vulkan -no-skin -cores 2 -memory "$memory" \
    -accel "$accel" >boot.log 2>&1 &
emu=$!
phase=boot
cleanup() {
    if (( $? != 0 )); then
        printf 'Android identity check failed during %s\n' "$phase" >&2
    fi
    timeout 12 "${guest[@]}" shell svc power shutdown >/dev/null 2>&1 || true
    for i in {1..60}; do kill -0 "$emu" 2>/dev/null || break; sleep .4; done
    kill -TERM "$emu" 2>/dev/null || true
    wait "$emu" || true
    timeout 4 adb -P 5183 kill-server || true
}
trap cleanup EXIT
prop() { timeout "$property_limit" "${guest[@]}" shell getprop "$1" 2>/dev/null | tr -d '\r'; }
until_boot=$((SECONDS + boot_limit))
package_ready=0
previous_server=
server_pid() { timeout "$property_limit" "${guest[@]}" shell pidof system_server 2>/dev/null | tr -d '\r'; }
while (( SECONDS < until_boot )); do
    if ! kill -0 "$emu" 2>/dev/null; then
        if grep -q 'Not enough space to create userdata partition' boot.log; then
            echo "Insufficient disk space for the Android userdata partition" >&2
        else
            echo "Android emulator quit before PackageManager was ready" >&2
        fi
        exit 1
    fi
    # Android 16 can restart system_server after sys.boot_completed is set.
    # PackageManager may already resolve packages while its storage service
    # is still missing. Only retry reads, never a possibly successful install.
    server=$(server_pid || true)
    if [[ $server =~ ^[1-9][0-9]*$ && $(prop sys.boot_completed) == 1 ]] &&
            timeout "$property_limit" "${guest[@]}" shell pm path android 2>/dev/null | grep -q '^package:/' &&
            timeout "$property_limit" "${guest[@]}" shell sm list-volumes private 2>/dev/null | grep -q '^private mounted ' &&
            timeout "$property_limit" "${guest[@]}" shell wm size 2>/dev/null | grep -q '^Physical size:' &&
            [[ $(server_pid) == "$server" ]]; then
        if [[ $server != "$previous_server" ]]; then package_ready=0; fi
        previous_server=$server
        package_ready=$((package_ready + 1))
        if [[ "$package_ready" == 2 ]]; then break; fi
    else
        package_ready=0
    fi
    sleep 1
done
test "$package_ready" == 2
test "$(prop sys.boot_completed)" = 1
test "$(prop ro.kernel.qemu)" = 1
test "$(prop ro.build.version.sdk)" = "$api"
test "$(prop ro.product.cpu.abi)" = x86_64
test "$(server_pid)" = "$previous_server"
printf 'Android API %s x86_64 emulator %s acceleration %s\n' "$api" "$(prop ro.build.id)" "$accel"
phase=instrumentation
timeout "$command_limit" "${guest[@]}" install --no-incremental -t identity-test.apk
timeout "$command_limit" "${guest[@]}" shell am instrument -w -r org.keystone.identitytest/.IdentityCheck \
    | tr -d '\r' >result
grep -E '^INSTRUMENTATION_RESULT: (identity|failed)=|^INSTRUMENTATION_CODE: ' result
grep -qx 'INSTRUMENTATION_RESULT: identity=passed' result
grep -qx 'INSTRUMENTATION_CODE: -1' result
cmp DeviceKey.kt "$src/../DeviceKey.kt"
cmp DocumentIo.kt "$src/../DocumentIo.kt"
cmp VpnProfile.kt "$src/../VpnProfile.kt"
cmp UnderlayTracker.kt "$src/../UnderlayTracker.kt"
cmp UiProtection.kt "$src/../UiProtection.kt"
cmp VpnProtection.kt "$src/../VpnProtection.kt"
cp identity-test.apk "$out/"
sha256sum DeviceKey.kt DocumentIo.kt VpnProfile.kt UnderlayTracker.kt UiProtection.kt VpnProtection.kt identity-test.apk
if [[ -n "$client" ]]; then
    # The passing instrumentation is separate from the client. This AVD is
    # still fresh for org.keystone.net and has no network outside loopback.
    install_client() {
        /usr/bin/python3 -IB "$src/../install.py" "$1" --sha256 "$2" --signer-sha256 "$3" \
            --install emulator-5580 --adb-port 5183
    }
    phase=main-install
    install_client "$client" "$apk_digest" "$client_cert" | grep -Fx 'Installation verified.'
    phase=signer-refusal
    "$tools/apksigner" sign --ks disposable.p12 --ks-pass pass:android --out different.apk "$client"
    other_cert=$("$tools/apksigner" verify --print-certs different.apk |
        awk '/^Signer #1 certificate SHA-256 digest:/ {print $NF}')
    test "$other_cert" != "$client_cert"
    if install_client different.apk "$(sha256sum different.apk | cut -d ' ' -f 1)" "$other_cert" 2>refusal; then
        echo "Installer accepted a foreign signer" >&2
        exit 1
    fi
    grep -Fx 'Unexpected signing certificate. Keep the installed app and its data.' refusal
    phase=main-readback
    install_client "$client" "$apk_digest" "$client_cert" | grep -Fx 'Already installed. APK bytes match.'
    if [[ -n "$preview" ]]; then
        phase=preview
        /usr/bin/python3 -IB "$src/preview_check.py"
        phase=main-after-preview
        install_client "$client" "$apk_digest" "$client_cert" | grep -Fx 'Already installed. APK bytes match.'
    fi
fi
phase=isolation
test -z "$(ip route show default)"
test -z "$(ip -6 route show default)"
LAB
test -s "$out/identity-test.apk"
