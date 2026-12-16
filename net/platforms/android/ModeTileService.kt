// SPDX-License-Identifier: Apache-2.0 OR MIT
package org.keystone.net

import android.app.AlertDialog
import android.app.KeyguardManager
import android.content.Context
import android.os.Handler
import android.os.Looper
import android.os.PowerManager
import android.os.SystemClock
import android.service.quicksettings.Tile
import android.service.quicksettings.TileService
import android.view.WindowManager
import android.widget.Toast
import java.lang.ref.WeakReference
import org.json.JSONObject

internal fun Context.modeLabel(mode: String): String = when (mode) {
    "Economy" -> words("Economy", "Экономия")
    "Normal" -> words("Normal", "Обычный")
    "Low Latency" -> words("Low Latency", "Низкая задержка")
    else -> mode
}

internal fun Context.limitLabel(snapshot: JSONObject): String = when (snapshot.optString("economy_reason")) {
    "heat" -> words("Device cooling", "Устройство перегрелось")
    "battery_saver" -> words("Battery Saver", "Энергосбережение Android")
    "data_saver" -> words("Data Saver", "Экономия трафика Android")
    "portal" -> words("Network sign-in required", "Нужен вход в сеть")
    "roaming" -> words("Roaming", "Роуминг")
    "metered" -> words("Metered connection", "Тарифицируемая сеть")
    else -> words("Network limits", "Ограничения сети")
}

internal fun Context.deviceUnlocked(): Boolean = try {
    val manager = getSystemService(KeyguardManager::class.java)
    getSystemService(PowerManager::class.java).isInteractive && !manager.isDeviceLocked && !manager.isKeyguardLocked
} catch (_: RuntimeException) { false }

internal fun Context.modeDialog(live: KeystoneVpnService.Session, titlePrefix: String = "",
                                unlocked: () -> Boolean, refresh: () -> Unit): AlertDialog.Builder {
    val previous = live.choice
    val modes = VpnProfile.MODES
    val items = modes.map { modeLabel(it) }.toTypedArray()
    return AlertDialog.Builder(this)
        .setTitle(titlePrefix + words("Until VPN disconnects", "До отключения VPN"))
        .setSingleChoiceItems(items, modes.indexOf(previous.mode)) { dialog, index ->
            dialog.dismiss()
            if (!unlocked()) return@setSingleChoiceItems
            if (!live.select(previous, modes[index])) {
                Toast.makeText(this, words("The session changed. Check the current mode.",
                    "Сеанс изменился. Проверьте текущий режим."), Toast.LENGTH_SHORT).show()
            }
            refresh()
        }
        .setNegativeButton(android.R.string.cancel, null)
}

/** Optional system tile. Never load a profile, enroll an identity or start a VPN from here. */
class ModeTileService : TileService() {
    private val handler = Handler(Looper.getMainLooper())
    private var listening = false

    companion object {
        // System UI can rebind a new service while the previous window is
        // still visible. Do not hold its context alive from a static field.
        private var picker = WeakReference<AlertDialog>(null)

        internal fun dismissPicker() {
            val dialog = picker.get() ?: return
            picker.clear()
            // The token may already have been removed by System UI. A lost
            // window must never interrupt VPN teardown.
            if (dialog.window?.decorView?.isAttachedToWindow == true) {
                try { dialog.dismiss() } catch (_: IllegalArgumentException) { /* already removed */ }
            }
        }
    }

    private val update = object : Runnable {
        override fun run() {
            if (!listening) return
            val tile = qsTile ?: return
            val mode = if (unlocked()) KeystoneVpnService.activeSession?.confirmed()?.optString("active_mode") else null
            val label = if (mode != null) modeLabel(mode) else words("Session mode", "Режим сеанса")
            val state = if (mode != null) Tile.STATE_ACTIVE else Tile.STATE_UNAVAILABLE
            if (tile.state != state || tile.subtitle != label) {
                tile.state = state
                tile.subtitle = label
                tile.updateTile()
            }
            // The shade needs fresh samples only while System UI is listening.
            handler.postDelayed(this, 1500)
        }
    }

    private fun unlocked() = try {
        deviceUnlocked() && !isLocked
    } catch (_: RuntimeException) { false }

    override fun onStartListening() {
        super.onStartListening()
        listening = true
        handler.removeCallbacks(update)
        update.run()
    }

    override fun onStopListening() {
        listening = false
        handler.removeCallbacks(update)
        super.onStopListening()
    }

    override fun onClick() {
        if (!unlocked() || picker.get()?.isShowing == true) return
        val session = KeystoneVpnService.activeSession ?: return
        val current = session.confirmed() ?: return
        val selection = TileSelection(session.choice, SystemClock.elapsedRealtime())
        fun permitted() = selection.current(KeystoneVpnService.activeSession?.choice,
            SystemClock.elapsedRealtime(), unlocked())
        val title = if (current.optBoolean("mode_limited"))
            clientName + " · " + modeLabel("Economy") + "\n" + limitLabel(current) + "\n"
        else "$clientName · "
        val dialog = modeDialog(session, title, ::permitted) {
            handler.removeCallbacks(update)
            update.run()
        }.create()
        checkNotNull(dialog.window).protectInput()
        // System UI can stop listening as soon as the shade collapses.
        // A user reading the dialog may take longer than the worker's
        // four-second detail window. Keep sampling only for this dialog.
        val refreshPicker = object : Runnable {
            override fun run() {
                if (picker.get() !== dialog || !dialog.isShowing) return
                if (!permitted() || dialog.window?.decorView?.isAttachedToWindow != true) {
                    dismissPicker()
                    return
                }
                if (!listening) session.confirmed()
                handler.postDelayed(this, 1500)
            }
        }
        dialog.setOnDismissListener {
            handler.removeCallbacks(refreshPicker)
            if (picker.get() === it) picker.clear()
        }
        picker = WeakReference(dialog)
        try {
            showDialog(dialog)
            handler.postDelayed(refreshPicker, 1500)
        } catch (_: WindowManager.BadTokenException) {
            // System UI can revoke the tile token while the shade is closing.
            dismissPicker()
        } catch (_: SecurityException) {
            dismissPicker()
        }
    }

    override fun onTileRemoved() {
        dismissPicker()
        super.onTileRemoved()
    }

    override fun onDestroy() {
        listening = false
        // The shade's binding can end while the user reads the chooser.
        // Only the window's bounded refresh survives, until dismissal.
        handler.removeCallbacks(update)
        super.onDestroy()
    }
}
