# Keystone for Android

## One-button connection · 0.1.62-alpha-test (63)

Connect on an existing VPN now remembers the VPN requirement before discovery, even when multicast is unavailable. Reconnect your VPN and tap Connect. To permit LAN discovery again, confirm **Settings → Allow local discovery**. This stores only a flag in the private VPN preference file. Existing pinned peers retain their separate workflow. Code 62 treats the flag as an unavailable selection after rollback. Restore code 63 to manage it.

Code 60 checks the VPN interface on specific routes as well as both default routes. On Android 13 and later the routes must also be unicast. If recovery cannot confirm a matching profile, check VPN routes before resuming transfers. This display does not protect DNS after a forced stop.

In code 59, pause sensitive transfers before disconnecting an internet exit. **Disconnect** opens a protected warning because ordinary apps and DNS queries may immediately return to the underlying network. **Cancel** leaves the session running. **Disconnect VPN** asks the current service to close that particular session. Switching away dismisses the warning. If Android has taken over the VPN, or its policy cannot be read, check Android VPN settings. A new connection needs a new decision. Personal peer sessions keep their single-tap disconnect.

The `languages` check requires cancellation on the original VPN interface and process, then a second protected confirmation and removal of both VPN routes. Updating an older Preview still follows that installed version's disconnect flow. Closing a running session is separate from revoking its saved exit approval.

In code 58 the lock icon and **internet via exit** in the VPN notification require an authenticated exit and a matching Android VPN configuration. When the route report is missing or inconsistent, or Android reports Private DNS, open **Settings → VPN session profile**. Pause sensitive transfers until you understand the discrepancy. A matching configuration cannot prove how every application resolves names. The forced-stop limitation below still applies.

In code 57 **Settings → Export diagnostics** shows the effective mode under `profile`, including **Low Latency**. Earlier reports used the underlying resource budget, which could show **Normal** during Low Latency. Under a power or cost restriction, expect **Economy** when that is the active mode. A file contains the sample you reviewed, even if the mode changes while the document picker is open.

The exporter copies only the documented fields and the five public RTT measurements. A missing or malformed required value prevents export. An unknown field is omitted. Review the byte counts and timing before sharing. The Android load comparison now checks the secure preview for each mode outside the traffic measurement and cancels it without creating files.

**DNS after a forced stop.** On [Android 10](../../../docs/network-protocol/evidence/android-v46-api29-lockdown-failure.json) and [Android 15](../../../docs/network-protocol/evidence/android-v51-job-153562907511.json), a separate app received direct A and AAAA answers from the private test network with Android blocking enabled. On Android 15 the app reported no active default network. The controller rechecked blocking, the absent VPN process and both missing tunnel routes. These tests used Android's DnsResolver. Do not rely on system blocking for DNS confidentiality after process loss. Test your own OS and device separately. In [isolated Android 16 (API 36) tests](../../../docs/network-protocol/evidence/android-v54-job-153780510449.json), a separate app also received direct A and AAAA responses. [Android 17](../../../docs/network-protocol/evidence/android-60-api37-setup.json) also returned direct answers. These results do not establish protection on physical phones.

[A second Android 10 run with Preview 54](../../../docs/network-protocol/evidence/android-v54-api29-lockdown-failure.json) used fresh names for both APIs in the same independent app. After force-stop, `InetAddress.getAllByName` returned no address and the direct listener saw no query for that name. The typed `DnsResolver` calls still sent both queries outside the VPN and received direct answers. The app reported no active network. An unresolved name or a failed TCP connection cannot establish DNS privacy.

Starting with code 49, all supported Android versions show this risk before exit approval, in **Block without VPN** help, during the internet session and before reconnecting to a saved exit. Code 48 used the explicit warning only on Android 10. The indicator reports Android's policy. A stopped app cannot control the system resolver.

Use a matching client for the current regression suite. The hosted setup, document and Preview scenarios require the disclosure before cancellation and approval. Setup also opens the English help dialog. The language scenario opens the Russian one. The `dns_disclosure` field records these UI checks separately from the DNS path tests.

From code 55, the main screen shows Android's VPN configuration alongside the exit's authentication state. **IPv4, IPv6 and DNS match the profile** requires both assigned addresses and forwarding default routes, the configured DNS server list, and no Private DNS override. If Android reports Private DNS, check which resolver is being used and leave the system protection in place. If a route is missing or unconfirmed, pause sensitive activity and check **Settings → VPN session profile**. A configuration match alone cannot prove where an application sent a packet or which server answered its DNS lookup.

During an internet session the VPN service subscribes to default network changes, including while another app is in front. The notification, main screen and profile dialog share one passive observer. It sends no packets and releases its callback on shutdown. A default network change, loss, blocking or session replacement invalidates the previous report. The check requires an accessible VPN and, on API 30 and above, the correct owner UID. If Android refuses registration, the service retries with delays from two seconds up to one minute. Transport monitoring has a separate subscription and retry schedule.

From code 53 the app keeps the connection action disabled while the worker stops and releases the tunnel descriptor. If this takes time, **Disconnecting…** appears. Android may restore regular routing during this transition. Wait for **Connect** before starting again. The disposable internet test checks the enabled Connect button, the selected VPN service and all IPv4 and IPv6 tunnel routes after a manual stop, then checks that ordinary traffic works again.

On codes 45 and 46, the Quick Settings dialog can lose its fresh session sample if you pause before choosing a mode. Check the resulting mode on the tile and use **Session mode** in Keystone if needed. From code 47, the tile requests fresh samples while the dialog is visible for that unlocked session. On a slow Android 10 emulator, a second check could not confirm the protected dialog after a pause. If the dialog closes or your choice does not take effect, reopen the tile or use **Session mode** in Keystone. A change still requires a fresh, authenticated connection.

From code 46, when the VPN service observes the device become interactive after sleep, it can interrupt a long wait before retrying an unavailable contact. The next attempt still uses the selected Android network and the approved contact list. The two-second limit between connection attempts stays in force. Waking the device leaves a working connection alone. This change does not grant a Doze exemption, wake the phone or guarantee a specific recovery time.

From code 45, expand Android Quick Settings, choose **Edit** and add **Keystone** or **Keystone Preview** for the app you use. With the phone unlocked and the VPN authenticated, tap the tile to change the session mode without opening the main screen. The tile shows the effective mode. The dialog marks your choice and shows any reason for temporary Economy mode. The choice ends when the VPN disconnects.

The tile cannot connect or stop the VPN. While the device is locked, the session is missing or the service cannot confirm the connection, use the main screen after unlocking to check status. Android can take a moment to refresh the tile. If your device omits it, the same control is available under **Session mode**.

From code 52, the tile chooser accepts a selection for up to two minutes. An Android service rebind alone no longer dismisses it. Android may still close the window. If the session or its mode has changed, the screen has locked, or the chooser has expired, reopen the tile and check the current mode. Applying a selection still requires a current authenticated session.

From code 44, the internet session dialog compares each assigned IP address and default route with the active VPN Android reports for Keystone's UID. It also compares the DNS server list and warns when Android reports Private DNS. Android 11 and later must confirm the VPN owner UID. Android 10 exposes no owner UID, so the comparison is limited to the current default VPN. Missing or changing network information clears the previous result. The comparison runs only while this dialog is visible and sends no packets.

