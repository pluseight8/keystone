# Android identity recovery check

The [runner](run.sh) compiles [DeviceKey.kt](../DeviceKey.kt), [VpnProfile.kt](../VpnProfile.kt), [UnderlayTracker.kt](../UnderlayTracker.kt) and [self-instrumentation checks](IdentityCheck.kt) into a separate test-only APK, `org.keystone.identitytest`. It requests no permissions. The package has its own Android Keystore namespace and private files. It contains no VPN, JNI library or launcher activity. A fresh test certificate signs each build.

Before installation, `--check-device` must leave Preview absent. In an upgrade trial, the same check with a newer APK must identify the previous version and leave the old APK and UID intact. The runner uses `--check-installed` to verify the old bytes and reject a comparison with the newer file. The subsequent explicit update must install the newer version in place. The final comparison must match.

The input checks apply [the connection field limit](../UiProtection.kt) to a real Android editable buffer. They replace the entire selection, including a cut through a UTF-16 surrogate pair. A clipped paste consisting of a valid code, padding and a second record must fail even if trimming would leave the first code. The test also checks recovery on a fresh edit, the order of the six profile fields and changes to the relay or resolver. These checks run without a keyboard or a clipboard.

The instrumentation distinguishes bracketed IPv6 contacts from unbracketed DNS addresses. It checks personal peers, internet profiles, duplicate IPv6 spellings, empty DNS entries, address collisions and the order of two resolvers. It opens a legacy draft and restores a previously approved profile, then changes the DNS list and contact separately. Both changes must prevent a restart until approved. Invalid backup contacts must remain in storage for explicit review.

The same test APK compiles [DocumentIo.kt](../DocumentIo.kt). It checks nonzero file offsets, a short declared output slice, and premature end of input. It cancels a read from an empty pipe and a write to a full pipe while keeping the opposite end open, then reads from a fresh reliable pipe. The separate VPN guest uses Android's document picker for setup.

The test also compiles [VpnProtection.kt](../VpnProtection.kt). It checks all four pairs of Android Always-on and lockdown flags, failures of each platform query, the five-second freshness boundary and a clock reversal. Observing the real Android setting requires the separate internet VPN guest.

The exit retry checks require a matching saved internet profile and either a resume request or Android Always-on. They reject peer-only routes, withdrawn consent and changes to the exit, address, DNS, contacts or saved mode. The separate VPN guest exercises Android permission, the restart dialog and real traffic.

The same checks compare both assigned VPN addresses and the default routes independently. A missing, ambiguous, rejected or tentative entry cannot confirm the corresponding family. DNS ordering can vary. A missing, extra or substituted resolver fails the comparison. The Private DNS indicator is independent of the configured list.

## Run on Linux

The full [Android CI job](../../../../.github/workflows/network-protocol.yml) runs the identity and installation checks twice with the same signed main and Preview packages. It uses a clean API 35 guest, then a clean Android 16 guest after the API 35 network checks. Each has its own private ADB server and data directory. Failure on either API fails the job. A pass here covers identity, consent and installation only. The [separate network checks](../emulator_regression.py) use the main package on API 35 and the same signed Preview in a fresh API 36 guest.

Use an ordinary user with KVM and unprivileged user and network namespaces. Provide JDK 17 (`JAVA_HOME`), the Gradle 8.13 library directory (`KOTLIN_LIB`, Kotlin 2.0.21), and the Android SDK (`ANDROID_HOME`) with platform 35, build-tools 35.0.0, platform-tools, the emulator and the AOSP `system-images;android-35;default;x86_64` image. Install dependencies before starting. The host also needs Bash, `unshare`, `ip` and `zip`.

From the repository root, pass an unused output directory.

```sh
out=$(mktemp -d)
net/platforms/android/identity-test/run.sh "$out/result"
```

The default guest uses API 35 with KVM. Set `KNP_TEST_API=29` or `KNP_TEST_API=36` to exercise another installed AOSP x86_64 image. The compiler still uses platform 35. For functional checks on a Linux host without KVM, set `KNP_TEST_ACCEL=off`. This selects software CPU emulation and SwiftShader at 480 × 854, permits a 30-minute cold boot and waits for two package manager reads before installation. These guests cannot establish performance or battery use. The same network isolation and instrumentation assertions apply.

