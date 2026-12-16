// SPDX-License-Identifier: Apache-2.0 OR MIT
package org.keystone.net

import android.app.AlertDialog
import android.os.Build
import android.view.MotionEvent
import android.view.Window
import android.view.WindowManager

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
    checkNotNull(dialog.window).apply {
        addFlags(WindowManager.LayoutParams.FLAG_SECURE)
        protectInput()
    }
    dialog.show()
}
