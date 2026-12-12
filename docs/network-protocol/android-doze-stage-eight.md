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

This was a forced Android system state on one emulator. The two boundary readings cannot exclude intermediate state changes. Natural entry into Doze, prolonged maintenance cycles, physical battery drain, continued application streams and full internet VPN behavior during Doze remain unverified.