The runner starts with an empty environment apart from the supplied tool paths and private scratch locations. It creates a new network namespace with only loopback, a new emulator home, a blank AVD and a private adb server. It checks the emulator build properties before installing the APK. A successful check prints `INSTRUMENTATION_RESULT: identity=passed`, `INSTRUMENTATION_CODE: -1` and the SHA-256 digests of the production source and test APK. The output directory retains only `identity-test.apk`. The test directory containing the AVD and temporary signing key is removed on exit.

## Checks

The shutdown check hands a real Android pipe descriptor to the VPN shutdown queue. While the worker is busy, the descriptor must remain valid and the status must say **Disconnecting** even when the native slot reports **Stopped**. The test requires a closed descriptor and end of file at the reader before accepting completion. Separate checks cover two queued stops, a peer session with no extra descriptor, and cleanup after a failed stop. The pipe check runs without VPN permission. The internet fixture separately checks the actual service, tunnel routes and connection button.

The private draft test checks the 512-character boundary and copies plain text from a mutable field. Later edits must leave the snapshot unchanged. Oversized or incomplete drafts are discarded as a unit. The launcher check below requires Settings to stay open through both display changes in the same Android process.

The test package also builds [UiProtection.kt](../UiProtection.kt). It checks that fully or partially obscured touches cannot activate a confirmation. A gesture covered after it starts must send one cancellation, remain blocked after the overlay disappears and leave the next clean gesture available. These sequence checks exercise the filter. Overlay detection depends on the device. The separate API 35 setup regression declines the optional Android notification permission, checks that it remains denied and then exercises VPN consent and the full application route.

An optional second stage exercises [the installer](../install.py) against the same fresh AVD. Pass the path to a clean client APK, its expected SHA-256 and its expected certificate SHA-256 after the output directory. This stage requires Python 3.11+. It verifies a fresh install, refuses a copy signed with the unrelated disposable key and confirms that repeating the original install leaves the exact bytes in place. It does not open the client or grant VPN access.

For a third stage append a Preview APK and its two expected digests. Use a fresh English image. The [side-by-side check](preview_check.py) opens the main app before installing Preview. It checks the package UIDs, reads one public NodeId per settings screen, requires distinct values and compares them across app restarts. Finally it verifies the installed bytes of both packages. The script never prints the IDs or grants VPN permission. CI builds the two packages with separate disposable signers and compares DEX and native code byte for byte.

```sh
net/platforms/android/identity-test/run.sh "$out/parallel" \
  "$APK" "$APK_SHA256" "$CERT_SHA256" \
  "$PREVIEW_APK" "$PREVIEW_SHA256" "$PREVIEW_CERT_SHA256"
```

For a real in-place upgrade, append `"$OLD_PREVIEW_APK" "$OLD_PREVIEW_SHA256"` to that command. Both Preview APKs must have the same trusted signer. The test installs the older one first, records its identity, updates it through the installer and checks the UID and identity. It then requires a specific downgrade refusal and verifies both apps again. It runs entirely in the disposable guest.

After the first identity read, the side-by-side test changes the disposable display density and restores it. The event log must confirm two new Activity creations in the original process. Each time, Settings must already be open with the same public ID. The test refuses a pre-existing density override and never taps Settings to repair lost state. A launch timeout fails the trial.

The instrumentation stage runs the following checks.

* Code 31 tests the digest for a single manual start. A missing, truncated or altered digest fails. Changes to destination, first hop, internet scope, endpoint, assignments, DNS, resource mode or backup contacts must invalidate the pending request. This check is independent of the persisted approval record.

