// SPDX-License-Identifier: Apache-2.0 OR MIT
package org.keystone.net

import android.app.AlertDialog
import android.os.Build
import android.text.InputFilter
import android.view.MotionEvent
import android.view.Window
import android.view.WindowManager

// LengthFilter may drop one trailing high surrogate. Keep two extra
// UTF-16 units so even that clipped input exceeds the parser's limit.
internal fun connectionLimit(multiline: Boolean): InputFilter.LengthFilter {
    val limit = if (multiline) VpnPeerChoice.MAX_INPUT else VpnProfile.MAX_FORM_FIELD
    return InputFilter.LengthFilter(limit + 2)
}

// Keep only bounded, immutable text across a configuration change. A draft
// must never become a different valid profile through silent truncation.
internal class ScreenDraft(
    inputs: List<CharSequence>, val expanded: Boolean, val internet: Boolean,
    val nearby: Boolean, val mode: Int
) {
    val fields: List<String>? = if (inputs.size == 6 && inputs.all { it.length <= VpnProfile.MAX_FORM_FIELD })
        inputs.map { it.toString() } else null
}

// A covered touch must not turn into a click if the overlay goes away
// before the finger is released. Cancel any pressed button once.
internal class TouchGuard {
    enum class Action { FORWARD, CANCEL, DROP }
    private var blocked = false

    fun check(action: Int, flags: Int): Action {
        if (action == MotionEvent.ACTION_DOWN) blocked = false
        if (blocked) return Action.DROP
        val mask = MotionEvent.FLAG_WINDOW_IS_OBSCURED or MotionEvent.FLAG_WINDOW_IS_PARTIALLY_OBSCURED
        if (flags and mask == 0) return Action.FORWARD
        blocked = true
        return if (action == MotionEvent.ACTION_DOWN) Action.DROP else Action.CANCEL
    }
}

internal fun Window.protectInput() {
    addFlags(WindowManager.LayoutParams.FLAG_SECURE)
    if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.S) {
        try {
            setHideOverlayWindows(true)
        } catch (_: SecurityException) {
            // Retain the event filter even if a device disallows hiding overlays.
        }
    }
    val original = checkNotNull(callback)
    callback = object : Window.Callback by original {
        private val guard = TouchGuard()
        override fun dispatchTouchEvent(event: MotionEvent): Boolean {
            when (guard.check(event.actionMasked, event.flags)) {
                TouchGuard.Action.FORWARD -> return original.dispatchTouchEvent(event)
                TouchGuard.Action.CANCEL -> {
                    val cancel = MotionEvent.obtain(event)
                    try {
                        cancel.action = MotionEvent.ACTION_CANCEL
                        original.dispatchTouchEvent(cancel)
                    } finally { cancel.recycle() }
                }
                TouchGuard.Action.DROP -> Unit
            }
            return true
        }
    }
}

// Android dialogs have their own window, separate from the Activity.
internal fun AlertDialog.Builder.showProtected(): AlertDialog = create().also { dialog ->
    checkNotNull(dialog.window).protectInput()
    dialog.show()
}
