# Daily-use verification log

Keystone remains a controlled alpha. This log continues the [reinstallation checkpoint](verification-stage-eight.md#14-december-2026--reinstallation-checkpoint). All network fixtures use isolated links and disposable identities. No test authorizes a public relay, exit or system-wide installation.

## 15 December 2026 · Recovery and baseline

The source checkout matched main at `d7e6963d483a7bb4c415aefeef0e71aeed56554f`. The [previous workflow](https://github.com/pluseight8/keystone/actions/runs/49265301247) passed eight jobs, including the corrected Apple app build. GitHub cancelled the macOS Rust job before any steps ran because a hosted runner was unavailable. The overall run failed. The five interrupted endurance runs remain excluded.

| Task | Status and evidence | Remaining work |
|---|---|---|
| Bazzite recovery | The encrypted bundle on the recovery branch matched its published SHA-256. The cloud checkout runs Debian 13 on x86-64 with four CPU cores of quota and 32 GiB of RAM. | The owner must restore the matching enrollment record and identity together on the original machine before connecting. The archive was never decrypted here. Verify installed bytes, GNOME, SELinux and route restoration on Bazzite. |
| Dependencies | Rust 1.99.1 and locked release builds succeeded. Cargo Audit 0.23.0 reported withdrawn versions of serde and pin-project-lite. [dc02de6](https://github.com/pluseight8/keystone/commit/dc02de628985fba3532e14a9e3485c7703748dca) moves the affected locks to 1.0.230 and 0.2.19. All three audits passed against [RustSec 08315c0](https://github.com/RustSec/advisory-db/commit/08315c0b07ae3f8e37f2f7190b85db060a972f18). | Independent review remains open. The registry warnings alone do not establish an exploitable defect. |
| Worker and installation | [9592555](https://github.com/pluseight8/keystone/commit/9592555e1735f635fd002f4aa0802b70601c28a8) uses the updated locks. The Rust workspace passed 134 tests with one VM-input generator ignored. Local portable builds 1 and 2 passed eight installation, rollback, recovery and removal checks with disposable homes. | Repeat with the installed graphical client and in the Fedora packaging job. |
| Endurance | A missing optional Linux procfs children file stopped the first idle trial before measurement. The harness now reads parent IDs from procfs when necessary. Fourteen supervisor tests and a ten-second three-host trial passed. A separate 82,800-second run started at zero on 9592555. | Count only a completed receipt. Record mixed traffic, resources and loss recovery separately. |
| Applications and protection | The host allows private network namespaces and TUN. It denied the mixed fixture's private mount operation. No successful mixed result came from that attempt. | Exercise normal applications, IPv4, IPv6, DNS, protection, loss and restart in a disconnected guest. Keep the system guard in a dedicated VM. |
| Performance and modes | Historical [load measurements](flow-latency-stage-eight.md) cover other builds. | Repeat under load. Check Economy, Normal, Low Latency and automatic cost selection. |
| Android | API 35 and both supported Rust targets are selected. | Verify packaging, device enrollment, routing, connection changes and a same-signer upgrade. A physical phone and its private signer are unavailable in this environment. |
| Windows, macOS and iOS | Historical jobs cover the previous worker. | Rebuild native adapters and exercise available hosted checks. Signed extensions and driver acceptance require provisioned systems. |
| Publication | Source changes and aggregate evidence only. | Verify the pushed revision and check every job before recording CI success. |

The frozen Linux worker has SHA-256 `ffdad81e9f3e9bfc84eebd579ecedb520a2aa47c9707a4a14a91e9da776f71ca`. It was built from the 9592555 code with `cargo build --locked --release --manifest-path net/Cargo.toml -p keystone-node -p keystone-ffi`. The worker and fixture files were copied to a separate read-only directory before the long trial. The local Rust update tests use an owner-controlled temporary directory because this host's system temporary directory belongs to an unmapped user.

## 15 December 2026 · System guard, network changes and mobile status

| Task | Status and evidence | Remaining work |
|---|---|---|
| System protection | [Four independent guest results](evidence/system-9592555.json) passed on Debian 13.8 with Linux 6.12.117. The guard preserved the unrelated firewall and routing rules, held through invalid input, service stop, worker loss, link loss and guard restart. Explicit restore returned routes, resolver and application traffic. The boot fixture rebooted the guest and confirmed lockdown before `network-pre.target`. All three packet captures reported zero drops. | Repeat with the target Bazzite kernel and SELinux enforcing. The cloud guest used QEMU software emulation, no external NIC and disposable snapshots. |
| Managed links | Two independent links acquired DHCPv4 and router advertisement routes and DNS. NetworkManager 1.52.1 reapplied and reconnected the fixed profile. The GTK fixture started, paused, cancelled a restore and then restored as the guest's ordinary user. A second account could not restore. | Physical roaming and a real desktop authentication agent remain outside the guest evidence. |
| Mixed workload | A short 12-second rehearsal completed. The first 300-second run lost 320 of 27,727 capture observations, making it invalid. The fixture retained its zero-drop requirement. | Run again with the isolated guest's receive buffer ceiling large enough for the fixture's 1 MiB request, then verify both journals and resource samples. |
| Direct load | [80 verified 1 MiB uploads](evidence/flow-9592555.json) across 40 alternating rounds per transport. All 80 authenticated probes under load completed before the service finished reading. Loaded p95 was 6.538 ms over TLS and 3.305 ms over QUIC. | These are probe latencies on loopback. Shaped links, relays and physical radio performance require separate measurements. |
| Android modes and status | [0b02059](https://github.com/pluseight8/keystone/commit/0b020598affe9a12528610765027c882cf931ec9) displays all three user modes and explains an automatic Economy override. A stopped service task clears stale verification and diagnostics. Eight native tests, Clippy and ten guest-report tests passed. The local code 22 APK for arm64-v8a and x86_64 passed 16 KiB alignment and v3 signature verification. | The temporary local signer differs from the code 21 phone signer. A clean test device is required for this APK. Verify hosted guest behavior on the new revision. |

For the system runs, the guest used the unmodified `vm_system_lab.py`, `vm_managed_underlay.py` and units from 9592555. The boot service came from `vm_seed.py`. Each boot started without a default route and the worker hash was verified before use. For the direct load run, build `flow_latency` with the locked release workspace and run the [loopback procedure](flow-latency-stage-eight.md#reproduce) for 40 rounds with the same worker and exit version. No keys, per-device configuration, traffic captures or private journals are in these reports.

## 15 December 2026 · Application installation and identity recovery

[Run 49621121839](https://github.com/pluseight8/keystone/actions/runs/49621121839) passed all nine hosted jobs on `e74d9f3fbc3a1b28e09352b387a8057e1b797a76`, including Windows, macOS, the unsigned iOS host, Fedora packages and Android code 21. The Android changes below need their own run. Local MinGW builds also produced all seven checked Windows executables. Signed native extensions and driver tests still require provisioned systems.

| Task | Status and evidence | Remaining work |
|---|---|---|
| Android | [4bbffaf](https://github.com/pluseight8/keystone/commit/4bbffaf) adds the remembered VPN peer store to the key loader's independent enrollment checks. The Activity already requests read-only access for that case. Two local APKs with codes 21 and 22 have the same disposable test signer. Another code 22 APK has an unrelated signer for the negative test. | Run the five-remnant Keystore fixture, upgrade and rejection checks on an AOSP guest. The first local software-emulated phone booted but its telephony service was unavailable. No phone acceptance is inferred from this attempt. |
| Installer and applications | [4793328](evidence/installed-4793328.json) passed a clean offline source install in a private home. Repacking the same bytes reproduced the archive digest. Both release pairs passed all eight portable lifecycle checks. An isolated Debian guest passed the new doctor, preserved host resolver, routes and firewall, and launched the installed GTK client. Saved-profile sockets, IPv4 and IPv6 HTTPS, DNS and DoH passed. The application recovered after a partition, worker loss and exit loss. | The clean source installer builds with an explicit target, so its worker digest differs from the frozen endurance worker. The cloud host itself correctly fails the private mount probe. Verify separately on Bazzite. |
| Recovery and load | [Idle sessions](evidence/expiry-9592555.json) were present on both sides at 890 s and absent at 902 s. TLS and QUIC both reconnected. [Six one-relay trials](evidence/relay-9592555.json) verified all 3,600 local and 8,640 transit requests. All local requests met the 150 ms deadline at the tested rates. | Software-emulated links do not establish physical radio timings. |
| Endurance | A [new 300-second run](evidence/mixed-300-9592555.json) delivered all 30 sets, verified one relay failover, one worker restart and two recoveries with no dropped captures. The guest allowed the requested receive buffer. Two exports in the guest and two independent reads from its stopped disk matched byte for byte. All 31 supervisor, evidence and resume tests passed after adding complete fault-pair and duplicate JSON key checks. | A separate 9,000-second run started at zero. The earlier failed run is excluded. The isolated 82,800-second idle series is still running. |

The Bazzite GNOME image `stable-45.20261207` matched the project Cosign key and the signed manifest digest `sha256:74b8dba28381f7e40594d751bb66b590f7f1295dde177227f2e90fcd30e73049`. All 256 layer digests were verified. A disk assembled from that image contains kernel `7.3.6-ogc4.1.fc45.x86_64`. Boot and enforced-policy runtime checks are pending. It contains no owner data.

## 15 December 2026 · Android consent and upgrade checkpoint

| Task | Status and evidence | Remaining work |
|---|---|---|
| Consent on service restart | [2b5d033](https://github.com/pluseight8/keystone/commit/2b5d033ec91a0e893a2f5fb4af8aa5dd060dde08) is code 23, version 0.1.22-alpha-test. The local two-ABI APK has SHA-256 `384deda5e45f72df8c4066ab1d69bfea8f029e4477812e7aa681fbffe56d2fbe`. It passed v3 signature and 16 KiB alignment checks. The [isolated Android 15 test](../../net/platforms/android/identity-test/README.md#local-result) passed with the same profile and identity sources. It rejected missing and revoked consent, changes to all six approved fields and an unknown mode. It accepted an unchanged legacy record in all three modes. | The permission-free fixture checks the Android profile reader, Keystore and local recovery. Verify the actual VPN UI, boot and service behavior in the network guests. |
| Update safety | Two independent software-emulated API 35 guests passed the five-remnant identity guard. The first upgrade trial could not read the ID through a System UI dialog. The second verified the installed code 22 bytes, read the public ID and rejected a foreign code 23 signer with Android's expected status. The installed bytes remained unchanged. A system timeout dialog prevented the second ID check. | Both incomplete upgrade trials are excluded from upgrade acceptance. Repeat end to end. Preserve the phone's original code 21 data. The cloud signer cannot update the owner's APK. |
| Endurance | A session transition interrupted the separate 82,800-second idle trial after 2,700 reported seconds. No complete receipt exists. The mixed-traffic guest remained alive and reported 1,758 elapsed seconds and ten recovered loss periods. | The new idle trial started from zero at 19:42 UTC. Keep the interrupted and incomplete samples out of the results. |

## 15 December 2026 · Android network selection and installation

[Run 49629095152](https://github.com/pluseight8/keystone/actions/runs/49629095152) on `186100d` passed eight of nine jobs. Android code 22 failed the isolated backup scenario. The annotation identified the scenario. The private job log was inaccessible from the cloud workspace, so the failing assertion remains unknown. The updated test requires a fresh UI dump, waits for the focused field, checks the typed value, verifies the package supplying the consent dialog and reports fixed stage names. These changes leave the socket, deadline, loss and lockdown checks in place.

| Task | Status and evidence | Remaining work |
|---|---|---|
| Installation | [d8ca816](https://github.com/pluseight8/keystone/commit/d8ca816) verified codes 21–23 with one local signer and refused a mismatched digest and certificate. In an API 35 guest, a fresh code 21 install passed byte readback. The next call found identical bytes without a reinstall. A cloud session transition interrupted the following update tests. | Finish the independent same-signer upgrade checks on disposable APKs. Keep the separately signed phone installation intact. |
| Android recovery | [0c296eb](https://github.com/pluseight8/keystone/commit/0c296eb) builds version 0.1.23-alpha-test, code 24. The JVM checks passed for a rejected network change, retry, path removal, registration backoff and shutdown after a callback failure. The updated Android instrumentation compiled. The private APK SHA-256 is `5b9a2c3516d670f56f6cb3766ea50bb6a47eea00a790e74f0dabe82446b6f5a6`. The v3 signature, ZIP integrity and alignment passed. Both arm64-v8a and x86_64 ELF files had four load segments aligned to 16 KiB, GNU RELRO and no writable executable segment. | Verify the new APK in fresh Android network guests. No hardware-backed or physical radio result is implied. |
| Resource modes and diagnostics | [93ad9cb](https://github.com/pluseight8/keystone/commit/93ad9cb) adds a separate three-mode test with 135 screen-off seconds per mode. The validator accepted five historical evidence files. The offline suites passed 17 guest-report and UI tests and 12 installer tests. The workflow and shell scripts passed syntax checks. | New measurements must match both the candidate APK and the Linux worker digests. Historical counters remain separate. |
| Bazzite | The assembled VM disk was labeled using the image's SELinux policy. The first isolated software-emulated boot had system service timeouts before the test unit started. | Investigate the boot and repeat without competing emulator startup. No Bazzite runtime acceptance from this attempt. |

## 15 December 2026 · Android upgrade results

Two new API 35 x86_64 guests (AE3A.240806.019, emulator 37.3.10, software CPU emulation) each used a new home, a loopback-only network namespace and a permission-free identity fixture. Both passed the five remnant and profile approval checks. All APKs here use disposable signers. Neither trial touched the code 21 phone installation.

| Task | Status and evidence | Remaining work |
|---|---|---|
| Installer | The unmodified [installer from d8ca816](https://github.com/pluseight8/keystone/blob/d8ca816/net/platforms/android/install.py) installed a locally signed code 21, skipped a byte-identical install, refused a foreign code 22 signer, upgraded to 22, refused a downgrade to 21, upgraded to 23 and skipped identical bytes. The runner verified each installed APK by reading it back. | Repeat with the new per-profile and ELF checks. |
| Android package manager | The other guest installed 22, rejected a differently signed 23 with `INSTALL_FAILED_UPDATE_INCOMPATIBLE`, preserved the installed bytes and device ID, then installed the trusted 23 and retained the same ID. Two Android system timeout dialogs required Wait during these checks. Both emulator processes reported a segmentation fault on host shutdown after the final assertions. | No cold-start timing or clean emulator shutdown result. A separate code 24 guest lost the Android package service before the identity test could run. Exclude that attempt and retest. |
| Installation checks | Eighteen offline tests passed. Each of codes 21–24 passed the new native library checks, including 16 KiB segment alignment, supported architecture, RELRO, stack and segment permissions. | Check real installations at the minimum API and on newer Android. The user list checks are local tests so far. |

## 15 December 2026 · Minimum Android API

[Android 10 API 29](../../net/platforms/android/identity-test/README.md#local-result) passed the code 24 instrumentation, APK installation and byte readback, foreign signer refusal and identical-byte no-op. The host received SIGUSR1 during emulator teardown after the checks. This was an x86_64 AOSP guest without a default host route. A separate API 35 internet trial stopped before installation. Android's watchdog restarted the system process and WindowManager failed during guest setup. The trial produced no network result. Subsequent local cold boots run one emulator at a time.

## 15 December 2026 · Android address checks and measurements

[Run 49636840268](https://github.com/pluseight8/keystone/actions/runs/49636840268) on `95cf532` passed eight jobs. The Android job failed. Its annotations reported three failures. The existing VPN check failed without a specific assertion. The backup scenario reached radio handover but did not record a completed switch. The idle guest completed eight initial echoes and failed an Asleep boundary check. GitHub denied access to the raw job log from this workspace. The failure locations do not establish root causes.

| Task | Status and evidence | Remaining work |
|---|---|---|
| Code 25 | [581f6d5](https://github.com/pluseight8/keystone/commit/581f6d5) checks for self-contacts, conflicting addresses and the IPv4 limited broadcast address. Version 0.1.24-alpha-test has local APK SHA-256 `6a238e40743da5122bda4e0c63a77ede4420600df80cc4c650516a2f590d5c87`. Both ELF libraries and v3 signing passed the installer and SDK checks. Rust formatting, eight native tests, Clippy and the Android instrumentation build passed. | Exercise the new validation on Android. The disposable test signer cannot update the separately signed phone APK. |
| State transitions | [0abe260](https://github.com/pluseight8/keystone/commit/0abe260) waits for enabled Android consent, requires the latest network selection to be authenticated and waits for Asleep before sampling. The end check has no retry. The 135-second window still admits no ADB traffic. Twenty-seven UI and evidence tests and 18 installer tests passed. | Repeat the complete hosted Android job. Keep failures separate from successful measurements. |
| Probe validation | The load probe APK compiled with JDK 21 and API 35. A standalone JDK run of the same Java measurement class used two private network namespaces joined by a veth pair with no default routes. The controlled services confirmed the TCP connections and two 2 MiB downloads. Each family returned 24 pre-load and 24 overlapping verified echoes. A separate negative test rejected a changed network callback. | These are instrument checks on Linux. Only a complete Android setup scenario can establish load results through the Android tunnel. |

## 15 December 2026 · Separate Android Preview installation

| Task | Status and evidence | Remaining work |
|---|---|---|
| APKs | [85b3386](https://github.com/pluseight8/keystone/commit/85b3386) builds code 26, version 0.1.25-alpha-test. The local main APK has SHA-256 `0e757fe5e26b91b9a7fd1805aa3e8925ed9cec6ad4cf0a5150237ea12b6de66f`. Preview has SHA-256 `1a4daf542ed9d68517bdb3ecd062c4af8fe07f1692127276f75d99ee79d5f936`. Both have the disposable certificate `3253634da43eea81667a6b5c09f4f61d496de96333dc63c3517c3f19cd56d4b4`. Both passed offline inspection. Swapping their installer modes was rejected. A second local build with independent signers also passed the two-ABI and byte-for-byte payload checks. | Preserve the phone's original Keystone. Preview needs its own enrollment. No phone signing key, APK, device ID or private data is in this repository. |
| Installation tests | Twenty-two offline installer tests passed. The first two-package Android 10 run to reach instrumentation exposed an outdated test expectation. After revocation the test changed the exit to a personal route but kept its reserved local IP as a TLS contact. [c60e78d](https://github.com/pluseight8/keystone/commit/c60e78d) checks that refusal explicitly before testing a usable endpoint. The corrected instrumentation APK `95db45078c1bfded1074d3a16c2e004afd8ea6a44cd880c9ca63d98aa75f8328` passed on QSR1.210820.001. Installation, byte readback, wrong signer refusal and same-byte no-op passed for the main APK. | The first UI read of its identity failed. It supplied no evidence of independent app identities. |
| Application test | An API 35 guest using code 25 reached the private direct control and read back the installed APK. Its focused field contained only 39 of 64 expected characters. The test stopped before submitting the form. [d92ad56](https://github.com/pluseight8/keystone/commit/d92ad56) limits synthetic key bursts to 16 characters and keeps the exact value check. | Run the Preview client through a private controlled exit. |
| Bazzite guest | The signed image booted to the test unit with kernel 7.3.6-ogc4.1.fc45.x86_64 and SELinux Enforcing. The unprivileged doctor inherited the boot service's `initrc_t` domain. Its private network setup failed with EPERM and the launcher refused direct execution. The guest had no external network. | Repeat in an ordinary login context. The bootloader update and Greenboot checks failed on this directly booted test disk. This cannot verify the owner's physical deployment or recover their identity. |
| Bazzite user session | [r175 results](evidence/bazzite-4793328.json) cover the verified portable archive after PAM login in a fresh guest. The doctor tested TUN, both default routes, private DNS and dropping privileges. Host routes, resolver files and nftables matched before and after. Installation and installed byte checks passed with SELinux Enforcing. The saved profile passed the IPv4, IPv6, DNS, TLS and recovery fixture. The outer capture recorded 8,703 packets, zero dropped and zero plain service packets. | The following GTK step lacked Xvfb and the overall guest job returned 1. Try the image's native headless Wayland compositor. Hardware setup also failed in this virtual machine. No physical enrollment was restored. |

The [second Android 10 trial](../../net/platforms/android/identity-test/README.md#local-result) completed all installation and restart checks. A System UI timeout covered the first launch. The diagnostic runner used **Wait** and verified the original identity, a different UID and identity for Preview, both identities after relaunch and the installed bytes. Android's host emulator received SIGUSR1 during teardown. This supplies no physical phone, ARM execution or VPN traffic result.

[Run 49644241941](https://github.com/pluseight8/keystone/actions/runs/49644241941) on `c9fa873` passed eight of nine jobs, including the Windows and Apple jobs. The Android job failed the identity check and two input prompts. Both prompt traces ended at the same wait for a leaf XML element. Python treated a field with no children as false. [497a519](https://github.com/pluseight8/keystone/commit/497a519) checks the number of matching controls instead. Thirty-seven offline UI and evidence tests passed, including single-line and multiline leaf fields. Twenty-two installer decisions passed. Repeat the full hosted suite.

The idle scenario in the failed job passed independently. These are [job annotations](https://github.com/pluseight8/keystone/actions/runs/49644241941/job/152899162141) for code 25 APK `88e21a7c0114d62f589e0a12e832661b509ac6396eccfbed375be84608342ed0` and worker `5d501314cd672e7fe80cc563545aab0221e15424e05465769c67f546f688ccaa`. The API 35 emulator used one idle peer connection per sample window. No phone battery or load conclusion follows from these counters.

| Mode | Screen off, s | IP packets | IP bytes | TCP payload bytes | RTT observations | UI interval, s |
|---|---:|---:|---:|---:|---:|---:|
| Economy | 135.0001 | 23 | 3,169 | 1,973 | 1 | 142.45 |
| Normal | 135.0000 | 37 | 5,117 | 3,193 | 7 | 142.55 |
| Low Latency | 135.0002 | 60 | 8,672 | 5,552 | 14 | 142.38 |

## 15 December 2026 · ARM64 runtime

The stock Android emulator declined the ARM64 system image on this x86-64 host. The [kernel check](../../net/platforms/android/arm64-test/README.md) used two networkless ARM64 QEMU guests with Android 15 kernels and a minimal Bionic ramdisk. The [code 26 receipt](evidence/android-arm64-v26.json) is for the same Preview APK as the Android 10 installation check. Rebuilding and stripping the ARM64 release library from the checkout reproduced the signed APK member byte for byte.

| Page size | Kernel and Bionic agree | Packaged library | Separate release test executable |
|---|---|---|---|
| 4 KiB | Yes | Loaded, 11 JNI symbols resolved | 8 passed, 0 skipped |
| 16 KiB | Yes | Loaded, 11 JNI symbols resolved | 8 passed, 0 skipped |

Two complete executions produced byte-identical receipts. Substituting the main package with the Preview digest, passing the main package as Preview under its own digest and using the 4 KiB kernel in the 16 KiB slot all failed without creating output. An existing receipt was preserved. Testing with ART, real Keystore and VPN callbacks on ARM hardware remains open.

## 15 December 2026 · Bazzite Wayland

A fresh Bazzite 45.20261207 guest used the same verified r175 portable archive and a PAM login with SELinux Enforcing. The [second guest receipt](evidence/bazzite-4793328.json) covers the doctor, saved profile and Cage Wayland GTK runs including the existing-VPN case. The independent capture recorded 8,699 packets with no plain service packets and no capture drops. Removal, reinstallation and byte checks passed. The complete guest job returned 0. A private copy of the tested portable archive and installer was packed with Russian instructions. Both digests matched after extraction.

The VM used a directly booted kernel without an external NIC. Bootloader and hardware checks, Secure Boot, the user's encrypted identity and their physical Bazzite session remain unverified. The installation only scopes selected applications. It does not change the system's resolver, routes or firewall.

## 15 December 2026 · Mixed workload on the frozen Linux worker

The [9,000-second trial](evidence/mixed-9000-9592555.json) used the same worker and fixture manifest as the 300-second run. The controller and status verifier both completed successfully. Two in-guest evidence exports matched. Two independent replays from the powered-off disk reproduced the receipt byte for byte, including the worker and four journal hashes.

* The workload ran for 9,000.006 active seconds. All 900 sets completed with TCP and dual-stack UDP. Neither UDP family needed a retry. Fifty induced losses had fifty verified recoveries. Maximum measured recovery was 7,724.843 ms. There was one relay failover, one verified worker restart and two epoch changes.
* Of 169,776 captured packets, none exposed the plain test service. Capture drops were zero. The run verified 62,981,550 HTTPS bytes. In this emulated fixture the UDP p99 was 60.245 ms for IPv4 and 83.303 ms for IPv6.
* Across 8,334 worker samples the peak RSS was 10,968 KiB. The first and last 60-sample windows after restart had median RSS of 10,456 and 10,968 KiB. Both had medians of 15 descriptors, three threads and eight sockets. Longer observation is still needed.

A new disconnected guest started a separate 86,400-second run on these frozen inputs at 21:53 UTC. The 82,800-second three-host idle trial continues separately. Only a complete terminal receipt and independent verification qualify either run. Neither substitutes for Android measurements.

## 15 December 2026 · Android code 27

Manual TLS input and the native Android socket paths admitted some addresses that operator setup codes rejected. Version 0.1.26-alpha-test rejects unusable contacts consistently at input, invitation import and connection time. It checks manual assignments and DNS for address-family conversion. The bootstrap builder now refuses the IPv4 limited broadcast address. A saved unsupported endpoint blocks the connection. Its owner can review and remove only the rejected entries. The review checks the saved list again before writing.

| Item | Verified result | Remaining work |
|---|---|---|
| Local packages | Main SHA-256 `52e77d19fb16102b3494dae8112e15ac431dd9aa98248f09b2c7a0d7482e9388`. Preview SHA-256 `98f327a122dd7ed191df2309a7a60f25e805e0e240180b4cbfe24363d09855ad`. The signer matches the local code 26 test builds. Both installations validated offline, including v3 signing and alignment. Main and Preview have identical DEX and both native libraries. Neither includes a bootstrap contact. | Exercise a real Preview update without the production phone signer. |
| Contact checks | Rust formatting, Clippy and nine native tests passed. Ten invalid packaged addresses were refused before compilation. The new instrumentation DEX built with SHA-256 `3be626723b725ea13312973930670f221e6951d941dc027966b6e89bc96afb1e`. Twenty-two installer and 37 emulator control or receipt tests passed. | Run instrumentation on Android, including legacy contact removal and preservation of exit consent. |
| [ARM64 receipt](evidence/android-arm64-v27.json) | Two byte-identical reports. Each reproduced the library in Preview, resolved all 11 exports and ran all nine tests on 4 KiB and 16 KiB kernels. | ARM Android services, battery and radio tests require a device. |

The Android 10 x86-64 instrumentation package SHA-256 `71b8a6e1c1bad53edd2516070ae83f61c8790850870cc4898304fa9b51e1ee71` returned `identity=passed` and code `-1` on QSR1.210820.001. The source files matched [405581d](https://github.com/pluseight8/keystone/commit/405581d). The checks included the real Android numeric parser, legacy backup review, consent, all three saved modes and Keystore recovery. The main APK readback and mismatched signer rejection also passed. The new optional [Preview upgrade trial](../../net/platforms/android/identity-test/README.md#checks) is separate. The offline suite now has 38 checks, including changed identities, changed UIDs and unrelated errors during the downgrade check.

## 15 December 2026 · Upgrade and application trials

The local API 29 guest completed the code 26 → 27 Preview update with the original main app present. The [upgrade check](../../net/platforms/android/identity-test/README.md#checks) verified both UIDs and both distinct NodeIds before and after restart. The downgrade failed for the expected version reason. Final readback of both APKs matched and the script exited zero. Both local Preview APKs have the same disposable signer. This result does not cover a change of signing key or the owner's installation.

A separate fresh Android 15 software emulator installed Preview 26, verified the APK and reached the direct TCP control on the isolated Linux exit. The full 64-character manual pin and four remaining fields matched. After both consent screens the client authenticated the peer, installed both VPN default routes and received an exit reply. The independent app reached its IPv6 HTTPS step. The 135-second local wait expired **without** a complete suite, so this supplies no endurance, HTTPS completion or fault-recovery result. An earlier System UI dialog required **Wait** before the trial.

The [endurance reader](../../net/platforms/android/emulator_endurance.py) now requires a matched sequence of DNS, UDP, held TCP and HTTPS results with one address per family. It rejects missing, reordered and duplicated family results. The standard interval is still 120 seconds. A separate run can choose 300 or 600 seconds at launch. The 30-second start tolerance and the Android probe's network timeouts stay fixed. Thirty-nine offline checks passed. A new Preview 27 trial on a clean guest uses three scheduled suites at 600-second intervals after gateway recovery.

## 15 December 2026 · Local setup document

Code 28 (0.1.27-alpha-test) opens one local plain-text KNP1 code via Android's system picker. The reader accepts short reads, bounds input at 323 bytes including the oversize check and allows LF or CRLF after the code. It shares the existing approval path, checks the device binding, does not request a storage permission and does not persist the returned URI. The app limits reads to one at a time and ignores late results after the Activity stops.

| Stage | Result | Open checks |
|---|---|---|
| Packages | Main SHA-256 `2acd63b9097e2d3806b75243b01f279b2997012c66d845519238a2a547930fd6` and Preview SHA-256 `5231402ebdeb7a040f53362aa871f02d2edd4ca853e637611f3a82b54f1b65ef` passed the offline checks with the same local signer as codes 26 and 27. Identical DEX and libraries, distinct manifests, no packaged contact. Swapped installer modes were refused. | Verify an in-place update and both identities on Android. |
| ARM64 | The [Preview 28 check](evidence/android-arm64-v28.json) reproduced the ARM64 library. Both Bionic loads and all nine tests passed on both page sizes. All hashes other than the APK match the code 27 receipt. | Android framework and hardware remain separate. |
| File selection | The instrumentation DEX built with SHA-256 `059ff69efa3b08ddbc696cf2111109448b4585413afe6e598d1dbc26a2383c0c`. Twenty-two installer tests and 40 emulator helper or receipt tests passed. The picker helper distinguishes package names and rejects ambiguous matches. | Run the instrumented parser and the new DocumentsUI trial with rejection, cancellation, approval and real traffic. |

## 15 December 2026 · First complete hosted Android regression on this branch

[Job 152927090418](https://github.com/pluseight8/keystone/actions/runs/49652011473/job/152927090418) passed the full API 35 suite on `ab3936c8e7ee1046c1b3c0d1f3ae78bd814dafa2` (code 26). It covered the existing VPN, identity, consent, installer, nearby, radio, typed setup, backup, handover, lockdown, revocation, offline boot and idle checks. Both macOS jobs were cancelled before acquiring a runner. A retry is pending. This job predates the code 27 contact checks and code 28 document picker.

The five check annotations pin APK `7d65f104fcf097aa879b216360ebe44deee706c9293ffb8a19d522ca7ea90a02` and Linux debug worker `5d501314cd672e7fe80cc563545aab0221e15424e05465769c67f546f688ccaa`. For each family the separate app measured 24 TCP echoes before and 24 during verified HTTPS downloads through the default Normal profile. All times are milliseconds. One IPv6 echo (49.371 ms) ended outside its download and was excluded.

| Address | Verified MiB | Idle p50 | Idle p95 | Idle max | Loaded p50 | Loaded p95 | Loaded max |
|---|---:|---:|---:|---:|---:|---:|---:|
| IPv4 | 2 | 10.234 | 91.434 | 96.600 | 118.235 | 227.885 | 237.264 |
| IPv6 | 4 | 3.212 | 85.169 | 255.634 | 124.224 | 214.747 | 215.112 |

| Mode | Screen off, s | IP packets | IP bytes | TCP payload bytes | RTT observations | UI interval, s |
|---|---:|---:|---:|---:|---:|---:|
| Economy | 135.0006 | 23 | 3,169 | 1,973 | 1 | 142.72 |
| Normal | 135.0007 | 40 | 5,578 | 3,498 | 7 | 143.42 |
| Low Latency | 135.0007 | 64 | 9,185 | 5,857 | 14 | 143.21 |

The loaded median exceeded 100 ms for both families. Separate the effect of the debug worker from the Android client and compare modes under load. The screen-off counts only describe idle peer traffic. They cannot establish battery life or physical device latency.

The Bazzite development guest verified the frozen Rust metadata and installer tests. Its first source archive omitted the historical code 17 idle receipt and three tests failed. A new archive of `405581d` includes that fixture. In a fresh guest all 29,158 input checksums, frozen metadata and Python checks passed before compilation started. The guest build remains open.

## 15 December 2026 · Android transport selection and measurement follow-up

[Attempt two on code 26](https://github.com/pluseight8/keystone/actions/runs/49652011473/attempts/2) concluded successfully. Both macOS checks ran and passed. All nine jobs now pass for `ab3936c`.

| Task | Status and evidence | Remaining checks |
|---|---|---|
| Source and route | [9df1260](https://github.com/pluseight8/keystone/commit/9df1260) prevents combining an IPv4 route for one contact with an IPv6 address for a different contact. Both the VPN service and the existing-VPN participant require a usable same-family source and reject local destinations. The most specific matching route must forward on the named interface. Android exposes route types starting at API 33. The protected socket must target one of the eligible contacts in the accepted generation. JVM tests include conflicting routes, mixed families, missing and reserved addresses. Instrumentation DEX SHA-256 `2706ef3871c0b9fc27d20bbd507356d4c628bfb4f57fc0d7b3479ca723cd2b84`. | Repeat the Android framework, handover and backup tests on these bytes. |
| Code 29 (0.1.28-alpha-test) | Main SHA-256 `db3167442d633607ccf268a2a6d7a7f58453e32c663e9469d8d7ad9f42658a33`, Preview SHA-256 `2370f6347545f5533bd7df04001fdf23584509df0e4c3ad6be2de14324980fcf`. Both signed APKs passed offline checks, including the two explicit package selections and refusal of swapped modes. The [ARM64 receipt](evidence/android-arm64-v29.json) matches code 28 except for the APK hash. Nine native tests passed on each of the 4 and 16 KiB Bionic guests and on the host. Formatting and Clippy passed. | Verify upgrades on Android and repeat private application traffic. No owner signing key was used. |
| Android 16 | The isolated API 36 x86_64 guest BE2A.250530.026.D1 returned `identity=passed` and instrumentation code -1 on the code 27 sources. The next ADB operation failed during main installation. No installation or upgrade result is claimed. [b0d73bb](https://github.com/pluseight8/keystone/commit/b0d73bb) adds fixed operation and failure messages with no raw ADB details or automatic retries. All 24 installer checks passed. | Diagnose that operation on a fresh Android 16 guest. |
| Load | [e5540d2](https://github.com/pluseight8/keystone/commit/e5540d2) retains the debug-worker comparison. A new document guest uses one optimized worker for Normal, Low Latency, Economy and a repeated Normal baseline. The reader rejects changed order, missing pairs, incomplete observations and extra measurements. All 43 helper tests, five historical idle checks and Android workflow command and annotation checks passed. | Obtain live measurements and check that the UI reports the selected policy throughout each run's boundary checks. |
