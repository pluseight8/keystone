#!/usr/bin/env bash
# The fixture trusts only the dedicated local CA for the two test DNS names.
set -euo pipefail
src=$(cd -- "$(dirname -- "$0")" && pwd)
: "${ANDROID_HOME:?Android API 35 SDK root}"
ca=$(realpath "${1:?fixture CA PEM}")
out=$(realpath -m "${2:?output path}")
work=$(mktemp -d)
trap 'rm -rf -- "$work"' EXIT
tools="$ANDROID_HOME/build-tools/35.0.0"
sdk="$ANDROID_HOME/platforms/android-35/android.jar"
mkdir -p "$work/res/raw" "$work/res/xml"
cp "$ca" "$work/res/raw/lab_ca.pem"
cat > "$work/res/xml/network.xml" <<'XML'
<network-security-config>
    <domain-config>
        <domain>v4.knp.test</domain>
        <domain>v6.knp.test</domain>
        <trust-anchors><certificates src="@raw/lab_ca"/></trust-anchors>
    </domain-config>
</network-security-config>
XML
cat > "$work/AndroidManifest.xml" <<'XML'
<manifest xmlns:android="http://schemas.android.com/apk/res/android" package="org.keystone.net.probe">
    <uses-sdk android:minSdkVersion="29" android:targetSdkVersion="35"/>
    <uses-permission android:name="android.permission.INTERNET"/>
    <uses-permission android:name="android.permission.ACCESS_NETWORK_STATE"/>
    <uses-permission android:name="android.permission.FOREGROUND_SERVICE"/>
    <uses-permission android:name="android.permission.FOREGROUND_SERVICE_DATA_SYNC"/>
    <application android:label="Keystone lab probe" android:networkSecurityConfig="@xml/network">
        <activity android:name=".VpnProbe" android:exported="true"/>
        <service android:name=".VpnProbe$ActiveTransfer" android:exported="false"
            android:foregroundServiceType="dataSync"/>
    </application>
</manifest>
XML
javac --release 8 -cp "$sdk" -d "$work" "$src/DnsProbe.java" "$src/DnsPath.java" "$src/LoadProbe.java" \
    "$src/RangeProbe.java" "$src/VpnProbe.java"
"$tools/d8" --min-api 29 --lib "$sdk" --output "$work" "$work/org/keystone/net/probe/"*.class
"$tools/aapt2" compile --dir "$work/res" -o "$work/res.zip"
"$tools/aapt2" link -I "$sdk" --manifest "$work/AndroidManifest.xml" "$work/res.zip" -o "$work/probe.apk"
(cd "$work"; zip -q -0 probe.apk classes.dex)
"$tools/zipalign" -f 4 "$work/probe.apk" "$work/aligned.apk"
keytool -genkeypair -keystore "$work/test-signing.p12" -storepass android -keypass android \
    -alias lab -keyalg RSA -keysize 2048 -validity 30 -dname "CN=Keystone Local Probe" >/dev/null
"$tools/apksigner" sign --ks "$work/test-signing.p12" --ks-pass pass:android --out "$out" "$work/aligned.apk"