* Before enrollment, read-only loading fails and leaves the no-backup directory and the app's Keystore empty.
* Each of five independent remnants prevents enrollment even when no key exists. The test checks an unfinished `identity.gcm.new`, a `bytes.json` ledger marker and entries in the `peer`, `named-profiles` and `vpn-peer` preferences. The last case covers a remembered contact on an existing VPN with no other saved profile.
* The production profile reader checks Android SharedPreferences before any enrollment. A missing or revoked approval, changed exit, first hop, endpoint, either assigned address, DNS or an unknown mode must prevent an internet start. The test also covers the prior approval format, three resource modes, a separately saved backup and the peer-only path.
* For code 25 the test checks IPv4 and IPv6 address conflicts, including an expanded IPv6 literal and saved backup contacts. It rejects limited broadcast addresses and a local NodeId in the UI's remote contact check. A peer on an existing VPN can still use addresses reserved only when Keystone establishes its own TUN.
* Code 27 checks the same address restrictions on manual and packaged contacts. A saved list with a legacy loopback address must block connection and stay unchanged on review. Saving only the usable entries must retain the valid backup and previous exit consent.
* [UnderlayCheck.kt](UnderlayCheck.kt) supplies controlled registration errors and network changes to the production selection logic. It checks rejection, retry timing, retirement of a stale path and cleanup after a lost callback. Android network and TUN behavior are tested separately.
* With no remnants, enrollment creates one identity. Both entry points reopen it. The test compares all 32 bytes in memory and clears the arrays after comparison.
* The test moves its encrypted file aside within the same private directory. Both entry points refuse the missing file, a truncated copy and a copy with a changed authentication tag. Each refusal must preserve the fixture and the original encrypted file. After each restoration, both entry points must read the same identity and leave the encrypted file unchanged.

The test emits only a pass marker or the name of the failed stage. It never outputs a seed, derived ID or encrypted file. These checks cover Android Keystore and AtomicFile in an emulator. They do not measure hardware-backed storage, phone upgrades, uninstall recovery or VPN behavior.

## Local result

On 2026-12-15, a fresh Android 10 guest (QSR1.210820.001, x86_64, software emulation) installed both code 26 APKs. The permission-free instrumentation APK `ed0c175f582a496056b59b9ed13bb7e138ab8fc689137321468b673819bdae5f` passed. The main APK kept its UID and original identity after Preview installation. Preview had a different UID and public ID. Both IDs survived force-stop and relaunch. Both installed APK digests matched on the final readback. The [log](../../../../docs/network-protocol/daily-readiness.md#15-december-2026--separate-android-preview-installation) lists the hashes and limitations. The local run used one test certificate for both packages. Separate certificates are exercised in the hosted workflow.

The initial Android 10 UI read timed out. On the repeated run the Android event log identified an unresponsive `com.android.systemui` over the launcher. The local diagnostic harness selected **Wait** before reading either ID. The checked-in runner allows one such action per launch only on software emulation and only for the named System UI dialog. A client timeout remains a failure. The emulator received SIGUSR1 during shutdown after the successful assertions.

On 2026-12-15, a fresh Android 10 API 29 x86_64 guest (QSR1.210820.001, emulator 37.3.10 with software emulation) ran the code 24 sources. It returned `identity=passed` and `-1`. The permission-free test APK had SHA-256 `eb7ab950f343a5646fcee369f93a6678fbb4f329565831b71d1c4ed56bc7f61f`. The optional installer step verified a fresh code 24 APK by readback, rejected a different signer and skipped a repeated install. The host emulator process received SIGUSR1 during cleanup after these assertions. This trial does not establish a working network tunnel on API 29.

On 2026-12-12, two clean AOSP API 35 x86_64 guests (AE3A.240806.019, emulator 37.3.10, KVM) returned `identity=passed` and code `-1`. Both ran `DeviceKey.kt` with SHA-256 `19028966cbd87cc34b435d9ae9ad7dd71dec34f8469fb76d461e2f1947af026a`. The two APKs had different verified test certificates and no requested permissions. An earlier runner attempt ended without an instrumentation result and was excluded. The runner now uses separate input for its script and requires both pass markers and an output APK.

On 2026-12-15, a fresh API 35 x86_64 guest (AE3A.240806.019, emulator 37.3.10) passed the five-remnant and exit approval checks. It used software CPU emulation, SwiftShader and longer timeouts. The production sources matched the copies compiled into the isolated APK both before and after the run. The runner returned `identity=passed` and code `-1`.

| Input or output | SHA-256 |
|---|---|
| DeviceKey.kt | `10e42bb1770732f8ec0735c0da5cca8e79fb049e5e6d4fcac607d0c0799c8001` |
| VpnProfile.kt | `4f61d0ba20b293d8bb765adf873310e5eda48ca98d9940fadeee879eec6515e7` |
| IdentityCheck.kt | `9d8fd35696c71bd1dc16b9331712da1c936bd73f6baa134978d024f520e89acf` |
| Test APK without permissions | `57413dade124125cbb4b6d3f86f840d26f94ef492d50c1f5d9f0822de1b4e663` |
