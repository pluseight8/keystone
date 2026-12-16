# Android 15 forced deep Doze and peer recovery

On 12 December 2026 one isolated x86_64 AOSP guest ran the code 10 APK and Linux worker from [c6042ed](https://github.com/pluseight8/keystone/commit/c6042edd02be118abd5110215c30317489f33115). [Recorded states and binary hashes](evidence/android-doze-stage-eight.json)

The fresh emulator had deep idle disabled. We temporarily enabled it only in the disposable guest. Keystone was absent from the guest's `cmd deviceidle whitelist` output. The client showed Normal on unmetered AndroidWifi before and after the trial. Mobile data was off. The test used the private dual-stack peer and no public internet connection.

| Checkpoint | DeviceIdleController deep state | PowerManager device idle | Wakefulness |
|---|---|---|---|
| Before unplug simulation | ACTIVE | false | Awake |
| After screen sleep, before forcing | INACTIVE | false | Asleep |
| Start and end of the observation | IDLE | true | Asleep |
| After releasing force, waking and restoring settings | ACTIVE | false | Awake |

Both peer routes were present before the test, at each idle boundary and after wake. Neither family had a VPN default route. The Linux peer socket stayed the same across all 28 five-second sampling points and after wake. Its isolated loopback path counted 5,117 IP bytes in 37 packets over 135.0009 seconds, including headers and acknowledgements. Encrypted TCP payload accounted for 3,193 bytes. No ADB commands or application echoes ran inside the measurement window.

Before reopening Keystone, the first fresh TCP and UDP echoes succeeded on both IPv4 and IPv6. No new dial, authentication or retry event was observed. Transit was zero before and after the trial. A manual Disconnect then removed both peer routes.

## Repeat in a disposable emulator

Use the [private peer setup](android-idle-stage-eight.md#repeat-the-measurement) through the first authenticated Normal connection. Keep the same `guest` ADB array, private namespace, and peer TLS `port`. Require a fresh API 35 test AVD with `cmd deviceidle enabled deep` reporting `0`, no active battery simulation and both peer routes. Verify the four fresh peer echoes before the trial. Only use these commands on this disposable guest.

```bash
(
  set -e
  port=$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["tls"].rsplit(":",1)[1])' "$lab/peer.json")
  doze_guest() { "${guest[@]}" shell "$@"; }
  show_doze_state() {
    doze_guest cmd deviceidle get deep
    doze_guest dumpsys deviceidle | grep -E 'mState=|mDeepEnabled=|mForceIdle='
    doze_guest dumpsys power | grep -E 'mWakefulness=|mDeviceIdleMode=|mIsPowered='
    doze_guest ip -4 route show table all | grep 'dev tun0'
    doze_guest ip -6 route show table all | grep 'dev tun0'
  }
  restore_test_guest() {
    doze_guest cmd deviceidle unforce
    doze_guest dumpsys battery reset
    doze_guest input keyevent KEYCODE_WAKEUP
    doze_guest wm dismiss-keyguard
    doze_guest cmd deviceidle disable deep
  }
  [[ ${guest[-1]} == emulator-* && $(doze_guest getprop ro.kernel.qemu) == 1 ]]
  [[ $(doze_guest cmd deviceidle enabled deep) == 0 ]]
  show_doze_state
  trap restore_test_guest EXIT
  doze_guest cmd deviceidle enable deep
  doze_guest dumpsys battery unplug
  doze_guest input keyevent KEYCODE_HOME
  doze_guest input keyevent KEYCODE_SLEEP
  sleep 1
  show_doze_state
  doze_guest cmd deviceidle force-idle deep
  show_doze_state
  python3 net/platforms/android/idle_counters.py --sample "$port"
  show_doze_state
)
```

Record `get deep`, `mState`, `mDeviceIdleMode`, and both routing tables again after restoration. Require the four states above, including both IDLE observations with `mForceIdle=true` and `mIsPowered=false`. Before reopening Keystone, use the [peer smoke test's echo checks](../../net/platforms/android/emulator_smoke.py) with new TCP and UDP sockets on both families. Reopen Keystone, verify the authenticated peer status and disconnect. Confirm that both peer routes disappear.

This was a forced Android system state on one emulator. The two boundary readings cannot exclude intermediate state changes. Natural entry into Doze, prolonged maintenance cycles, physical battery drain and continued application streams remain unverified.

## Android 16 Preview during gateway failure

The [Preview regression](../../net/platforms/android/README.md#checking-direct-connections-outside-the-vpn) runs `--check-doze-outage` with `--check-direct-families` on a fresh disposable emulator. It leaves native Always-on and lockdown off. It uses two independent power services to check forced deep idle at five target times from 0 through 120 seconds. Each observation must start less than ten seconds late and finish before the next interval. The unchanged TUN index, client process and both VPN defaults are checked at every observation. No application transaction is initiated during sleep.

Before restoring the gateway, the runner wakes Android and checks all four direct TCP and UDP paths. It also compares the host listener counts to the pre-VPN baseline. The separate A and AAAA checks run with the exit still down on wake and again after recovery. After recovery the same VPN must still serve new transactions.

Starting with code 46, the test measures the first successful application echo from the return of the gateway start command. The `ready_ms` counter includes probe startup and retries. The result must be positive and below 40,000 ms. This test deadline does not predict recovery time on a phone. The job's Android Preview annotation contains the observation offsets, echo time, DNS checkpoints and confirmed wake and recovery outcomes. A failed restoration, missing observation or changed interface fails the run.

In [the code 40 run](https://github.com/pluseight8/keystone/actions/runs/49759511647/job/153290626006), the first echo after restart timed out. At that revision a pending retry delay could grow to 120 seconds and survive a screen wake. The code 46 worker can interrupt a long retry after observing a return to interactive use. Healthy connections keep their existing binding. The two-second minimum between attempts still applies. The emulator protocol does not measure natural sleep, carrier behavior or energy consumption.

## Chosen internet exit under Always-on VPN and lockdown

A separate run used a disposable copy of the peer AVD. The code 10 APK and worker hashes matched the peer run. The same client identity was visible before and after the exit test. AndroidWifi needed explicit selection on the isolated network. The direct socket worked before connecting to the temporary exit. The first readiness echo after turning on lockdown returned `EACCES`. The [existing wait loop](../../net/platforms/android/emulator_internet.py) succeeded on its next attempt before testing began.

The [exit observations](evidence/android-exit-doze-stage-eight.json) show deep IDLE and device idle mode on both sides of a 135.0001-second wait. No ADB commands or application probes ran in between. After wake the first readiness echo succeeded in 0.560 seconds including probe startup. This timing starts at the readiness check after power and route verification. No new dial, authentication, path loss or retry event appeared between the first IDLE checkpoint and the end of the wake checks.

| Checkpoint | Always-on and lockdown | VPN defaults | Direct IPv4 listener |
|---|---|---|---|
| Before connecting | Off | None | One connection, one byte |
| Before sleep | On | IPv4 and IPv6 | No connection or bytes |
| Both deep IDLE boundaries | On | IPv4 and IPv6 | No attempt |
| After wake, before reopening Keystone | On | IPv4 and IPv6 | No connection or bytes |
| After turning off Always-on and disconnecting | Off | None | One connection, one byte |

The [separate probe app](../../net/platforms/android/probe/VpnProbe.java) resolved both test names with Android's resolver, checked UDP replies and held a new TCP connection for five seconds per family. Each phase fetched 2 MiB over HTTPS per family and matched the [fixture payload](../../net/platforms/linux/internet_fixture.py) SHA-256. All four downloads passed. The probe also checked DNS over HTTPS (DoH) via IPv6, loaded an HTTPS page in WebView over IPv4 and rejected the test certificate outside its two approved names. Every service record showed the expected gateway source. DNS counts group requests by transport family and can include guest background traffic. The client counters after each suite showed zero transit. The original guest data and encryption images had identical hashes before and after the run.

### Repeat the exit check

Use the [private emulator setup](android-idle-stage-eight.md#repeat-the-measurement) through guest boot in a fresh disposable AVD. Leave both APKs uninstalled for the [full internet runner](../../net/platforms/android/README.md#full-internet-acceptance). Disable guest mobile data with `"${guest[@]}" shell svc data disable` and explicitly select `AndroidWifi` with `"${guest[@]}" shell cmd wifi connect-network AndroidWifi open`. Use the default Normal mode. Confirm that the isolated namespace has no IPv4 or IPv6 default route.

For this older Always-on and lockdown trial, use its `ExitFixture` and `Emulator` helpers through the first authenticated `guest.ready()` with the gateway running. Keep the fixture open and use these steps in place of its gateway restart and reboot cases.

1. Check that the direct probe before connection recorded one connection and one received byte. Enable both VPN options with `guest.lockdown(True)`. Check the two defaults with `guest.tunnel(True)`. At each protected checkpoint, run `guest.shell("settings", "get", "secure", key)` for `always_on_vpn_app` and `always_on_vpn_lockdown`. Expect `org.keystone.net` and `1`.
2. Run the calls below before sleep and again after wake. Record the service counters separately. The two listener counts must remain at one throughout both protected attempts.

```python
guest.ready()
guest.probe("suite", "PASS suite", timeout=60)
guest.probe("browser", "PASS WebView HTTPS")
guest.probe("socket", "FAIL", fixture.direct_port)
assert len(fixture.direct_connections) == len(fixture.direct_bytes) == 1
```

3. After the first set of probes, verify the authenticated exit in Keystone. Use the deep-idle block above with the peer `port` lookup omitted and `sleep 135` in place of the counter helper. Verify both VPN settings and both default routes at the two IDLE boundaries. Leave the guest alone between those checks. After restoring the powered and awake state, repeat step 2 before opening Keystone.
4. Verify the same authenticated exit, disable the Android policy with `guest.lockdown(False)` and use Disconnect. Require `guest.tunnel(False)`. Repeat the direct probe with `"PASS direct socket"` and require both listener counts to reach two. Confirm the original power settings and client identity, then discard the guest.

This checks fresh application traffic around a forced idle interval. The test did not send application probes during IDLE, establish continuity of a stream across sleep or exercise public services or a physical carrier.
