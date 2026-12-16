// SPDX-License-Identifier: Apache-2.0 OR MIT
package org.keystone.net

import java.net.InetAddress

internal fun InetAddress.usableUnicast(): Boolean =
    !isAnyLocalAddress && !isLoopbackAddress && !isMulticastAddress &&
        !isLinkLocalAddress && hostAddress != "255.255.255.255"

internal data class MatchingRoute(val prefixLength: Int, val forwards: Boolean)

// Power, screen and mode changes need fresh worker policy, but do not
// imply a new network or a change in its metering.
internal data class UnderlayUpdate(val generation: Long, val metered: Boolean, val json: String) {
    fun reportsCostSince(previous: UnderlayUpdate?): Boolean =
        previous == null || generation != previous.generation || metered != previous.metered
}

// Ignore lease timestamps and unrelated flags when deciding whether a
// protected socket needs a new binding. Keep all addresses for local checks.
internal data class SourceAddress(val address: InetAddress, val prefixLength: Int, val ready: Boolean) {
    fun serves(destination: InetAddress): Boolean =
        ready && address.javaClass == destination.javaClass && address.usableUnicast()
}

// Check one pinned contact at a time. A backup of the other IP family
// cannot supply the source address for this destination's route.
internal fun coversContact(destination: InetAddress, sources: List<SourceAddress>,
                           matches: List<MatchingRoute>): Boolean {
    if (!destination.usableUnicast() || sources.any { it.address == destination } ||
        sources.none { it.serves(destination) }) return false
    val longest = matches.maxOfOrNull { it.prefixLength } ?: return false
    // A default route cannot undo an exclusion. Fail closed on a tie.
    return matches.none { it.prefixLength == longest && !it.forwards }
}

// Only the service looper mutates this state. The transport threads may
// read the immutable selection before and after binding a protected socket.
internal class UnderlayTracker<P : Any> {
    data class Selection<P>(val path: P, val generation: Long)
    enum class Change { UNCHANGED, APPLIED, REJECTED }

    @Volatile var selected: Selection<P>? = null
        private set
    var generation = 0L
        private set
    private val registration = CallbackRegistration()
    private var rejected = false

    fun ensureRegistered(now: Long, register: () -> Unit) = registration.ensureRegistered(now, register)

    fun update(path: P?, apply: (P?) -> Boolean): Change {
        if (!registration.registered || (!rejected && selected?.path == path)) return Change.UNCHANGED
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
        selected = null
        registration.close(unregister)
    }
}

// Registrations have separate retry clocks and stop permanently on close.
// All calls run on the Android service looper.
internal class CallbackRegistration {
    var registered = false
        private set
    private var closed = false
    private var retryAt = 0L
    private var delay = 2_000L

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

    fun close(unregister: () -> Unit) {
        closed = true
        if (!registered) return
        registered = false
        try {
            unregister()
        } catch (_: RuntimeException) {
            // A dropped callback must not interrupt TUN and worker teardown.
        }
    }
}
