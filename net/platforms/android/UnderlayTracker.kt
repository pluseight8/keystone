// SPDX-License-Identifier: Apache-2.0 OR MIT
package org.keystone.net

// Only the service looper mutates this state. The transport threads may
// read the immutable selection before and after binding a protected socket.
internal class UnderlayTracker<P : Any> {
    data class Selection<P>(val path: P, val generation: Long)
    enum class Change { UNCHANGED, APPLIED, REJECTED }

    @Volatile var selected: Selection<P>? = null
        private set
    var generation = 0L
        private set
    private var registered = false
    private var closed = false
    private var retryAt = 0L
    private var delay = 2_000L
    private var rejected = false

    fun ensureRegistered(now: Long, register: () -> Unit): Boolean {
        if (closed || registered || now < retryAt) return registered
        try {
            register()
            registered = true
        } catch (_: RuntimeException) {
            // Android may temporarily refuse new callback registrations.
            retryAt = now + delay
            delay = (delay * 2).coerceAtMost(60_000L)
        }
        return registered
    }

    fun update(path: P?, apply: (P?) -> Boolean): Change {
        if (!registered || closed || (!rejected && selected?.path == path)) return Change.UNCHANGED
        selected = null
        generation++
        // A failed switch must invalidate the previous generation. Retry
        // even when the next choice is empty, to clear stale OS metadata.
        rejected = try { !apply(path) } catch (_: RuntimeException) { true }
        if (rejected) return Change.REJECTED
        selected = path?.let { Selection(it, generation) }
        return Change.APPLIED
    }

    fun close(unregister: () -> Unit) {
        closed = true
        selected = null
        if (!registered) return
        registered = false
        try {
            unregister()
        } catch (_: RuntimeException) {
            // A dropped callback must not interrupt TUN and worker teardown.
        }
    }
}