These observations cover the addresses, default routes and listed resolvers. They cannot confirm individual sites, traffic from other Android users or the DNS service a browser chooses. Check the [actual paths](../../../docs/network-protocol/phone-stage-eight.ru.md#проверка-маршрута-через-выход-keystone) independently. Pause transfers if an address, route or resolver still differs after the network settles.

Open **Settings → VPN session profile** to check the destination, primary TLS contact, any configured backup contacts and the saved mode used to start this VPN. For an internet exit, the dialog also shows the assigned addresses and DNS resolvers. The profile comes directly from the running service. It describes approved parameters. A backup can be carrying traffic and the exit can be temporarily unavailable. Check the main screen for the current connection status and active mode.

From code 43, the first line identifies the TLS contact used for the latest authenticated connection. **Backup 1** refers to the first numbered alternative in this dialog. The screen requires a current verified exit or peer sample. During recovery the contact becomes unconfirmed, even if you leave the dialog open. The contact label provides no assurance of internet reachability or Android blocking policy. The contact index stays out of the exported diagnostics.

The editor is hidden while the VPN is running, including Android Always-on starts. It returns when the VPN stops. An unsaved draft can still appear there. The profile dialog closes when the observed session changes or the activity leaves the screen.

If the internet exit stops responding, Keystone automatically tries to recover. To start a fresh connection yourself, tap **Reconnect to exit** on the recovery screen or at the bottom of **Settings** and confirm. Existing app connections can break. The service keeps the Android VPN interface, routes, DNS configuration and session mode selection. It restarts the transfer worker with the same approved profile, including its backup contacts. If the profile or VPN permission changed, review the settings before starting another session.

During a Keystone internet VPN, the main screen shows the Android **Block without VPN** setting separately from the authenticated exit. Tap it to review what happens if the app stops and open Android VPN settings. Select this app and enable **Always-on VPN**, then **Block connections without VPN**. With blocking on, applications can lose internet access while the exit is unavailable. Android applies the setting to the current user or profile. A device administrator can exempt applications. The setting alone cannot establish DNS confinement when the VPN process is absent.

The **Always-on · blocking off** label means Android can restart the VPN while allowing other routes in the meantime. A missing or contradictory response, or a policy sample at least five seconds old, prompts a check in Android settings. This indicator reports system policy. It cannot verify packets or change settings. The service independently asks Android before accepting a manual disconnect.

From code 39, Android Battery Saver and severe or higher thermal status temporarily select **Economy** on a Keystone VPN. When a limit overrides your choice, the session button shows the active mode and the current reason. Settings shows the mode Keystone will resume when all limits clear. Battery Saver leaves the Wi-Fi billing status unchanged. Network and device limits continue to apply if you change the session preference.

On an authenticated Keystone VPN, tap **Session mode** to select **Economy**, **Normal** or **Low Latency** without disconnecting. The button shows the effective mode reported by the worker. A metered link, data saver or other system limits can keep Economy active. The dialog marks your requested mode. Android's classification of the VPN as metered stays as established for this tunnel.

This choice lasts until the VPN stops. A new VPN session uses the saved profile. To change that default, edit **Settings → Resource mode** while disconnected. The session button leaves the approved exit, DNS, routes and persistent settings unchanged. It is unavailable for foreground nearby participation and when using another VPN.

From code 37, Android 13 and later can select English or Russian for this app. In Android Settings, open **Apps → Keystone → Language**. For a separate Preview installation choose **Keystone Preview**. Menu names depend on the device. Changing the language also updates the active VPN status notification when notifications are enabled. The notification channel and permission choice stay the same. Earlier Android versions use the system language.

From code 51, Keystone checks the raw size of pasted setup codes and connection fields before trimming spaces. A long paste can be clipped by Android. If Keystone rejects the field, clear it and paste the complete value again. For setup, the local text file option accepts one code with an optional line ending. Before writing a tunnel profile, Keystone checks that the fields still describe the approved connection.

Code 36 keeps the manual form, pending contact selection and an unsaved diagnostics export in app memory across rotation. It excludes this screen from Android's saved view state. If Android ends the process, review the last saved profile and start any interrupted permission or document request again. A six-field draft is retained only when every field fits within 512 characters. A longer entry discards the whole draft on recreation to avoid applying a truncated address or contact.

From code 35 the main launcher icon has round nodes on teal. **Keystone Preview** has diamond-shaped nodes on purple. The shapes distinguish the two apps on monochrome launchers, too. Before sharing a NodeId, check the app name at the top of the page. A launcher icon cannot establish who signed a package.

**VPN status notifications are optional.** Open **Settings** and tap **VPN notifications · off** to request them. On Android 13 or later the app asks once, when you tap. If you dismiss or decline, you can still approve the VPN and connect. Another tap opens Android's notification settings. On older phones the button takes you straight to system settings. Android's VPN consent and always-on controls are separate. The foreground service still has to start even with notifications disabled.

Starting, reconnecting and unconfirmed internet routes use the sync icon. A peer notification refers only to the authenticated peer route. If Android refuses to start the foreground service, return to the app and check the message before reconnecting.

The language scenario checks the active private notification while the independent probe is in front. It requires the same VPN process, interface and both default routes before and after gateway loss. The notification must lose its internet title during the outage and restore it after recovery. Only stage names are saved in `background_notifications`. The guest also checks the main screen and profile in English and Russian.

Keystone requests screenshot protection for the main window and its confirmation dialogs. It also hides non-system overlays where supported on Android 12 or later. If Android marks a touch as covered, even partially, Keystone cancels that gesture. Close any floating windows and tap again. On Android 13 or later the app disables its recent-apps thumbnail. These measures do not prevent a camera, an untrusted keyboard or a privileged accessibility service from reading input.

On a new phone, enroll that device and verify the exit again. Keystone disables Android backup. From code 34 it also excludes its private storage, preferences and app-specific external files from both cloud backup and device transfer on Android 12 and later. Files you explicitly saved with the system picker have their own storage and sharing settings. Manufacturer transfer tools need separate device checks.

After a network change, wait for a fresh status. Code 34 withdraws a verified indication on a route or contact change, or when the latest status sample reaches five seconds of age. A late sample from the old connection cannot restore it. Open **Export diagnostics** to review a fresh snapshot. The saved file contains exactly the metrics shown in the review. A missing status does not establish that traffic is blocked.

Before the VPN uses Wi-Fi, cellular or Ethernet, Keystone waits for Android to report that access is unblocked. It skips source addresses that are tentative or failed duplicate address detection. Losing the only usable path leaves the internet tunnel in recovery with its default routes in place. A renewal that only changes the lease timestamps keeps the current binding.

Keystone shows **Opening device key…** while a worker reads Android Keystore or enrolls a fresh installation. A rotated screen shares the pending read. Only the public NodeId returns to the interface. If the key is unavailable, keep the app data. The client cannot connect using a replacement identity.

The Android permission prompt applies to the manual connection you selected. Keystone compares the destination, contact, relay, tunnel addresses, DNS, backups and mode at permission return and again in the VPN service. If the selection changes or Android discards the pending request, review the saved settings and tap **Connect** again. System-managed restarts still require the stored profile and its exit approval.

Use [Keystone Preview](#test-alongside-an-existing-installation) to try the client without replacing the installed Keystone package. The Android launcher, VPN session, settings screen and notification identify this build as **Keystone Preview**.

Before saving a tunnel profile, Keystone checks that its destination, first hop and selected backup contacts refer to other devices. Their TLS addresses must differ from the tunnel addresses. The separate foreground peer mode over an existing VPN uses that VPN's routes.

Use unscoped unicast IPs for TLS contacts, tunnel addresses and DNS. Manual input, setup codes, signed contacts and packaged peers reject loopback, link-local, unspecified, multicast, IPv4-mapped IPv6 and limited broadcast addresses. For an IPv6 contact use `[address]:port`. A rejected submission leaves the previous saved profile intact.

From code 52, enter a manual contact as `192.0.2.8:443` or `[2001:db8::8]:443`. The port must be between 1 and 65535. For internet access, enter one DNS server IP or two different IPs separated by a comma, for example `192.0.2.53, 2001:db8::53`. Keep IPv6 resolver addresses bare. Empty entries, duplicates including equivalent spellings of IPv6, and the tunnel's own addresses are rejected. Replace the example addresses with the operator's values.

An older named profile can still open for editing. Correct an ambiguous address before connecting manually or saving again. Service restarts still compare the normalized internet profile with the original approval. Setup codes continue to use separate host and port fields.

If a backup saved by an older build has an unsupported address, connection stays blocked. In **Settings → Manage backup contacts** review the affected NodeIds and addresses. **Cancel** leaves the list untouched. **Remove listed** discards only the rejected entries. Valid backups and the existing exit approval are preserved. If needed, request a corrected signed invitation and verify the NodeId again.

Keystone checks every TLS contact separately. The selected network needs a usable source address of the same IP family and a matching route on that interface. A contact equal to a local address is skipped. On Android 13 and later a more specific exclusion takes precedence over a default route. Earlier Android versions expose less route information.

Keystone waits for Android to accept a network change before using the new path for a transport socket. A rejected switch retires the old selection. The service retries the choice, including a request to clear a lost path. If Android temporarily refuses to register a network observer, retries start at two seconds and back off to one minute. During recovery the service keeps the full tunnel interface open. Enable Android lockdown for protection if the process itself stops.

The stopped screen explains failed profile checks, missing VPN permission and tunnel creation failures. Connection fields request no autofill, predictive text or personalized keyboard learning. Use a trusted keyboard. The app still keeps the manual form draft across rotation. Android's document picker supplies content URIs for invitations and diagnostic files.

Setup, signed invitation and diagnostic transfers share one worker slot across screen rotations. Keystone requests cancellation when the screen stops or after 30 seconds and discards a late result. From code 50, while waiting for pipe or socket readiness it checks for cancellation every 200 ms. A provider blocked during open or an in-progress file operation can still occupy the slot. Code entry remains available. Signed invitations are limited to 32 KiB.

An input with a declared length must provide the whole slice. Keystone rejects a declared output slice too short for the diagnostics before sending JSON. Opening a destination can already truncate an old file. An interrupted write can leave a partial file, and a provider can complete a write after cancellation. Check the destination before retrying.

Before authorizing an internet exit, compare its full NodeId with the operator over a separate channel. The review shows the first relay if one is configured, the TLS endpoint, assigned IPv4 and IPv6 addresses and DNS. The service rechecks the saved approval on every launch, including Always-on and recovery after process loss. Changing one of these values or revoking consent requires another review. Reopen the app, verify the settings and use **Connect**. Previously confirmed profiles keep their existing record. Backup contacts have a separate approval step. Changing the resource mode alone preserves the approval.

The source build now distinguishes **Low Latency** from its Normal base profile in the live settings. A separate message explains when Economy temporarily overrides the saved preference. In Russian the selector reads **Обычный**, **Экономия** and **Низкая задержка**. The app also translates VPN protection guidance and service notifications. The saved choices, permissions and diagnostic export schema are unchanged. The export reports the effective mode displayed, including Low Latency and temporary Economy fallback.

If the packet pump stops, the app discards the cached details and stops offering them for export. Losing another required task reports unavailable status and clears the verification indicator. Android lockdown is still required to block traffic outside the VPN after process loss.

When the Activity stops asking for details, the worker stops preparing full snapshots and diagnostic JSON after four seconds. The notification and authenticated path checks continue. Reopening the app can briefly show verification in progress while fresh metrics arrive.

Main packages built with a temporary test certificate are for a clean test device. Preserve the existing installation and its data when the signer differs. The [phone guide](../../../docs/network-protocol/phone-stage-eight.ru.md) pins the separately signed code 21 APK.

### Test alongside an existing installation

With the [build prerequisites](#build), run `net/platforms/android/build.sh --preview "$PREVIEW_APK"`. The installer requires the same explicit option for a Preview APK. Omit `--install` to check the file offline.

```sh
python3 -IB net/platforms/android/install.py "$PREVIEW_APK" --preview \
  --sha256 "$EXPECTED_PREVIEW_SHA256" --signer-sha256 "$EXPECTED_PREVIEW_SIGNER_SHA256" \
  --install "$SERIAL"
```

Preview uses `org.keystone.net.preview`. Android assigns a separate UID, data directory and Keystore namespace. The [parallel installation check](identity-test/README.md#checks) compares both device identities across app restarts. Keep the original `org.keystone.net` and its data. Updating Preview in place also requires the original Preview signer. Use a controlled signing key for tests that must span builds.

### Keep the same Preview signer on Linux

Choose a signer **before first installing Preview**. An existing Preview needs its original signer. Generating another key cannot recover access to that installation. Keep both the original application and its data.

**One ZIP with Preview included.** On Linux, including Bazzite, first compare the SHA-256 of the complete ZIP against an independently trusted value. Python executes code from this archive. A checksum inside the ZIP cannot authenticate it. Read the [Russian walkthrough](preview-bundle.ru.txt) before installing on a test device. The bundle requires Python 3.11+, JDK 17 or 21 and Android SDK Build-Tools 35.0.0 in `ANDROID_HOME`. Device checks and installation also require Platform-Tools.

For bundles whose `--help` lists `sdk`, you can [prepare the Android tools](#prepare-android-tools-on-linux) without a checkout. Read the SDK terms and review `python3 -IB "$BUNDLE" sdk --list` first. If you accept the terms, run `python3 -IB "$BUNDLE" sdk --download "$tools"` or `python3 -IB "$BUNDLE" sdk --offline "$ARCHIVES" "$tools"` with a new destination. Use `source "$tools/activate"` in Bash. Only the explicit download command fetches archives. The SDK action runs separately from APK preparation, signing and installation.

```sh
python3 -IB "$BUNDLE" --help
key="$HOME/.local/share/keystone-preview/preview.p12"
# First installation only. Save this key, its password and the printed fingerprint.
python3 -IB "$BUNDLE" init "$key"
# On each update use your existing key and its original fingerprint.
python3 -IB "$BUNDLE" prepare "$key" "$PREVIEW_SIGNER" --check-device "$SERIAL"
```

Only replace `--check-device` with `--install` on a successful preflight when installation is needed and the Preview VPN is safely stopped. Use `--check-installed` to compare the installed copy or `--output "$NEW_APK"` to save a new personal APK offline. Temporary files are private. The bundle pins the input APK digest and signer, checks both again before signing and uses the same device guards as the standalone tools. The ZIP contains no SDK, contacts, exit settings or private key.

To build and verify this bundle, supply the same independently authenticated APK, its SHA-256, its signing certificate fingerprint and the full trusted commit of the installer tools on both commands. `SOURCE_COMMIT` identifies those tools. APK provenance depends on the separately supplied pins.

```sh
python3 -IB net/platforms/android/preview_kit.py --commit "$TRUSTED_COMMIT" --apk "$PREVIEW_APK" \
    --sha256 "$APK_SHA256" --signer-sha256 "$APK_SIGNER" --output-dir "$DIRECTORY"
python3 -IB net/platforms/android/preview_kit.py --commit "$TRUSTED_COMMIT" --apk "$PREVIEW_APK" \
    --sha256 "$APK_SHA256" --signer-sha256 "$APK_SIGNER" --verify "$BUNDLE"
```

**Separate APK and tools.**

Use the packaging script from the trusted source revision when checking historical kits. Recent kits include the pinned setup script for Linux. After verifying and extracting one, use `bash net/platforms/android/setup-linux.sh --list` to review the archives.

The [Linux installation kit](preview-kit.ru.txt) contains the three Python tools, a Russian guide, license files, the source commit and a list of file digests. Obtain an independent SHA-256 for the entire ZIP before extracting it to a fresh directory. Run `sha256sum --check SHA256SUMS` inside the extracted folder. The kit supports `init`, `prepare` and `install.py` for a separately downloaded Preview APK. It includes no SDK, APK, configuration or signing key.

To reproduce the ZIP in a trusted checkout, use an existing output directory and the full Git commit ID. Without `--commit` the tool reads HEAD. It packages committed files only. Verify an existing archive against a trusted revision with the second command, even if the download has a different name.

```sh
python3 -IB net/platforms/android/preview_kit.py --commit "$TRUSTED_COMMIT" --output-dir "$DIRECTORY"
python3 -IB net/platforms/android/preview_kit.py --commit "$TRUSTED_COMMIT" --verify "$ARCHIVE"
```

For a downloaded Preview, use Python 3.11+, JDK 17 or 21 with `keytool` on the path, and Android SDK Build-Tools 35.0.0 under `ANDROID_HOME`. Installation over USB also needs SDK Platform-Tools. Create a local Preview test key once in a private Linux terminal. Use a private directory outside the checkout on a filesystem that supports hard links.

```sh
key="$HOME/.local/share/keystone/preview-signing/preview.p12"
python3 -IB net/platforms/android/preview_key.py init "$key"
```

Use a unique passphrase of at least 12 printable ASCII characters. Keep a protected backup of the encrypted PKCS#12 file, store the passphrase separately and record the printed SHA-256 certificate fingerprint in a trusted place. The helper creates a 3,072-bit RSA key with a 10,000-day test certificate. It refuses an existing destination. The password is entered with echo disabled. The helper uses an anonymous Linux file descriptor for the JDK and a pipe for the Android signer.

Set `PREVIEW_SIGNER` to the **previously recorded** 64-digit certificate fingerprint. Leave other Android signer settings unset. For installation from a trusted checkout, set `SERIAL` to one authorized USB device or emulator listed by `adb devices`.

#### Use a downloaded Preview

Choose a trusted, **unconfigured** Preview with the current resources (code 37 or later). Obtain the source APK digest and its original certificate fingerprint independently from the trusted builder. A personal signature authorizes that code to update your Preview and access its existing data. Never use values supplied solely by an untrusted download.

Set `PREVIEW_APK` to the downloaded file and `FRESH_APK` to a new local filename ending in `.apk` in a private directory.

```sh
python3 -IB net/platforms/android/preview_key.py prepare "$key" "$PREVIEW_SIGNER" "$PREVIEW_APK" \
  --sha256 "$EXPECTED_PREVIEW_SHA256" --signer-sha256 "$EXPECTED_PREVIEW_SIGNER_SHA256" \
  --output "$FRESH_APK"
```

The helper verifies a private copy before prompting, checks the personal certificate, signs the copy and verifies it again. Both APKs must contain the same manifest, code, resources and native libraries. Packaged contacts are refused. Save the printed **new APK digest** and use it with your **personal** fingerprint and [`install.py --preview`](#test-alongside-an-existing-installation). The original digest and certificate identify only the downloaded file.

For one authorized device, you can avoid saving the personal APK. In the command above replace `--output "$FRESH_APK"` with one of the following options. Each invocation rechecks the source, prompts for the password, signs a temporary copy and verifies the personal signature and payload.

| Option | Result |
| --- | --- |
| `--check-device "$SERIAL"` | Read-only update or first-install preflight |
| `--install "$SERIAL"` | Install or update after repeating the checks, then verify the installed bytes |
| `--check-installed "$SERIAL"` | Compare the installed bytes with the newly signed copy without installing |

For an exact comparison use the same source APK, personal key and Build-Tools. End the VPN session before updating. Keep the same key for each subsequent release and require a greater version code. This operation does not compile the app, uninstall any package or grant VPN permission.

#### Build from source

For a local build, install the [build prerequisites](#build) and run this from a trusted checkout.

```sh
python3 -IB net/platforms/android/preview_key.py install "$key" "$PREVIEW_SIGNER" "$SERIAL"
```

The command builds Preview in a new private directory, asks for the passphrase at signing time, checks the certificate, package and both native libraries and runs the installer with the digest of that build. It checks the installed bytes and removes the temporary files. It cannot take a downloaded APK, uninstall an app, copy the main identity or grant VPN consent. If installation is interrupted, check the device before retrying.

To keep a signed APK without installing it, set `PREVIEW_APK` to a fresh local output filename.

```sh
net/platforms/android/build.sh --preview --personal-key "$key" "$PREVIEW_SIGNER" "$PREVIEW_APK"
```

The build prompts for the passphrase at signing time. It compares the certificate with the trusted fingerprint before signing, checks the package is Preview and verifies the signed APK again before publishing the file. Use the printed APK hash and the original certificate fingerprint with the [installer](#verify-and-install-from-linux). Keep the same package and key for updates and increment the version code. This key signs local test builds. It does not recover the phone's NodeId or authorize an internet exit.

Open **Keystone Preview → Settings**. Send its own public NodeId privately to the test operator. A setup code bound to the original app will be rejected. Do not copy the original app's private data. Launching Preview does not request VPN permission. Android allows only one active VPN per user. Preserve existing Always-on and blocking settings. Use a separate test device for an exit connection if another VPN must stay active.

Code 21 introduced a distinct state for a running host with zero neighbors.

[Local code 20 checks](../../../docs/network-protocol/evidence/android-v20-stage-eight.json) cover the same-signer upgrade and LAN participation. [Four hosted guests](../../../docs/network-protocol/evidence/android-v20-hosted-client-stage-eight.json) used another APK signed inside GitHub Actions. All 28 authenticated radio exchanges and four exit suites per profile passed. An open TCP connection closed on return to Wi-Fi. A new one worked in 5.63 seconds.

For Android client or shared core changes, the hosted workflow runs [radio, setup, backup, languages, idle and document scenarios](emulator_regression.py) serially after the VPN contact, identity, installation and nearby checks. Each uses a fresh guest without a host internet route. The radio guest exercises Wi-Fi cost, sleep, emulated cellular, diagnostics and reboot. Setup and backup exercise ordinary applications, gateway loss, lockdown and revocation. The backup guest also [measures reconnection](../../../docs/network-protocol/android-handover-stage-eight.md) with an ordinary TCP socket and a second one explicitly bound to the active VPN. An interrupted original socket can coexist with a successful fresh connection.

Before the first direct socket check, a fresh guest must keep the same default Wi-Fi network for five seconds. The controller can select AndroidWifi once during this warm-up. The ordinary application must then confirm a stable Wi-Fi source for two seconds within its own 20-second deadline. There is still only one TCP attempt. A failed warm-up reports the last failed prerequisite without exporting network identifiers. Protected and post-stop checks never wait for a preferred transport.

For a personal contact carried by an existing VPN, each forced client restart requires both an absent client process and no established connection at the isolated peer within 15 seconds. A lost ADB transport fails the check. If the connection persists, the report distinguishes an unconfirmed process stop from a peer connection with or without a forwarded TCP close signal. A close signal alone cannot establish disconnection.

After the API 35 checks, the same signed Preview used by the installer test runs on a fresh Android 16 (API 36) guest. The `preview36` scenario checks the separate package, the protected setup and consent screens, installer refusal with an active VPN, IPv4 and IPv6 TCP and UDP controls, DNS, WebView HTTPS, gateway failure, reconnection and disconnect. It uses the same optimized Linux worker as the document scenario. The two scheduled application suites start 120 seconds apart and each verifies a 4 MiB HTTPS transfer. Two additional suites cover both sides of the gateway outage. The **Android Preview** annotation contains only aggregate results and digests. This is a short compatibility check. The four-hour measurement still uses the main app on API 35.

The Preview guest also runs [an outage during deep Doze](emulator_doze.py). With the exit stopped, it requests two minutes of deep idle on the disposable emulator. It checks both Android power services, the original VPN process and interface, both routes and the independent host listeners every 30 seconds. After wake a separate app tries direct TCP and UDP over both address families while the exit is still down. All four direct paths must remain blocked. The gateway then returns and the application suite must pass on the original VPN. The guest restores its previous deep idle setting and power source. These checks exercise forced idle on a virtual phone. They cannot measure physical battery drain or prove continuous blocking between observations.

To repeat the check on a Linux KVM host with the default AOSP API 36 x86_64 image, private namespaces, TUN and the [full exit prerequisites](#full-internet-acceptance), use an unconfigured signed Preview, an optimized Linux worker and a new output directory. Set `JAVA_HOME` to JDK 17.

```sh
python3 -IB net/platforms/android/emulator_regression.py --scenario preview36 \
    --sdk "$ANDROID_HOME" --binary "$WORKER" --apk "$PREVIEW_APK" --evidence "$EVIDENCE"
```

The setup guest runs [`--check-vpn-protection`](emulator_protection.py) with the existing lockdown test on a disposable emulator. It compares the app's button and disconnect control with Android's settings before Always-on, with Always-on alone, with blocking and again after an offline boot and recovery. It also opens the protected explanation and checks the shortcut to Android VPN settings. The reader requires the separate IPv4 and IPv6 TCP and UDP controls across gateway loss, force-stop, restart and manual disconnect. Never run the lockdown fixture on a daily-use device.

To compare Android versions, use the manual **Network protocol** workflow with `android_setup_matrix` enabled. This adds fresh Android 16 and 17 guests to the regular suite. All three setup runs use the same ordinary APK and debug worker. Select the four-hour document workload in a separate run to stay within the six-hour job limit. A failed API 35 result still fails the job. A boot failure or an unavailable system image provides no DNS evidence.

On a Linux KVM host, use the same isolation prerequisites as above. Install the default AOSP x86_64 system images for API 35, 36 and 37. The SDK package for Android 17 is `system-images;android-37.0;default;x86_64`. Use a new evidence directory for each invocation. The controller verifies each running guest's API and leaves the application target unchanged.

~~~sh
python3 -IB net/platforms/android/emulator_regression.py --scenario setup --setup-api 37 \
    --sdk "$ANDROID_HOME" --binary "$WORKER" --apk "$APK" --evidence "$EVIDENCE"
~~~

The setup and Android 16 Preview guests start the emulator with `-dns-server 127.0.0.1` inside its private namespace for [`--check-dns-paths`](emulator_dns.py). A separate app calls Android DnsResolver with the default network, fresh test names and flags that disable cache lookup and storage. The A and AAAA answers differ between the loopback listener and the exit. The listener must see each test query before connection and after deliberate disconnect. While connected, only the exit may answer. During gateway loss and immediately after waking with the exit still offline, both calls must report timeout or unreachable. Even one test query at the direct listener during protection fails the check.

The setup guest also queries both record types under Android lockdown, after force-stopping the VPN. The VPN process and both default tunnel routes must be absent. A timeout, a network unreachable error or an explicit permission denial counts as blocked only while the direct listener stays silent. After reboot with Always-on and blocking enabled, both answers must again come from the exit. Missing callbacks, parser errors and negative DNS answers fail the check. These checks cover the Android system resolver in this AOSP configuration. Apps with custom resolvers and a phone with strict Private DNS need separate tests.

Setup and backup guests also call `InetAddress.getAllByName` in the independent application, using a separate fresh hostname at every step. Android can choose IPv4, IPv6 or both. The `host_lookup` results record each returned family (`4`, `6` or `46`) and its source (`direct` or `exit`). The two explicit A and AAAA checks remain mandatory. Duplicate, mixed and unknown answers fail. During an outage or a forced stop the ordinary lookup must return `unresolved`, the typed calls must meet the blocking checks above, and the direct listener must see no test queries. The backup guest skips the forced stop and checks recovery after reboot independently.

On failure the listener reports the query types it observed. The `host queries` field counts only the separate ordinary lookup. When one complete set of resolver results immediately precedes that observation, the failure hint also reports the probe's default network, A and AAAA results and ordinary lookup result. For example, `app network=none A=direct AAAA=direct` means Android returned both direct control answers even though the probe saw no default network. Missing or inconsistent rows leave the corresponding details out. The first unexpected direct query still fails the run, even if the app receives an error.

If the direct listener observes the current test request, the controller rechecks lockdown, the missing VPN process and both routes before reporting the observed record types. Any unexpected test query still fails the scenario, including a query whose reply never arrived. The failure hint omits names, addresses and Android logs.

The **Android handovers** report ties the backup guest's client, worker and probe digests to three ordered changes. The first two move to mobile data and back to Wi-Fi. The final switch to mobile data starts with the screen asleep. Both held sockets must start on an active VPN. The ordinary socket uses the system default and the comparison socket explicitly binds to that VPN. A fresh echo also requires the same default VPN at the beginning and end of that exchange. A failed held socket remains a separate outcome. A finished socket requires all 96 verified replies and a final reply at or after authentication on the new path.

The backup scenario uses an unreachable primary and a separately approved invitation to the same exit. [`--check-backup-contact`](emulator_profile.py) requires the exact configured addresses and first backup label in a protected dialog. It stops the gateway with that dialog open, waits for the verification label to clear, then checks the first backup again after application traffic recovers. The report keeps only the ordered states. A changed VPN session during either dialog check fails the scenario.

The backup guest starts its own DNS listener with the same emulator DNS setting. `--check-backup-dns` tests the ordinary application's A, AAAA and standard host lookups before connection, on the backup path, during gateway loss, after recovery, after restarting the stopped client on the same boot, after an offline reboot with Wi-Fi restored, and after manual disconnect. The `restarted` check repeats the direct IPv4 and IPv6 TCP and UDP controls before the DNS checks. It verifies both VPN routes and the original Android Always-on and blocking settings on both sides of each group. The reboot DNS check runs under the same policy before disabling blocking.

The **Android handovers** report includes the ordered `backup_dns`, `host_lookup` and `direct_paths` results. While the VPN process is absent this guest exercises direct sockets only. The setup guest independently requires the full DNS sequence including force-stop. Any leak there still fails CI even if backup recovery succeeds.

In `guest_timing`, offsets in milliseconds use one device clock from the switch marker. A negative `last_reply_ms` puts the last verified reply before the trigger. `before_marker` counts completed replies before that marker. `vpn_snapshot` compares the network at the start and end only. The controller's seconds include host polling and wake-up time on the locked round. Keep the two clocks separate. The report excludes logcat text, addresses and device identifiers.

The [languages guest](emulator_language.py) accepts the optional notification prompt through Android's permission dialog. The setup guest declines that prompt. With an authenticated exit, the language check switches from English to Russian and back, reads the private service notification, channel name and protected app screen, and checks the VPN process start time, interface index, both default routes and device identity. The ordinary application verifies connectivity after the changes and again after a gateway restart. Only fixed outcomes and validated counters leave the fixture. The guest's screen contents and notification dumps stay private.

The same guest runs [`--check-session-profile`](emulator_profile.py) in both languages and again with Low Latency active after a manual exit restart. It requires the verified primary label, original Normal preference, exact exit, primary address, assigned IPv4 and IPv6 and DNS in a protected dialog. It also checks that the session button disappears and an editable form returns after disconnect.

[`--check-mode-tile`](emulator_tile.py) opens Quick Settings over a foreground test app with an ordinary TCP socket. The controller leaves the first picker open for at least 35 seconds and rechecks its protective window flag and selected item. It requires Normal → Low Latency → Economy → Normal, cancels the last dialog, removes the tile and confirms the original VPN process and interface. Each row in `mode_tile` includes the time from observing the protected dialog to acting on it in `visible_ms`, and pre-action and post-action exchange counts.

For a configured upgrade, run [the internet fixture](emulator_internet.py) on a fresh disposable emulator with isolated DNS as in the setup scenario. Use the previous trusted Preview as `--apk`. Add `--preview --check-setup-code --check-direct-families --check-dns-paths --upgrade-preview NEW_APK NEW_SHA256 SIGNER_SHA256`. The two APKs must have the same trusted signing certificate. Use a newer build that includes the session profile and route display. This separate test never uses a personal phone.

[The upgrade controller](emulator_preview_upgrade.py) requires both the read-only device check and the installer to refuse replacement during an active VPN. It verifies the original session after each refusal. It then disconnects through the app, updates the package, verifies the installed bytes, UID and device identity, and requires a one-tap connection using the saved exit. Direct listeners remain active across both sessions. The normal profile, application, gateway restart and disconnect checks follow the update.

The hosted language guest runs [`--check-session-modes`](emulator_session.py) on unmetered Wi-Fi. First, the test app opens an ordinary TCP socket. Keystone stays in Normal while the test activity is hidden for at least 12 seconds. The controller records whether the socket still works when the app returns. A fresh connection must succeed. Android can close sockets of cached apps even when the VPN stays up. The report keeps this observation separate from the mode changes.

For the active transfer the test app starts a non-exported `dataSync` foreground service from its visible activity. Only the lab APK declares that service. It uses an ordinary unbound TCP socket, checks every reply and the default VPN through Normal → Low Latency → Economy, and never reconnects. After each mode confirmation the controller requires two more exchanges on the same socket, a separate fresh connection and the original VPN process, TUN and default routes. Peak echo time and the count of replies taking over 3.5 seconds are cumulative. The test then closes the probe, disconnects deliberately, reconnects and checks the worker's active mode against the saved Normal preference. These results cover active transfers. Apps that become cached can still lose their connections.

A separate [Linux kernel test](session_lab.py) exercises the Android native policy update and packet pump without relying on Android process scheduling. From the repository root run `bash net/platforms/android/check_session.sh` on Linux with TUN, private user and network namespaces, Python 3.12+, iproute2, jq and the workspace Rust toolchain. The script builds the native test executable, then starts two processes with fresh identities, one TUN each and a pinned TLS connection over loopback. This is the required setup for the kernel test skipped by plain `cargo test`.

The isolated application opens IPv4 and IPv6 TCP connections. It sends the first half of an 8 KiB request before each policy update and completes the transfer on the same socket afterward. It also tries a fresh connection on each family. The checks cover live modes, power and data saving, thermal limits, metered Wi-Fi and roaming. The whole sequence runs on both IPv4 and IPv6 TLS links. Android OS power management, process survival and user interface actions still require the separate emulator runs.

For a sustained test of that native policy on Linux, use a fresh local output path. This example runs one 14-step cycle plus the closing exchange over an IPv6 TLS connection. Use `--tls-family 4` with a different file to test IPv4 transport. Both exercise IPv4 and IPv6 applications.

```sh
bash net/platforms/android/check_session.sh --endurance \
  --tls-family 6 --cycles 1 --period-seconds 8 --output /tmp/keystone-policy-v6.json
python3 -IB net/platforms/android/session_endurance.py check /tmp/keystone-policy-v6.json
```

The release test executable dials the authenticated exit once. Each step verifies 64 KiB of application data, checks the original neighbor on both ends and samples both processes. A missed period, missing reply, process exit, changed executable or incomplete shutdown fails the run. Every completed exchange must advance both process CPU clocks. The report lists process CPU time in nanoseconds, resident memory from Linux `smaps_rollup` in KiB, threads and open file descriptors. Memory peaks are the largest observed samples and can miss spikes between exchanges. CPU time covers the interval between the first and last counter samples. Peak exchange time includes application I/O, the policy change and counter reads.

Use `--cycles 104 --period-seconds 30` for 12 hours and 8 minutes with 1,457 exchanges. The [replay command](session_endurance.py) validates the schedule and process counters and recomputes the summary. Keep the executable digest and the controller revision with each result. The test injects policy inputs into the Linux build of the Android native library. It measures neither phone battery use nor Android process scheduling.

[`--check-battery-saver`](emulator_saver.py) requires a fresh, powered Android emulator with Battery Saver off. It disconnects virtual charging and requests Battery Saver through the Android power service. The test reads the OS state machine, expects Normal → Economy → Normal on unmetered Wi-Fi, checks a new application socket and the blocked direct destination at each stage, and requires both VPN default routes, one TUN index and one process start time. It restores and verifies the initial virtual power source even after a failed check. This tests OS policy transitions. Physical battery usage and thermal behavior still require hardware.

[`--check-exit-retry`](emulator_retry.py) cancels the protected confirmation once, then stops the private gateway and confirms the restart during the outage. A separate app uses its visible dataSync service while the user operates Keystone. It watches the Android default VPN and sends UDP to the two emulator host aliases through fresh sockets about every 100 ms. Its report counts complete IPv4 and IPv6 pairs in groups of five and records the longest observed gap. The controller checks independent loopback listeners, requires the same process and TUN, tests blocked TCP and UDP on both families, restores the pinned gateway and requires fresh authentication and Low Latency. The guard fails on a missing group, a change of network or a gap above five seconds. Its error report contains only a fixed category. Sampling cannot rule out every brief interruption. The ordinary automatic recovery check runs separately.

The idle guest makes two fresh connections, then measures Economy, Normal and Low Latency separately on unmetered Wi-Fi with the screen asleep for 135 seconds each. It verifies one continuous TCP socket, an unchanged path, idle accounting and all four TCP/UDP IPv4/IPv6 echoes after each wake. Its report includes 20 verified exchanges and the tested APK and worker digests. These are emulator network counters. Battery use and time on a physical mobile radio need separate measurements.

The setup guest also runs [an ordinary application TCP test](probe/LoadProbe.java) through the accepted internet exit. For each IP family it measures 24 numbered, verified 64-byte echoes on one connection before load, followed by 24 during one or more concurrent 2 MiB HTTPS downloads. Each file must match its SHA-256. The Android probe checks the active VPN before the test and after each download. These snapshots cannot rule out a brief change in between. The test accepts at most eight downloads per family.

The [report reader](emulator_regression.py) checks each exchange against the first and last observed body bytes on the same monotonic clock. A reply crossing the last byte is listed separately and cannot count toward 24. The report uses nearest-rank p50 and p95 in milliseconds and includes each maximum. For a standalone isolated exit test add `--check-load` to `emulator_internet.py`. A successful `emulator_regression.py --scenario setup` checks both families, four application suites and the installed APK digest before publishing the summary.

For each 2 MiB download, `transfers` records the time from the first body read to the final body read in milliseconds and the number of completed echoes inside that window. A short download can contribute zero echoes. Compare the transfer times alongside the percentiles. They exclude DNS, connection setup and TLS negotiation.

The API 36 Preview scenario also checks latency during HTTPS uploads. The ordinary test app writes a fixed-length 2 MiB POST to each private test host using a fresh random 8 KiB block repeated 256 times. The server returns the SHA-256 of the received bytes. The app checks the status, content type, exact response length and digest. The hosted controller compares the order, address family and number of completed POSTs with independent observations at the private service. Both families must have 24 idle and 24 concurrent echoes on the original socket for that family.

The `upload` report starts the timer after flushing the first block. Each `write_ms` ends after flushing the final block and `receipt_ms` ends after the digest check. Only replies completed inside the write window contribute to loaded percentiles. Buffering can make this window shorter than transmission over the network. For a private standalone test add `--check-upload`. Combining it with `--compare-load-modes` tests both directions in each mode. The [isolated Linux JVM test](latency-test/README.md) runs the same Java code independently of Android.

The document guest exercises the local file picker and two application suites separated by a gateway restart. It uses a release build of the Linux exit. Before the restart, [the comparison](emulator_load.py) runs the same load test in Normal, Low Latency, Economy and then Normal again. Each mode change reconnects the same saved profile through the UI. The test checks both VPN routes and the active mode on unmetered Wi-Fi before and after each measurement, then verifies that a direct socket cannot reach the host control. The repeated Normal run helps identify drift. Differences between the setup and document guests can include scheduler and startup effects as well as worker optimization.

During the outage, [the test application](probe/RangeProbe.java) checks a resumable HTTPS download. It verifies and saves the first 512 KiB of a 2 MiB response. The private server attempts the next bytes only after the controller confirms the exit process has stopped. A timeout, socket closure or EOF is required. After recovery a fresh test app process reads the saved prefix, sends a byte range with the original strong ETag in `If-Match` and must receive HTTP 206 for exactly the remaining 1.5 MiB. The combined file must match its SHA-256. [The controller](emulator_resume.py) checks the original VPN process and TUN and matches the request sequence to the exit-side source. The document guest uses IPv4, and the API 36 Preview guest uses IPv6 with a Doze interval before recovery. Applications must support resuming downloads themselves.

After recovery the hosted document guest runs four more complete suites at 0, 2, 4 and 6 minutes. The job requires all six suites, WebView HTTPS, a positive CPU delta, the original VPN process and matching hashes of the client, probe and exit. Only aggregate counters and timings reach the job annotations. This short check can detect a restart or missed sample. Long-run growth and physical battery use require separate measurements. To reproduce the hosted workload in a private guest, pass `--check-setup-document --compare-load-modes --check-direct-families --resume-download v4 --endurance-minutes 6`.

For a four-hour trial, start **Network protocol** manually on the intended ref with **Run a four-hour Android document workload on one fixed build** selected. Equivalently, use `gh workflow run network-protocol.yml --ref "$REF" -f android_endurance=true`. Pushes leave that run on its initial commit. Its document scenario keeps the two-minute interval and the same browser, load, gateway failure, IPv4 and IPv6 checks. It must complete 121 timed suites (484 MiB verified HTTPS) plus the two gateway suites. Both a late sample and an early stop invalidate the measurement.

The workflow retains `android-endurance.json` for seven days in the `keystone-android-counters-<commit>-<attempt>` artifact after the document scenario passes. Verify it with `python3 -IB net/platforms/android/emulator_endurance.py android-endurance.json` and compare all three SHA-256 values with the job's Android resources annotation. The file contains the timing and resource counters only, with package, guest and build metadata. Check the other scenario outcomes separately. To run the same workload locally, add `--extended-document` to the [regression controller](emulator_regression.py) with `--scenario document`.

### Checking direct connections outside the VPN

The setup, backup, document, languages and Android 16 Preview guests use `--check-direct-families` in addition to the IPv4 TCP control. The [host listeners](emulator_controls.py) bind only to loopback in an isolated namespace. Before connecting and after a manual disconnect the ordinary app must receive its own fresh marker over TCP and UDP through both Android emulator aliases (`10.0.2.2` and `fec0::2`). Run the checks on an AOSP image with both aliases available. A missing positive control invalidates the run.

With the VPN active, while the gateway is stopped and after recovery, the app must report a recognized socket failure for all four paths. The listeners must observe no new accept or datagram, including a TCP connection that sent no bytes. The runner verifies both VPN routes before and after each group. The setup and backup guests also try all four paths during a lockdown force-stop and after reboot. Before and after the force-stop socket checks, the VPN process and both tunnel routes must be absent and Android must still report blocking for the tested VPN package. These controls check specific destinations and times. They cannot rule out every possible leak on a physical network.

An incomplete probe fails the check. For an ordered sequence ending in a probe error, the diagnostic names the stage, the first missing transport and address family, and a fixed error category. The missing row alone cannot establish whether a packet escaped. During protected checks the runner also checks the host listeners when the probe fails and reports any observed traffic first.

### Resource use during repeated application traffic

Use the same fresh, private AOSP guest and isolated Linux exit fixture as the standalone exit test. The host namespace must have no default route. For a Preview APK include `--preview`. The runner checks the installed client and probe bytes before use.

```sh
python3 -B net/platforms/android/emulator_internet.py \
  --serial "$SERIAL" --adb-port "$ADB_PORT" --apk "$PREVIEW_APK" --preview \
  --binary "$NODE" --evidence "$PRIVATE_RESULTS" --endurance-minutes 60
python3 -IB net/platforms/android/emulator_endurance.py "$PRIVATE_RESULTS/android-endurance.json"
```

Choose a duration up to 1,440 minutes containing at least one whole interval. The interval starts after the gateway restart and recovery check. A fresh probe runs immediately and every 120 seconds by default through the end of the requested time. Each suite checks system name resolution, TCP and UDP echoes and one verified 2 MiB TLS download per IP family. It requires the exact system DNS addresses and verifies a complete A response over IPv6 HTTPS and a complete AAAA response over IPv4 HTTPS. The fixture certificate must fail outside its approved names.

For a slower guest, select `--endurance-interval-seconds 300` or `--endurance-interval-seconds 600` before starting. For example, a 20-minute run at 600 seconds requires full suites at 0, 10 and 20 minutes. This gives the host longer to observe each suite. Socket and TLS timeouts in the Android APK stay fixed. The receipt includes the interval. Compare measurements only for equivalent workloads, cadence and guest configurations.

The standard test also loads a page in Android WebView before stopping the gateway. If a guest cannot run its renderer, an independent resource measurement can use `--endurance-without-webview` with a fixed duration. The receipt and its summary then show `"webview": "excluded"`. This still requires the ordinary app's full IPv4 and IPv6 suite, direct socket controls and gateway recovery. It provides no browser result. The hosted browser test remains mandatory.

The [measurement code](emulator_endurance.py) requires the same VPN process and start time, nondecreasing CPU ticks, both default routes at the sample boundaries and no new direct control connection. A suite starting 30 seconds late or still running at the next deadline invalidates the trial. Only a complete disconnect and readback of both APKs and the worker digest allow a receipt. Keep the other files private. The receipt excludes process IDs and raw device logs.

The summary compares median resident memory in the first and last windows of up to ten completed suites. Peak RSS and thread counts are sampled, so a short peak between samples can escape observation. Guest CPU time does not predict battery drain or performance on physical hardware. A device that restricts process statistics cannot provide this result without a different measurement method. Leave its access controls intact.

### Replaying the four-hour hosted run

The optional four-hour document scenario saves `android-endurance.json`
as a seven-day GitHub Actions artifact. After a successful measurement
the job also records the same allowlisted counters in eight notices. The
notices are visible to people who can read the check and can remain after
artifact expiry. They contain no device identifiers, addresses, Android
logs or APK files. This applies to new runs with the annotation step.

Use the Android job ID from the intended commit and attempt. Verify the
job's head SHA and conclusion separately. To check one complete resource
measurement independently of the result of other scenarios, use

```sh
gh api "repos/pluseight8/keystone/check-runs/$ANDROID_JOB_ID/annotations?per_page=100" > annotations.json
python3 -IB net/platforms/android/endurance_annotations.py annotations.json --restore counters.json
```

Use a new destination. The reader checks the sample cadence, digest and
aggregate, including the APK, worker and probe hashes. A successful replay
does not establish the result of any other scenario. The sample digest
detects mixed or changed batches. It is not a signature.

The [Android 15 run on code 50](../../../docs/network-protocol/evidence/android-v50-job-153491386680.json) includes [121 timed samples](../../../docs/network-protocol/evidence/android-endurance-v50-job-153491386680.json). Its document scenario completed four hours. The separate DNS and Quick Settings failures kept that job red.

From the repository root, check the saved guest intervals and hosted counters offline with

```sh
python3 -IB net/platforms/android/test_emulator_regression.py SavedEnduranceTests
```

This replays the stored counters against their summaries. It checks WebView coverage and regenerates the hosted batches against the recorded application, probe and worker hashes. The original GitHub notices are still needed to verify their origin independently.

### Review a saved fallback before approving an exit

From code 54, **Use the selected exit?** lists the saved backup contacts Keystone may try for that destination. The order matches the session profile. Check each full NodeId and TLS address independently, including when importing a new code for an exit you used before. To remove an old contact, cancel the prompt and open **Settings → Manage backup contacts** for that destination. A list change while the prompt is open requires another review before the app saves this selection or requests VPN consent.

The existing approval for a saved exit and the separate invitation checks remain in effect. Reconnecting to an approved profile still uses the saved selection. The current `--check-backup-contact` guest requires a matching client. It verifies the secure dialog, DNS warning, primary and fallback contacts, assignments and resolvers before approval. The report records `backup_review` without the identities or addresses.

### Prepare Android tools on Linux

On Linux x86-64, skip this step if you already have a suitable JDK and Android SDK. For a private installation, start in the repository root as your desktop user. Review the [Android SDK terms](https://developer.android.com/studio/terms) and the archive list before downloading. Use only tools whose terms you accept. The helper requires Bash, GNU coreutils, tar, gzip, unzip and curl for online downloads. The installer also needs Python 3.11+.

```bash
tools="$HOME/.local/share/keystone/android-tools"
net/platforms/android/setup-linux.sh --list
net/platforms/android/setup-linux.sh --download "$tools"
source "$tools/activate"
```

The helper checks SHA-256 before unpacking each original archive. It installs Temurin 17, build-tools 35.0.0 and platform-tools 37.0.3 in a **new** directory. It leaves your shell profile and devices alone. Source the activation file in each Bash session that needs these tools. Keep the directory at its original location.

For an offline install, copy the original files from the listed URLs into one directory, preserving their names. Replace the download command with `net/platforms/android/setup-linux.sh --offline "$ARCHIVES" "$tools"`. For a source build, put `--build` before `--list`, `--download` or `--offline` throughout and use a fresh destination. This adds platform 35, NDK r28c and the Kotlin compiler from Gradle 8.13. Install Rust 1.99.1, both Rust targets and `zip` separately. An offline tools installation does not populate the Cargo cache.

### Verify and install from Linux

Use Python 3.11+, a JDK and Android SDK build-tools 35.0.0 under `ANDROID_HOME`. Obtain both expected SHA-256 values independently from the trusted builder. Deriving them from an unknown download would let a substituted APK supply its own expected values.

```sh
python3 -IB net/platforms/android/install.py "$APK" \
    --sha256 "$EXPECTED_APK_SHA256" --signer-sha256 "$EXPECTED_SIGNER_SHA256"
```

The command above verifies a private copy offline. It checks the digest, certificate, v3 signature, package name, SDK levels and ZIP alignment. It inspects both uncompressed native libraries for the correct ELF architecture, load segments aligned for 16 KiB pages, a RELRO segment, a non-executable stack and absence of writable executable segments.

For device actions, use recent SDK platform-tools and authorize only a trusted workstation on the test device. Identify its serial with `"$ANDROID_HOME/platform-tools/adb" devices`. Include `--preview` for the separate Preview package.

To check a candidate before installing, run the following command with the **new** APK. It distinguishes a fresh installation, identical bytes and a compatible update. A replacement requires a higher version, the same signer, no use by other profiles and a stopped VPN service. A refusal leaves the app and VPN untouched. This check cannot predict Android's final decision or reserve space. The installer repeats the checks when you explicitly request installation.

```sh
python3 -IB net/platforms/android/install.py "$APK" \
    --sha256 "$EXPECTED_APK_SHA256" --signer-sha256 "$EXPECTED_SIGNER_SHA256" \
    --check-device "$SERIAL"
```

To check an existing installation, use the following command. It works during a VPN session. It verifies the local APK, pulls only the selected app's base APK for the active user and compares its SHA-256. A missing, split or different package fails the check. If the package path or user changes during readback, check again once the device settles. This action never installs or replaces an app.

```sh
python3 -IB net/platforms/android/install.py "$APK" \
    --sha256 "$EXPECTED_APK_SHA256" --signer-sha256 "$EXPECTED_SIGNER_SHA256" \
    --check-installed "$SERIAL"
```

For installation or an update, stop any active session first. An Android package update can interrupt the VPN. Use Android lockdown if applications must stay blocked during the update.

```sh
python3 -IB net/platforms/android/install.py "$APK" \
    --sha256 "$EXPECTED_APK_SHA256" --signer-sha256 "$EXPECTED_SIGNER_SHA256" \
    --install "$SERIAL"
```

The installer checks the active Android user and the existing APK before replacing it. It accepts identical bytes without reinstalling, rejects conflicting signers and non-increasing versions, then reads back the installed APK. Android shares the base APK across users. The installer refuses an update when another account or work profile has Keystone, or when it cannot verify the profile list. It never uninstalls, clears data, grants permissions or starts a connection. It supports a single base APK in the ordinary internal app directory. If a profile, split installation or restricted device prevents verification, preserve the installation. Disable USB debugging after testing. Compare the original device ID and profiles before reconnecting.

Before replacing a package, the installer asks Android about that package's VPN service. It stops the update if the service is running or Android cannot confirm that it is stopped. This check leaves the VPN alone. A byte-for-byte verification still works during a session. The check is a snapshot. Avoid reconnecting during the update and keep Android lockdown enabled if required. A manual APK installation outside the installer skips this check.

An ADB error identifies the failed step. If installation or readback times out, the package may already have changed. Use `--check-installed` with the same expected hashes before deciding whether to retry. The installer never repeats a failed operation automatically or prints raw device output.

### Connect and inspect the session

The main screen shows the current state, the scope of the selected connection and one **Connect** or **Disconnect** button. Opening the app does not start a connection. A saved profile is ready for one tap. Android may still require VPN approval. A changed exit requires a separate trust decision.

Open **Settings** for this device's public ID, setup codes, manual profiles, network details and diagnostics. **Done** returns to the main screen. The Russian controls are **Подключиться**, **Отключиться**, **Настройки** and **Готово**.

### Keep the current VPN

With an existing VPN visible to this app, tap **Connect** for a remembered or bundled trusted peer. Otherwise a shared private IPv4 VPN with multicast can discover peers automatically without an enrollment code. Administrators can review pinned servers in Settings. Choose **Connect once** or **Connect and remember**. The second choice saves the full reviewed list when one contact authenticates. Addresses outside the selected VPN are skipped. The first verified contact ends selection. Losing it requires a fresh tap. On the next launch, tap **Connect** with your VPN active. **Settings → Forget VPN peer** removes the selection.

This is a foreground peer connection. Android keeps the existing VPN and other apps keep their current routes. See [routing, limitations and the independent VPN fixture](../../../docs/network-protocol/existing-vpn-stage-eight.md#android).

### Nearby participants

With no saved profile or packaged peer, tap **Connect** on a private Wi-Fi or Ethernet network. Local announcements expose your IP and a fresh public key per session. Keystone uses the device's existing identity. **Your network is active** appears when the listener is ready and you are alone. Once another host authenticates, **Networks joined** shows the direct neighbor count. You stay a host when the last neighbor leaves. Local participation leaves the internet route and DNS alone. It grants no application access, exit or transit permission and creates no VPN.

Keep the app visible. **Disconnect**, leaving the screen for another app, a change of default network or losing the selected address stops participation. Rejoining requires a new tap. Keystone never moves this session to mobile data. To use it while keeping a saved VPN profile, disconnect first and select **Settings → Nearby participants → Done**. Clear **Nearby participants** to return to the manual VPN fields.

The [foreground participant](LocalParticipant.kt) accepts one usable IPv4 address in a subnet wholly inside an RFC 1918 block, with a prefix no longer than /30. Android's default network must be Wi-Fi or Ethernet without cellular or VPN transport. The Wi-Fi multicast lock is held for this session only. Discovery also depends on the network permitting multicast and communication between local clients. The emulator checks below target API 35. Later local-network permission changes and physical Wi-Fi behavior need separate testing.

### Verify mutual discovery with a Linux participant

Run [the TAP fixture](emulator_nearby.py) from a regular Linux shell outside `unshare`. Use a clean APK from code 21 or later without a packaged peer, a matching Linux worker, KVM, unprivileged user and network namespaces, `/dev/net/tun`, iproute2, dnsmasq and Python 3.12+. Set `ANDROID_HOME` to an SDK with platform tools, the emulator and the `system-images;android-35;default;x86_64` image. The test creates a fresh guest and starts its own ADB server. No existing AVD or physical device is needed.

```bash
cargo build --locked --release --manifest-path net/Cargo.toml -p keystone-node
python3 net/platforms/android/emulator_nearby.py \
  --apk "$APK" --binary net/target/release/keystone-node \
  --evidence "$WORK/nearby-run-1"
```

The runner creates a private user, network and PID namespace with only loopback and one TAP. The Linux participant has `192.168.77.1/24`. A private DHCP server assigns the Android Wi-Fi address. The namespace has no default route, external bridge or DNS service. The test uses emulator port 5596 and ADB port 5201. A temporary home holds the guest, ADB state and a fresh Linux test identity. Only the test guest and Linux worker participate.

In code 21 one tap starts Android alone. The fixture starts Linux, stops it, then starts it again with the same test identity. Android must show zero, one, zero and one direct neighbor without another tap. After Disconnect the Linux count must return to zero. Two follow-up cycles require two fresh Linux reports of one neighbor and an Android screen confirming that neighbor. The first cycle uses **Disconnect**. The second uses Home and checks that Linux has returned to zero before reopening the app. A last code 21 trial switches only the test app to Russian. The Android screen must show zero, one and zero direct neighbors with one press of **Подключиться**. The Linux peer must report the connection twice. The runner checks for guest VPN routes at the boundaries and VPN dial events in the Android log. The result covers the local participant relationship. It does not measure continuous packet delivery, VPN access or interoperability on physical Wi-Fi.

Use a new evidence directory for each attempt. Keep the emulator, DHCP and worker logs private. Only a successful run writes the aggregate `summary.json`. The default backend passes the TAP to netsim. If that emulator backend does not provide a lease, retain the failed attempt and repeat separately with `--tap-backend virtio` to use the emulator's direct Wi-Fi TAP option. The usual loopback peer test relies on the emulator's translated host alias and runs in a separate guest.

### Set up internet access

1. Select **Settings → Copy public NodeId**. Send this public identifier to a trusted exit operator. The operator must authorize this device and assign its tunnel addresses.
2. Select **Enter setup code**. Paste the operator's code and choose **Review**, or choose **Open local .txt file…**. Keystone never reads the clipboard automatically. With nearby mode off and empty settings, **Connect** on the main screen opens the same form.
3. Compare the full exit ID with the operator through a separate trusted channel. Check the TLS contact, both tunnel addresses and DNS. The code alone cannot establish trust. Cancel if any value is unexpected.
4. Confirm **Use internet exit** and then Android's VPN prompt. The exit operator can read unencrypted traffic. **Authenticated internet exit** confirms the selected exit. The separate external reply indicator reports whether traffic has received an outside response.

Use one ASCII line in a local plain-text file. The file may end with LF or CRLF. Spaces, blank lines, byte order marks and multiple codes are rejected. The system picker grants access to the selected document. Keystone does not request storage permission, retain the URI or keep a copy of the file. The original file remains in your storage. Both input methods require approval before saving or connecting. A file for the main app cannot enroll Preview.

To check the file path on a fresh private emulator use `emulator_internet.py --check-setup-document` with the usual exit fixture arguments. It uses DocumentsUI to select test documents with a wrong device ID, multiple lines and a correct code. It requires cancellation to leave the initial profile and routing unchanged before proceeding to a fresh approval.

The direct TLS exit code has eight ASCII fields and a 320-byte limit. Pasted codes allow surrounding whitespace.

```text
KNP1|client_id|exit_id|host|port|ipv4|ipv6|dns
```

Both IDs are 64 lowercase hexadecimal digits. The first must match this device and the second must differ. Use numeric addresses without brackets or zone identifiers. The assigned IPv4 and IPv6 addresses belong to the client. Supply one DNS address distinct from both. The decimal port is 1–65535 with no leading zero. The [profile parser](VpnProfile.kt) rejects loopback, unspecified, multicast, link-local and IPv4-mapped literals in setup codes. A rejected or cancelled review preserves the existing profile. Manual entry remains available for an independently pinned relay or a second DNS server.

#### Prepare a setup file on Linux

An operator who has already authorized the client can use the [offline writer](../linux/connection_code.py). Run from the repository root with public IDs and addresses from the approved assignment. Both the TLS host and the DNS resolver must differ from the client addresses. Limited broadcast addresses are rejected.

```sh
python3 -IB net/platforms/linux/connection_code.py \
  --client "$CLIENT_ID" --exit "$EXIT_ID" --host "$TLS_IP" --port "$TLS_PORT" \
  --v4 "$CLIENT_IPV4" --v6 "$CLIENT_IPV6" --dns "$RESOLVER_IP" \
  --output "$PRIVATE_DIR/keystone.txt"
```

The private directory must exist and support hard links. The writer creates a new mode-0600 file without printing the code. Existing files and symlinks are preserved. Transfer the document privately to the intended device, then verify the exit separately. Generating the file neither enrolls a client nor opens a network listener.

## VPN profiles

### Revoke a previously approved internet exit

On code 56 or later, stop the session and choose **Settings → Revoke exit approval**. Check the full NodeId and TLS contact for the saved exit. They can differ from an unsaved form. **Cancel** leaves approval in place. **Revoke** clears approval and automatic resume. Keystone must obtain fresh approval before manually connecting or resuming this exit, including under Always-on. Android may keep blocking connections. Keep system protection enabled and pause sensitive traffic while the VPN is stopped.

The device key, connection fields, named profiles and backup contacts stay on the device. Removing a named profile deletes only that copy. If Android cannot save the revocation, the old approval could return after a restart. Check available storage before trying again.

For a disposable test guest, the language scenario adds `--check-exit-approval` after the profile check. It cancels once, confirms revocation, opens a new app process and compares the public identity with the original. Connect must then show the full exit review, including the original assigned addresses and DNS list. The test cancels that review and requires both tunnel routes to stay absent. The summary contains only the four stage names. This check is separate from Android's system action to forget a VPN.

### Routing scope

Android offers two explicit profiles. **Personal peer** routes TCP and UDP to `192.0.2.2/32` and `2001:db8:1::2/128`; other destinations and system DNS use ordinary Android routing. **Internet through a chosen exit** installs both default routes and supplied numeric DNS resolvers. It requires the public NodeId of the selected exit, an optional independently pinned relay and TLS/TCP numeric contact, and one IPv4 and one IPv6 address assigned to this client by the exit. The exit operator must authorize the client's public NodeId and those exact addresses. The user confirms trust in the exit before Android's own VPN consent. The internet exit sees application traffic after KNP decryption. TCP and UDP, including DNS and application TLS or encrypted DNS, can traverse it. Unsupported IP protocols, IPv4 options and fragments outside the supported packet profile are dropped. The inner TUN MTU is 1280.

The foreground service creates a single nonblocking TUN. JNI moves packets between that descriptor and an authenticated KNP session. Each underlay TCP socket is explicitly exempted by `VpnService.protect(fd)` and bound to the selected physical Android `Network` before connecting. The exemption applies to each KNP socket individually. The TLS neighbor and the final encrypted session both authenticate the configured identities. The endpoint must be numeric, so tunnel bootstrap needs no system DNS. Network changes retire the old link and rediscover the pinned exit. Failed path preparation keeps the installed full routes and drops application packets. [Android VPN guide](https://developer.android.com/develop/connectivity/vpn) · [Android network binding](https://developer.android.com/reference/android/net/Network#bindSocket(java.io.FileDescriptor))

Choose **Android VPN settings → Keystone → Always-on VPN → Block connections without VPN** to request system blocking while the service is stopped. Android alone handles connections and DNS then. See the DNS limitation above. These options require a separate user action in Android Settings. Use a saved Internet profile when enabling Always-on. Resume after reboot requires access to the profile and device key after unlock. The service retains the TUN descriptor on a native pump error, so an unavailable authenticated route still blocks internet traffic while the service lives. Without Android lockdown a killed or revoked service can lose its routes and Android can resume normal routing. The Disconnect button removes the tunnel when Android Always-on is off. Disable Always-on in Settings before an intentional disconnect. Android manages system exceptions and revocation. [Android Always-on VPN](https://developer.android.com/develop/connectivity/vpn#always-on)

The app generates a device seed with the platform CSPRNG. Android Keystore generates the local AES-GCM wrapping key. The encrypted seed lives in an atomic file in the app's no-backup directory. Uninstalling the app discards its identity. The UI shows the public NodeId for pairing, recovery state, peer probe p50/p95, policy, and daily KNP counters. `NetworkCapabilities`, Data Saver, charge and thermal readings feed the policy engine. The client never enables relay or exit. A Wi-Fi hotspot with no cost signal remains indistinguishable from ordinary Wi-Fi. Normal and Low Latency inherit the chosen underlay’s metered status. Selecting Economy explicitly marks the VPN as metered. [Builder meteredness contract](https://developer.android.com/reference/android/net/VpnService.Builder#setMetered(boolean))

## Build

After [setting up the build tools](#prepare-android-tools-on-linux) with `--build`, the activation file sets the three variables below. Skip the manual exports in that case.

On Linux x86-64 install Python 3.11+, Android platform 35, build-tools 35.0.0, NDK r28c, a JDK, Gradle 8.13 (used for its bundled Kotlin 2.0.21 compiler), Rust and the `zip` utility. The script uses the two Android Rust targets. Set these environment variables to the local tool directories.

```bash
export ANDROID_HOME=/path/to/android-sdk
export ANDROID_NDK_HOME="$ANDROID_HOME/ndk/28.2.13676358"
export KOTLIN_LIB=/path/to/gradle-8.13/lib
rustup target add aarch64-linux-android x86_64-linux-android
./net/platforms/android/build.sh /tmp/keystone-peer-debug.apk
```

The Android JNI crate and its local Rust dependencies share [one lockfile](../../Cargo.lock). The portable session tests run on desktop hosts. The TUN and JNI bridge builds on Android and Linux. The build pins the Rust dependencies, compiles Kotlin against the SDK, adds DEX and two JNI libraries to an aligned APK, generates a temporary development key and checks the APK signature. That key is unique to the build. Signed APK hashes therefore vary. Use a fresh test Android profile when running independently signed builds. Release signing, store distribution, hardware-backed key attestation and mobile energy validation are pending.

### Recheck a locally signed build

Use the same source revision, locked dependencies, Rust 1.99.1, JDK, Android tools, Kotlin libraries, build flags, package variant and optional peer file on both builds. For an exact signed comparison, use the same persistent RSA test key and alias on the same trusted builder. Never copy a private key to a second machine to reproduce a build.

```bash
python3 -IB net/platforms/android/test_native_build.py "$FIRST_APK" "$SECOND_APK"
cmp "$FIRST_APK" "$SECOND_APK"
```

The first command checks archive dates, Unix metadata, common local paths in both native libraries and the compiled Android backup rules with AAPT2 from `$ANDROID_HOME/build-tools/35.0.0`. Run the checker from the revision that produced the APK. The second command compares all signed bytes. The build uses a fixed ZIP order and timestamps and maps Rust paths to project-relative paths or public dependency names. Target-specific Cargo flags can override the path mappings. If the local path check fails, keep any required security flags and pass them in `CARGO_ENCODED_RUSTFLAGS` or `RUSTFLAGS` so the build can append its mappings.

Independent signing keys change the signed bytes. On a different machine, verify each APK against its own trusted digest and certificate first. Then compare the extracted `AndroidManifest.xml`, `resources.arsc`, every compiled entry under `res/`, `classes.dex`, both `lib/*/libkeystone_android.so` entries and any packaged peer asset for the same variant. Verify the signing key independently even if the payloads match.

After a successful full Android check on a push to `main`, CI keeps the compiled main UI for two days in `keystone-android-ui-<commit>`. The [exporter](ui_payload.py) rechecks the tested APK digest. Its 11 files include the manifest, resource table, bytecode, adaptive and monochrome launcher resources, backup policy and language configuration. It refuses configured builds, missing resources or a pre-existing output directory. The archive excludes native libraries and signing material. It cannot be installed on a phone.

### Optional packaged personal peer

Only accept a preconfigured APK from a trusted distributor. Verify its signing certificate independently. The operator can supply one public contact before signing using Python 3 and the normal build script.

```bash
printf 'KNPPEER1|%s|%s|%s\n' "$PEER_ID" "$NUMERIC_HOST" "$PORT" > "$WORK/peer.txt"
KEYSTONE_ANDROID_BOOTSTRAP_FILE="$WORK/peer.txt" \
  ./net/platforms/android/build.sh "$WORK/peer-debug.apk"
```

The file contains one ASCII line with an optional final LF. Its ID, host and port use the setup code rules above. Both the builder and the installed app validate the public contact in `assets/keystone-peer.txt`. A new profile shows the address and personal scope before connection. **Settings** shows the pinned peer ID. The operator still needs to allow this device's public ID. **Connect** requests Android VPN consent and contacts only the configured peer. A packaged contact cannot start an internet exit, replace a saved profile or silently repair an edited field. An ordinary build omits the asset.

To check a packaged peer on a separate fresh guest, use a persistent test peer with the declared identity and address. Verify its public pin and the TLS address on screen. Copy the guest's public ID to the operator for authorization. Choose **Done → Connect** and approve Android's prompt. Check the authenticated route and fresh TCP and UDP echoes to both assigned peer addresses using the same peer fixture as below. After disconnect and app restart, confirm that one tap connects with the saved profile. A same-signer upgrade over a different configured peer must retain that earlier contact.

For an automated first connection, run the [packaged peer check](emulator_packaged_peer.py) inside the same isolated emulator lab. Build the disposable APK for the test peer's public ID, host `10.0.2.2` and that peer's port. Start with a fresh English API 35 guest. The fixture verifies the installed APK, reads the device ID to admit it on the test peer, taps Connect once, accepts the Android permission dialog and checks four echoes and disconnection.

```sh
python3 net/platforms/android/emulator_packaged_peer.py \
  --adb-port "$ADB_PORT" --serial "$SERIAL" --apk "$WORK/peer-debug.apk" \
  --binary "$NODE" --peer-dir "$PEER_STATE" --peer-port "$PORT"
```

## Russian first connection and Android themes

Code 17 matches the status bar icons to the page and increases contrast for the heading and state. [Both themes](../../../docs/network-protocol/evidence/radio-and-locale-stage-eight.json) were checked at 720 × 1280 on separate fresh API 35 x86_64 emulators. The test applies Russian to Keystone only, checks that the button stays below the scroll area and compares IPv4 and IPv6 routes at six points. It checks Disconnect and Home independently. A [separate TAP run](../../../docs/network-protocol/evidence/nearby-android-v17-stage-eight.json) checks two actual Linux connections. At 130% and 150% font scale in light mode, the Russian text remained visible. During search, the gap above the button measured 135 and 86 pixels respectively. The two large-text runs added bounds logging and a screenshot during search to the same test. Physical devices and theme changes during a connection still need testing.

For each theme use a new disposable emulator in the isolated lab. Export `KNP_OUTER_NETNS="$(readlink /proc/self/ns/net)"` before entering the network namespace. Set `NIGHT` to `no` for light or `yes` for dark. For code 35 and newer, the test verifies the secure activity window and the visible control bounds. Android blocks app screenshots. For a historical build through code 34, `--layout-shot "$WORK/$NIGHT.png"` also records the initial and search views on a fresh guest. To repeat the large-text checks, set FONT_SCALE to 1.3 or 1.5 in a fresh light-mode guest.

```sh
adb -P "$ADB_PORT" -s "$SERIAL" shell cmd uimode night "$NIGHT"
adb -P "$ADB_PORT" -s "$SERIAL" shell settings put system font_scale "${FONT_SCALE:-1.0}"
sleep 7
adb -P "$ADB_PORT" -s "$SERIAL" shell cmd uimode night
python3 net/platforms/android/emulator_russian.py \
  --adb-port "$ADB_PORT" --serial "$SERIAL" --apk "$APK"
```

### Code 17 network checks

The [same-signer upgrade and two exit tests](../../../docs/network-protocol/evidence/android-v17-stage-eight.json) retained the public ID and pinned peer through reboot, exercised setup and signed backup, and checked offline startup with lockdown. On return from cellular to Wi-Fi the original TCP connection ended after 14 replies. A new one worked in 5.27 seconds. See [handover](../../../docs/network-protocol/android-handover-stage-eight.md) and [idle traffic](../../../docs/network-protocol/android-idle-stage-eight.md).

## Stage eight · tests on codes 15 and 16

Code 16 balances which end of each local connection initiates. An [Android 15 emulator joined the Linux worker twice](../../../docs/network-protocol/evidence/nearby-android-v16-stage-eight.json). Disconnect and Home each cleared the connection. Android uses only the local discovery mode. The optional routed link requires two Linux endpoints. An update from 15 to 16 retained the ID, peer pin and TLS address. Both IP families worked before and after the update and after a reboot with manual reconnection.

[The previous code 15 checks](../../../docs/network-protocol/evidence/android-v15-stage-eight.json) covered setup code validation, signed invitations, backup selection and revocation. A fresh TCP connection worked after returning to Wi-Fi while a previously open socket closed. These emulator results leave physical Android acceptance open.

## Stage eight · 0.1.13-alpha-test (14)

The [code 13 to 14 upgrade](../../../docs/network-protocol/evidence/android-v14-stage-eight.json) retained the device ID, peer pin and contact through reboot. Four exit suites passed on Android 15 x86_64. The ordinary socket closed on return to Wi-Fi after 14 replies. A new one worked in 5.28 seconds. See also the [separate comparison with a VPN-bound socket](../../../docs/network-protocol/android-handover-stage-eight.md) on code 13.

The [updated gateway](../../../docs/network-protocol/android-capacity-stage-eight.md) can retire an answered single-request DNS tuple under pressure. Repeat the early relay check with an updated gateway even when using a previous APK. The app alone cannot change a remote gateway's admission behavior. Use the [test phone guide](../../../docs/network-protocol/phone-stage-eight.ru.md) to check the APK and signing certificate before installation. Physical device and battery results remain outstanding.

A [separate personal peer run](../../../docs/network-protocol/evidence/android-cost-v14-stage-eight.json) checked signed invitation review, diagnostics export and all 28 dual-stack TCP and UDP echoes. The billing override disconnected the test Wi-Fi. Economy took effect after reselecting it and establishing a new authenticated path. Cellular also selected Economy, with Normal restored on unmetered Wi-Fi. These observations cover the Android emulator only.

The [automated screen-off trial](../../../docs/network-protocol/android-idle-stage-eight.md#automated-comparison-on-code-14) uses `--compare-idle OUTPUT.json` on a fresh isolated AVD. It measures the three modes and checks application traffic after waking. The counters measure packets and bytes on the peer path. Battery and carrier billing require separate device measurements.

## Stage eight · 0.1.12-alpha-test (13)

Only the foreground Activity can enroll a clean installation. The VPN service opens an existing identity. If the file is absent but a Keystore alias, interrupted identity write, byte ledger or saved profile remains, the app stops enrollment. It also refuses an unreadable or damaged identity. Keep the application and its data. Restoration requires the original encrypted file and its matching key in Android Keystore. There is no recovery guarantee for a lost key. A fresh enrollment reads back its committed identity before displaying a NodeId.

The [isolated identity test](identity-test/README.md) runs in a separate package. Two independent AOSP 35 guests verified refusal and recovery. The [12 to 13 update](../../../docs/network-protocol/evidence/android-v13-stage-eight.json) retained the public ID and peer settings across an in-place install and reboot. A separate emulator exercised four full-exit suites and the lockdown controls. An existing application socket closed on return to Wi-Fi. Physical devices, the original stage-seven signer and battery use remain unverified. For the upgrade test, run the peer runner below on a fresh isolated AVD with `--upgrade-from "$CODE12_APK" --check-reboot` and both APKs signed by the same test key.

## Stage eight · 0.1.11-alpha-test (12)

With more than one approved contact for the same internet exit, the client can switch when the first relay still responds but loses its route to the exit. A three-second check counts consecutive observations without an active exit. Recovery during the first two checks clears the counter. On the third inactive check the client retires the neighbor and uses its existing retry delay and socket protection for the next approved contact. A sole contact keeps its repair path. Failure detection and authentication add time to this interval. Both VPN routes stay installed during recovery. The [live-relay comparison](../../../docs/network-protocol/android-relay-stage-eight.md) records two early timeouts and the first fresh TCP echo at 16.10 seconds on this emulator. Three separate full checks started immediately after recovery timed out on IPv6 HTTPS. An authenticated path can still fail an application request.

The [separate mobile regression](../../../docs/network-protocol/evidence/android-v12-stage-eight.json) covered a personal invitation and 28 fresh dual-stack echoes. Four full-exit suites included gateway restart, Always-on, force-stop, offline reboot, Wi-Fi restoration and later permission revocation. An ordinary TCP socket survived both moves to virtual cellular but closed after 14 verified replies on return to Wi-Fi. Fresh TCP succeeded in 5.35 seconds. Application-level reconnection can be necessary. The [Russian device guide](../../../docs/network-protocol/phone-stage-eight.ru.md) covers the test certificate and the earlier signing boundary.

To reproduce the radio and lockdown checks, use separate fresh AVDs in the [isolated lab](#full-internet-acceptance). Add `--check-first-invitation --check-metered-wifi --cost-settle-seconds 35 --check-reboot --check-emulated-cellular --check-sleep --check-diagnostics` to the personal peer runner. Add `--check-backup --check-handover --check-lockdown --offline-boot --check-revoke` to the internet runner. The stricter `--expect-cost-generation-stable` run failed when the emulator disconnected its Wi-Fi and reassociated. An independent control without Keystone failed before Android had a default network. Repeating after Wi-Fi association produced two successful TCP echoes but a different default network ID. Persistent authentication across this network replacement remains unverified.

## Pair a first device · 0.1.10-alpha-test (11)

No Keystone account is required. You need a reachable peer operator who can authorize this device. A personal invitation sets up a route to that peer only.

1. On code 20 open **Settings** and clear **Nearby participants**. Select **Copy public NodeId**. Send this device's public identifier to the peer operator through a private channel. Never send a seed or a signing key.
2. Obtain the operator's complete NodeId independently of the signed invitation. Save the invitation on the device. The [operator's invite command](../../crates/keystone-node/src/cli_invite.rs) issues a five-minute file with a numeric TLS address.
3. Leave **Internet through a chosen exit** off. Tap **Import peer invitation**, enter the operator's NodeId and choose the local file. Check both the full identity and the contact address in the review. A mismatch or cancellation leaves the form unchanged.
4. **Use peer** fills the two fields. You can still enter them manually. Tap **Connect** and review Android's VPN prompt. The invitation alone never starts a connection, requests VPN permission, saves a profile or enables an internet exit.
5. Wait for **Authenticated peer route**. Ordinary internet traffic and DNS keep using Android's routes. For an internet exit, obtain separate assignments and review the exit consent described above.

Add `--check-first-invitation` to the [peer smoke test](#reproduce-the-emulator-test) on a fresh isolated emulator. This uses a synthetic peer, Android's document picker and the public ID copied from the device as a deliberately different pin. It checks rejection and cancellation, verifies the reviewed fields and requires no VPN routes or recorded dial before Connect. The existing peer checks then exercise Android consent and fresh TCP and UDP traffic on both IP families. Use a separate run without the flag to check manual entry.

For code 10 → 11, use the [upgrade fixture](emulator_upgrade.py) with the actual prior APK, a different-signer control and the higher code signed by the same test key as the prior APK. To check a populated profile, run the peer smoke test on another fresh guest with `--upgrade-from "$PRIOR_APK" --apk "$NEW_APK"`. It enters the peer manually on the prior version, disconnects, updates in place, checks the device identity and both saved fields, then reconnects. Keep the signer and test handoff outside the checkout. The Stage Eight test certificate cannot update the Stage Seven installation.

## Stage eight · 0.1.9-alpha-test (10)

**Keep the installed app and its private data if the old signer is unavailable.** A new signing key cannot upgrade the [stage-seven APK](../../../docs/network-protocol/phone-stage-seven.ru.md). The app's device identity and the APK signing key serve different purposes. A newly signed test build is only suitable for a separate, clean test device with no existing Keystone installation.

For an in-place update, first verify the installed package name, version and certificate against an independent trusted record. Keep the original signing key and password file outside the checkout. Use the same key with the three private build settings described [below](#android-alpha-test-client) and set `KEYSTONE_ANDROID_EXPECTED_SIGNER_SHA256` to the earlier certificate's 64 hexadecimal digits. The build verifies the signed and aligned APK, then refuses to copy it to the output path on a mismatch. The certificate hash is distinct from the APK file hash. Only install a higher version with the expected signer. Check that the NodeId and saved profiles survive the update. Never uninstall or clear storage to resolve a signer mismatch.

During an authenticated personal peer session, a cost change now revises the pending probe deadline without restarting the socket or opening a new one. Economy waits 120 seconds between completed checks, Normal waits 20 seconds and Low Latency waits 10 seconds on eligible links. When a shorter deadline has already passed, one check is due immediately. The next interval starts when it finishes. Android network changes can still cancel a stale dial. The separate internet exit health check retains its three-second interval. The phone remains a participant with no relay or exit role.

Run `cargo test --locked --manifest-path net/platforms/android/native/Cargo.toml` on Linux for deterministic timer and binding checks. Use the disposable [upgrade fixture](emulator_upgrade.py) to compare a locally re-signed code 9 baseline, a foreign code 10 build and a code 10 build signed by the same test key as the baseline. This verifies the test signer only. Physical radio changes, standby drain and in-place updates on an owner's phone still require device evidence.

## Reproduce the emulator test

Before starting a guest, run `bash net/platforms/android/probe/check_download.sh` from the repository root with JDK 17 and OpenSSL. The workflow runs this check on loopback. A fresh JVM uses an ephemeral test certificate with normal hostname verification. The command tests a correct 2 MiB file, an HTTP error, a short response, an oversized response, a wrong SHA-256 and three stalled reads. It takes about a minute. It leaves the system trust store unchanged.

If a guest suite fails, `https-v4` or `https-v6` can include a more specific stage. `open` covers connection and response setup. `first` means the probe obtained a stream but did not read a byte. `body` means a partial response. `eof` means the expected bytes arrived but the transfer did not end cleanly. `length`, `digest` and `close` cover the final checks and stream closure. None of these failures earns a completed suite. The loopback test checks classification only. It does not measure Android or VPN performance.

For code 20 run the two commands below in separate disposable English API 35 guests, each in the [isolated lab](#full-internet-acceptance) without host default routes. Use the ordinary APK without a packaged peer. Set `AVD`, `ADB_PORT`, `APK`, `WORKER` and a fresh `EVIDENCE` directory for the corresponding guest. For the first command, keep the guest on AndroidWifi with a private IPv4 address and no other default transport.

```bash
python3 net/platforms/android/emulator_smoke.py \
  --serial "$AVD" --adb-port "$ADB_PORT" --apk "$APK" --binary "$WORKER" \
  --check-nearby --check-first-invitation

python3 net/platforms/android/emulator_internet.py \
  --serial "$AVD" --adb-port "$ADB_PORT" --apk "$APK" --binary "$WORKER" \
  --check-setup-code --evidence "$EVIDENCE"
```

The nearby check looks for an active search or positive count with no VPN routes or VPN dial. It stops the session via **Disconnect** and again via Home, then pairs a personal peer. It does not require a second nearby participant. The exit check rejects wrong-device and malformed codes, verifies the full ID, endpoint and DNS before approval, cancels once, then exercises the regular internet suite. Run `--check-backup` on a separate guest to exercise manual configuration with a signed alternative.

Start a fresh English AOSP Android 15/API 35 x86_64 emulator on Linux that has `/dev/net/tun`, unprivileged user/network namespaces, Python 3.12+, `ip` and `adb`. Select the emulator's own ADB serial. The optional reboot check restarts only the specified emulator with its peer tunnel active. The optional sleep and cellular checks put the guest screen to sleep briefly and switch off its Wi-Fi, then restore it. They require a configured virtual cellular underlay connected to the same host. The optional metered check expects the AOSP default unmodified `AndroidWifi`. It temporarily disables guest cellular data for the Wi-Fi cost measurement and restores the original setting afterward. This keeps radio handover independent of the cost-only check. On a guest that has left the isolated SSID, the runner explicitly selects it again. Use `--cost-settle-seconds 35 --expect-cost-generation-stable` to check that the authenticated connection survives an in-place cost change after association settles. The test operates on that emulator's VPN consent UI, changes its Wi-Fi billing override temporarily, and leaves the APK installed.

```bash
cargo build --locked --manifest-path net/Cargo.toml -p keystone-node
python3 net/platforms/android/emulator_smoke.py \
    --serial emulator-5554 --binary net/target/debug/keystone-node \
    --apk /tmp/keystone-peer-debug.apk --check-metered-wifi --check-reboot --check-sleep --check-emulated-cellular
```

Use a compact portrait emulator display (for example 720×1280) where the exit profile needs scrolling. The peer smoke test reads both VPN profile scope disclosures, scrolls the exit form and verifies that the connection control stays fixed. It checks empty-profile validation through Connect, button availability before and after authentication, and Disconnect through guest route removal. If a soft keyboard opens during entry, the test also checks that the action moves above it. For code 35 and newer the initial layout check requires the secure window flag. Only earlier builds accept `--layout-shot` with an unused output path. The helper creates a TUN and a TCP/UDP fixture in a new Linux network namespace. The unprivileged peer process receives the descriptor via a Unix socket and listens for pinned TLS/TCP on host loopback. The emulator accesses that listener through its built-in host alias `10.0.2.2`. Android's `nc` exercises both IP families. The test removes the guest routes through the Disconnect action, kills and restarts the app, checks the same NodeId and repeats the exchanges. The host's main route table is untouched.

To use the app interactively with this fixture, install the APK in an emulator, open **Settings**, clear **Nearby participants** and copy the public NodeId to the helper. Enter the resulting Linux NodeId and the host alias with the printed TLS port in the app. A new helper invocation generates a new Linux identity. For a persistent host identity, use the `keystone-node peer` subcommand with a protected state directory and a preconfigured TUN descriptor.

```bash
python3 net/platforms/android/emulator_peer.py \
    --binary net/target/debug/keystone-node --device-id ANDROID_NODE_ID
```

## Earlier peer-mode evidence on 2026-12-01

On a Linux x86-64 KVM host, the AOSP Android 15/API 35 x86_64 image accepted the signed APK and displayed the OS consent dialog. On its 720×1280 portrait display the pre-connect screen showed both assigned peer addresses, the system DNS behavior, labeled pairing fields and both action buttons above the navigation bar. TCP and UDP sockets reached the isolated Linux peer over both assigned address families. Changing the same AndroidWifi profile to metered selected Economy in the client. A fresh TCP connection and subsequent TCP/UDP exchanges reached the same pinned peer. After force-stop the app reopened with the same NodeId. Rebooting the emulator preserved the identity and peer settings, started with the tunnel stopped and allowed a fresh manual connection. Each manual Disconnect removed the guest TUN routes. After three seconds of guest screen sleep the client delivered fresh TCP and UDP requests for IPv4 and IPv6. Disabling Wi-Fi made Android select its virtual cellular underlay and the core enter Economy. Re-enabling Wi-Fi restored Normal. Each transition supported new requests without manual reconnect. This test exercises new transactions after the transition. Continuity of an arbitrary already open TCP flow across radio types remains unverified.

## Full internet acceptance

To investigate TCP latency separately from the Android emulator, run the
[Linux JVM comparison](latency-test/README.md) with the same Java probe.
It reports both families, HTTPS body windows and gateway TUN drops.
Only the actual Android guest exercises the VPN service and mobile network selection.

Use a fresh AOSP API 35 x86_64 emulator and its ADB server inside a dedicated Linux user and network namespace with no default routes. The runner rejects a host namespace with IPv4 or IPv6 default routes. Within that namespace the protected Android socket connects to the private host alias `10.0.2.2`, which relays TCP bytes into a further isolated Linux overlay gateway. The gateway sends application traffic over a single veth pair to an isolated DNS, TCP/UDP echo and TLS service. The local TCP bridge passes encrypted TLS records and holds no KNP keys. The service records the IPv4 or IPv6 gateway address that contacted it.

```bash
cargo build --locked --manifest-path net/Cargo.toml -p keystone-node
# In an isolated shell with a fresh AVD configured in ANDROID_AVD_HOME.
unshare --user --map-root-user --net bash
ip link set lo up
export ANDROID_ADB_SERVER_PORT=5049
adb -P 5049 start-server
"$ANDROID_HOME/emulator/emulator" -avd KNP35 -port 5580 -no-window -no-audio -no-snapshot -no-boot-anim -no-metrics &
adb -P 5049 -s emulator-5580 wait-for-device
# Wait for adb shell getprop sys.boot_completed to print 1.
python3 net/platforms/android/emulator_internet.py \
  --serial emulator-5580 --adb-port 5049 --binary net/target/debug/keystone-node \
  --apk /absolute/path/to/keystone.apk --evidence /absolute/path/to/evidence \
  --check-lockdown --check-revoke
```

The acceptance runner requires the same build tools as the APK build, plus `openssl`, `nft`, iproute2 and Python 3.12+. It builds and installs a separate regular-UID probe application. The probe trusts a generated fixture CA only for two local test names. No certificate changes to the platform's or ordinary apps' stores are required. The probe checks authenticated Chromium WebView HTTPS, a verified 2 MiB file over each family, a TCP exchange repeated over five seconds per family, bidirectional UDP, system DNS and its own two DoH requests. Run `bash net/platforms/android/probe/check_dns.sh` with a JDK and Python on Linux to check the Java decoder against the fixture and altered responses. It also checks denial of direct access with a host-side decoy that is reachable before and after the VPN. The Rust gateway service and the emulated client have no general Internet path.

On 1 December 2026 the full profile carried both families on an AOSP API 35 x86_64 KVM emulator. The gateway fixture's egress source was independently observed as `198.18.12.1` for IPv4 and `2001:db8:12::1` for IPv6. Stopping the gateway left both VPN default routes attached and blocked a regular application's direct connection to an available IPv4 decoy. Restarting it restored fresh traffic. With native Always-on and lockdown, force-stopping the client caused Android to reject the direct socket with `EACCES`. Following guest reboot and unlock, Android restored the VPN automatically and fresh dual-stack application traffic passed after the host-facing network settled. An earlier run reset a held TCP stream during that early post-boot transition. Manual disconnect with Always-on off allowed a fresh connection to the same decoy. In a separate check, Android Settings Forget VPN revoked an active full profile, removed both default routes and restored the decoy. Reconnecting displayed Android consent again.

The same APK passed the basic split-mode consent, TCP/UDP socket, restart identity and route teardown checks. The split mode saw metered Wi-Fi and handled screen wake in one run. A subsequent immediate probe after wake encountered a timeout. The isolated virtual cellular transition did not complete on this build. Continued coverage needs carrier hardware or a stable virtual modem fixture.

On a physical Android test device, repeat standard VPN consent, both destination families, DNS, screen sleep and network handover, system revocation, Always-on/lockdown, boot and measured interface traffic. Carrier switches, Doze, clock/battery and per-vendor VPN behavior need device measurements. The [ARM64 kernel check](arm64-test/README.md) loads the packaged library with Bionic and runs native tests on 4 KiB and 16 KiB pages. It does not exercise Android framework services.

## Stage-three handover fixture

The stage-two signed APK (`5e746657aa3e9b1d0f889f170e7707aabf89467ebe404d586b4f0faf45181215`) was reproduced on emulator 37.3.10 with an AOSP Android 15/API 35 x86_64 image. In a host namespace containing only loopback, the emulator reported that its modem chardev could not resolve the local `::1` socket endpoint. Before installing Keystone, an ordinary guest shell could reach a private host TCP echo on Wi-Fi. Switching off Wi-Fi left Android without a cellular network agent or default network, and the same echo failed independently of the VPN. The original signed APK reproduced the stage-two Wi-Fi-to-cellular failure.

A dummy host link carrying only a non-loopback ULA /128, with no default routes, enabled host address selection for the emulator's local modem socket. The independent guest control and the same historical APK then reached a fixture over virtual cellular. In the repaired namespace Android could still disable the isolated Wi-Fi SSID for autojoin after Internet validation failed. Explicitly selecting the fixture SSID restored the Wi-Fi network. Both changes apply to the disposable test environment. The client does not alter Wi-Fi association or the system's validation policy. [Emulator host alias and address space](https://developer.android.com/studio/run/emulator-networking-address)

Stage three binds each protected socket to an observed Android network generation. The generation changes when the selected network or its compatible address and route set changes. The worker cancels an older dial or handshake before using a new generation. Cost-only updates feed the separate policy observer without changing the generation. Native socket attempts have at least two seconds between starts across all generations, plus same-network exponential backoff from two seconds to 120 seconds. Activity and notification reads use cached presentation state. The UI distinguishes a verified KNP exit from passively observed external replies. Logcat records fixed handover stages, a transient generation and coarse costs. It records no addresses, NodeIds, resolvers or packet contents. [Android connectivity callbacks](https://developer.android.com/develop/connectivity/network-ops/reading-network-state) · [VPN underlay binding](https://developer.android.com/reference/android/net/VpnService#setUnderlyingNetworks(android.net.Network%5B%5D))

Inside the isolated emulator host namespace, add the dummy link **before** launching the emulator for the positive modem case. Repeat without it on a separate fresh AVD for the negative modem control. Neither fixture should have IPv4 or IPv6 default routes. A fixture Wi-Fi reconnection uses the disposable guest's `AndroidWifi` SSID explicitly.

```bash
ip link set lo up
ip link add modem-fixture type dummy
ip link set modem-fixture up
ip -6 addr add fd73:1::1/128 dev modem-fixture nodad
getent ahosts ::1
# Start the private ADB server and a fresh AVD as above, then wait for boot.
python3 net/platforms/android/emulator_handover.py \
  --serial emulator-5580 --adb-port 5049 --expect-cellular reachable
python3 net/platforms/android/emulator_internet.py \
  --serial emulator-5580 --adb-port 5049 --binary net/target/debug/keystone-node \
  --apk /absolute/path/to/Keystone-handover-debug.apk \
  --evidence /absolute/path/to/evidence --check-handover --check-lockdown --check-revoke
```

The acceptance runner starts with both VPN defaults and an unavailable exit, then restores it. A regular UID transfers data on a socket opened before each radio switch and tests a distinct fresh socket afterward. The runner also removes both radios, repeats handover while the screen is asleep, and watches a host-side decoy with a positive direct-TCP control before opening the VPN. The Android leak observer is specific to the reachable IPv4 TCP decoy. Dual-stack and DNS delivery through the full VPN are independently exercised, with traffic observations at the exit. It makes no claim about an unobserved physical interface. This APK predates the later Linux hourly key-age refinement.

### Observed on the exact stage-three APK

`org.keystone.net` version `0.1.1-lab`, code 2, local test package, SHA-256 `f4ffbc054675267292d039cf656868a5f29cc94f7b2392690eba2f46c2416181`. Build Tools 35.0.0 packaged the two Rust native libraries for arm64-v8a and x86_64. The temporary RSA-2048 test key uses APK Signature Scheme v3. x86_64 ran on the AOSP Android 15/API 35 emulator build AE3A.240806.019. arm64 runtime and production signing are open.

| Virtual transition with an active data transfer | Pinned path verified after trigger | Fresh TCP | Original test socket |
| --- | ---: | ---: | --- |
| Wi-Fi to cellular, screen awake | 0.84 s | 0.93 s | Finished 96 verified 8 KiB echoes on the original connection |
| Cellular to Wi-Fi, screen awake | 5.14 s | 5.25 s | Closed after 15 verified echoes |
| Repeat Wi-Fi to cellular, screen asleep | 0.89 s while asleep | 1.06 s, sampled after wake | Finished 96 verified echoes on the original connection |
| Disable both virtual radios, then restore Wi-Fi | Both defaults retained while offline | Failed offline; fresh echo after 5.48 s once Wi-Fi restoration was triggered | This phase tested a separate fresh connection |

The full-run regular UID passed native TCP and UDP over both inner families, system DNS, own DoH, two verified 2 MiB HTTPS downloads, and Chromium WebView. A separate reachable IPv4 TCP decoy was observed before activation and after intentional disconnect. It received no direct connection before exit authentication, during handovers, during either outage, or after a lockdown force-stop. Android denied the latter attempt with `EACCES`. Always-on restored the selected exit after reboot. System Forget removed both defaults and required fresh consent. These are isolated emulator measurements and each timing includes the fixture command and polling resolution.

Android's Wi-Fi metering test kept the fixture SSID but Android itself recreated the network. A separate control with Keystone uninstalled changed active Android network ID 109 to 110 and recovered direct TCP on the same SSID. On the exact APK, the app selected Economy and fresh TCP/UDP on both tunnel families recovered after the OS replacement. The diagnostic run therefore does not establish that the original socket can survive this metering operation. When Android keeps the same binding and only updates cost metadata, the adapter's policy path can change without cancelling the own socket. The optional `--expect-cost-generation-stable` check intentionally requires that narrower precondition. To reproduce the independent no-VPN control on a disposable Wi-Fi emulator, add `--check-wifi-billing-override` to the direct-control command above. Wi-Fi metering and virtual cellular results do not measure carrier billing.

### Physical acceptance

No authorized physical Android device was present for this stage. On a dedicated test device, record `adb shell getprop ro.product.model`, `ro.build.version.release`, `ro.build.version.sdk`, the target APK digest, and the actual Wi-Fi and cellular network availability. Install the matching locally signed package on a fresh test profile. The package uses a temporary test signer and may conflict with an installed build signed by a different key. Use the exit's numeric address and pin, assigned inner IPv4/IPv6, and the test resolver. The exit and its approved test hosts must be reachable over both tested physical networks.

Use an ordinary separate UID for transfers. Record a successful long TCP upload or echo before each transition, then separately measure old-stream continuity and fresh TCP/UDP/DNS/HTTPS recovery. Repeat while locking the screen, after an idle period, with Android Battery Saver, and while changing the Wi-Fi metered setting without changing the SSID. Capture externally at the controlled service and underlying router where feasible. Include a positive direct-packet control, then test lockdown, force-stop, reboot and system revocation. Keep addresses, packet contents and identities out of exported logs. Verify a fresh system consent dialog after revocation. Record whether each network supplies IPv4 and IPv6, the intended scope, interruptions, and the duration. Billing, physical handover, background policies and the device's energy require those measurements.

## Android Alpha test client

Version 0.1.8-alpha-test (9) keeps Connect and Disconnect in a fixed row above the navigation bar and visible soft keyboard. The profile settings scroll above these actions. The live VPN state appears at the top and announces changes to accessibility services. The device identity remains in Android Keystore-protected storage. Enter the independently obtained destination NodeId and choose peer or internet scope. For an exit, enter the assigned tunnel addresses and resolvers. The selected exit and DNS scope require explicit approval. Subsequent connections with the same profile use the Connect button. Revoking the VPN in Android Settings requires fresh VPN consent. Up to eight named profiles and three approved alternate contacts per destination are stored in the application's private preferences. Save or load a profile while disconnected. Personal peer mode only dials the pinned personal peer. Exit mode can rotate among approved neighbors while checking the same pinned exit.

In **Manage backup contacts**, select the destination, enter the contact’s independently obtained full NodeId and open a signed JSON invitation in Android’s file picker. Review the verified pin and socket, then set the contact as the primary or add it as a backup. Removing a saved contact prevents new dials to it after reconnecting with the revised profile. A verified invitation authorizes storage of the approved socket. TLS and KNP authenticate the pin again on every dial. An unreachable primary advances to the next approved contact on the same bound underlay, with one active attempt, a minimum two-second dial spacing and bounded retry backoff. An operator can issue a five-minute invitation for an explicitly supplied NAT-mapped or local TLS address.

```sh
keystone-node invite --state-dir /private/owner/node --tls-endpoint 192.0.2.10:4433 --output peer-invite.json
```

Normal, Economy and Low Latency control the engine’s existing policies. Metered or unknown networks constrain the effective mode. The Android app currently operates as a client. It never uses an invitation to enable its relay or exit role.

For repeated device updates, supply an owner-controlled PKCS#12 keystore (same key and store password), signing alias and owner-readable password file through `KEYSTONE_ANDROID_KEYSTORE`, `KEYSTONE_ANDROID_KEY_ALIAS` and `KEYSTONE_ANDROID_STORE_PASS_FILE` when running `build.sh`. Keep them outside the checkout. Verify the SHA-256 signer certificate with `apksigner verify --print-certs` before using `adb install -r` with the same package and a higher version code. The default local build generates a temporary test signer for that one invocation. Android cannot install a differently signed APK over existing data. Uninstalling deletes the device identity. A public release and production signing/recovery policy remain separate.

### Voluntary relay on a phone

The Android JNI worker opens authenticated contacts as `SocketClass::Own`. Its participant configuration binds its listeners to loopback. The service supplies network cost, charging and thermal state to the core and currently passes a constant false for the foreground application load signal. Enabling phone transit would require explicit relay consent, a separately bound transit socket, revocation when the approved network changes and a device measurement of competing application load and battery. The client exposes its own traffic and overhead counters. [JNI worker](native/src/lib.rs) · [Android underlay state](KeystoneVpnService.kt)

The shared policy was exercised on Linux using the exact Rust tree in the Alpha. A consenting relay carried foreign application bytes on unmetered Wi-Fi before and after the cost change. Both the metered Wi-Fi and cellular cases delivered 266,240 own application bytes each, with zero observed foreign egress bytes and zero charged transit bytes. The socket observer ran in a disposable Linux network namespace. The Android emulator separately showed Economy on metered Wi-Fi and continued delivering peer traffic. [Separate measurements](../../../docs/network-protocol/evidence/clients-1c14897-stage-six.json) · [Policy test runner](../linux/metered_underlay_lab.py)

### Physical acceptance on an authorized phone

Record exact APK digest, signer certificate digest, OS build, modem generation and charging state locally. Pair with a controlled exit and a reachable independent direct-only decoy. Enable Always-on and Block connections without VPN. Verify IPv4/IPv6 TCP, UDP, DNS and HTTPS, remove the primary contact’s connectivity while keeping a signed backup available, then partition every path. Require receipts at the chosen exit, zero direct decoy matches during protection, recovery through the approved backup, and ordinary routing after deliberate revocation. Repeat Wi-Fi ↔ cellular, metered Wi-Fi, screen lock, reboot and permission withdrawal. Record actual re-establishment time and stream behavior.

For power, use an unplugged owner test phone at a stable charge and temperature. Compare matched idle baseline, tunnel idle (screen off for eight hours), then 30 minutes of the same bidirectional transfer. Repeat three times with reversed order, same OS settings, radio, signal and display state. Use an on-device power monitor or power meter and local Android battery statistics. Record charge consumed, duration, thermal state, radio-active time, own/transit/control KNP bytes and total underlay bytes separately. Keep raw bugreports and network traces on the test phone or owner's private machine. Publish aggregate readings with units and sampling bounds.


For signed backup and permission acceptance on a disposable Android 15 emulator, run the established isolated host namespace and probe setup above. Add `--check-backup --check-lockdown --offline-boot --check-revoke` to `emulator_internet.py`. The primary fixture contact is unreachable. The operator loads the saved profile and imports a signed alternative using DocumentsUI and an independently provided full pin. Offline boot disables both virtual radios before reboot. The fixture checks that the direct decoy stays blocked before it restores the simulated Wi-Fi. System Forget must remove both defaults and show fresh Android VPN consent. A separate fresh run with `--check-backup --check-handover` exercises both virtual radios and an existing TCP socket. An isolated SSID may require explicit reselection when the OS marks its Internet access unvalidated. Keep the emulator service journal private.

For a physical trial, select the authorized phone by its own serial. Keep the output of the device list local. Confirm the published digest and the independently trusted signer before installing. Android enforces signer continuity on an in-place upgrade.

```sh
adb devices -l
sha256sum "$APK"
"$ANDROID_HOME/build-tools/35.0.0/apksigner" verify --verbose --print-certs "$APK"
adb -s "$PHONE_SERIAL" install -r "$APK"
adb -s "$PHONE_SERIAL" shell am start -n org.keystone.net/.MainActivity
adb -s "$PHONE_SERIAL" shell dumpsys package org.keystone.net | grep versionCode
```

Record the displayed device identity locally before and after the upgrade, then compare. A signer mismatch requires a build signed by the original authorized key to preserve the installed identity. For a battery trial record elapsed screen-off time, charging state, traffic volumes and the package's battery estimates before and after the same workload on each underlay. Keep full device diagnostics local. The VPN's voluntary transit capability needs separate physical battery and carrier-policy evidence before it can be enabled.

The emulated upgrade regression requires an empty disposable emulator, two increasing versions signed with the same local test key, and a copy of the newer version signed with a different temporary key. It checks the OS rejection reason, installed version and identity on the app's home screen.

```sh
python3 net/platforms/android/emulator_upgrade.py --adb-port "$PORT" --serial "$EMULATOR" \
  --baseline "$PRIOR_APK" --foreign "$FOREIGN_APK" --upgrade "$NEW_APK" \
  --from-version 7 --to-version 8
```

## Review before sharing

While connected, scroll to Export diagnostics. Review the snapshot before choosing a destination in the Android document picker. It contains the client version, measured RTT percentiles, sample count, jitter, profile, radio type, cost, coarse path and clock status, and KNP byte counters. It omits addresses, keys, NodeIds, wall times, contact names and free-form errors. Exact counts and timing can still correlate activity. Prefer local storage. Android relay and exit operation remain unavailable. Economy keeps the same authentication and encryption.

A change of physical network retries the current approved contact first. Failure returns to the approved list for the same target. An unchanged tunnel and target can allow TCP retransmissions to recover. Applications with short deadlines, changed egress addresses or expired flow state can still lose connections. Never automatically repeat a payment or other state-changing request after an ambiguous interruption.

## Stage-seven emulator acceptance

[Physical-device instructions in Russian](../../../docs/network-protocol/phone-stage-seven.ru.md) · [Build and handover measurements](../../../docs/network-protocol/evidence/clients-stage-seven.json)

A closed Android 15 x86_64 emulator used two working radios, an unreachable first contact and a signed backup to the same pinned test exit. The probe in a separate application UID keeps a TCP socket open for 96 numbered 8 KiB exchanges. A longer 18 s socket timeout and peak verified exchange time distinguish replies exceeding the former 3.5 s read deadline from closure. No application request is replayed. Fresh TCP is tested from a second activity after path authentication. These timings include Android radio selection and probe launch.

| Direction | Fresh TCP, code 8 | Fresh TCP, code 9 | Same ordinary socket, code 9 |
|---|---:|---:|---|
| Wi-Fi to cellular | 3.17 s | 1.04 s | 96/96 |
| Cellular to Wi-Fi | 7.53 s | 5.49 s | SocketException after 17 exchanges |
| Wi-Fi to cellular, screen locked | 3.36 s | 1.08 s | 96/96 |

The longer probe also kept the code 8 socket alive on both transitions to cellular, with peaks of 3.840 and 4.410 s. The previous deadline overstated the incidence of irrevocable connection loss. In two additional code 9 runs, the application opened two simultaneous connections, reversing their creation order in the second run. It explicitly bound one socket to a checked VPN network. That socket survived all six transitions. The ordinary socket closed on both returns to Wi-Fi. Fresh TCP took up to 7.01 s. The client cannot impose this choice on unrelated applications. The operator and exit address stayed constant throughout.

Reproduce only in the disposable isolated emulator network described above. Use a fresh app installation for each suite and a new private evidence directory. The public receipt excludes console logs, IDs, addresses and test profiles.

```sh
python3 emulator_internet.py --serial "$AVD" --adb-port "$ADB_PORT" --binary "$WORKER" --apk "$APK" \
  --evidence "$NEW_PRIVATE_DIR" --check-backup --check-handover --check-lockdown --offline-boot --check-revoke
python3 emulator_smoke.py --serial "$AVD" --adb-port "$ADB_PORT" --binary "$WORKER" --apk "$APK" \
  --check-metered-wifi --check-sleep --check-emulated-cellular --check-reboot --check-diagnostics
```

For paired controls use `--check-backup --check-handover --compare-bound second`, then `--compare-bound first`. The probe checks the VPN transport before explicitly binding its comparison socket. Radio billing overrides caused a network rebind in this emulator. Physical roaming, energy use, prolonged sleep and vendor-specific background restrictions still need owner tests. The APK upgrades a compatible test installation. A package signed by another key failed the in-place upgrade.
