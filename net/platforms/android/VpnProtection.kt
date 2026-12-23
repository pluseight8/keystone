// SPDX-License-Identifier: Apache-2.0 OR MIT
package org.keystone.net

import java.io.Closeable
import java.net.InetAddress
import java.util.concurrent.Executor
import java.util.concurrent.atomic.AtomicInteger

// The native client leaves its slot before its tasks stop. The Android TUN
// can still be open then. Count queued stops across service recreation.
internal class VpnShutdown(private val worker: Executor) {
    companion object { const val STATUS = "Disconnecting" }

    private val stops = AtomicInteger()
    val pending: Boolean get() = stops.get() != 0

    fun status(readNative: () -> String): String = if (pending) STATUS else readNative()

    fun enqueue(guard: Closeable?, stop: () -> Unit) {
        stops.incrementAndGet()
        worker.execute {
            try {
                guard.use { stop() }
            } finally {
                stops.decrementAndGet()
            }
        }
    }
}

/** Android policy belongs to this VPN service and user, independently of exit reachability. */
internal class VpnProtection private constructor(
    val internet: Boolean, val watching: Boolean, private val sampledAt: Long, private val state: State
) {
    enum class State { UNKNOWN, OFF, ALWAYS_ON, LOCKDOWN }

    // A suspended or delayed service must not leave an old positive indicator on screen.
    fun current(now: Long): State =
        if (now >= sampledAt && now - sampledAt < 5_000L) state else State.UNKNOWN

    companion object {
        fun read(internet: Boolean, watching: Boolean, now: Long,
                 alwaysOn: () -> Boolean, lockdown: () -> Boolean): VpnProtection =
            VpnProtection(internet, watching, now, policy(alwaysOn, lockdown))

        internal fun policy(alwaysOn: () -> Boolean, lockdown: () -> Boolean): State =
            try {
                val managed = alwaysOn()
                val blocked = lockdown()
                when {
                    // The two Android calls can straddle a policy change.
                    blocked && !managed -> State.UNKNOWN
                    blocked -> State.LOCKDOWN
                    managed -> State.ALWAYS_ON
                    else -> State.OFF
                }
            } catch (_: RuntimeException) {
                State.UNKNOWN
            }
    }
}

// Bound to one service session on the main looper. A dismissed or stale
// screen must never be able to stop a replacement connection, even when
// both sessions use the same saved profile.
internal class SessionDisconnect(alwaysOn: () -> Boolean, lockdown: () -> Boolean, stop: () -> Unit) {
    private class Target(val alwaysOn: () -> Boolean, val lockdown: () -> Boolean, val stop: () -> Unit)
    private var target: Target? = Target(alwaysOn, lockdown, stop)

    fun request(): Boolean {
        val shown = target ?: return false
        if (VpnProtection.policy(shown.alwaysOn, shown.lockdown) != VpnProtection.State.OFF ||
            target !== shown) return false
        close()
        shown.stop()
        return true
    }

    // Drop all service references when Android stops or revokes the VPN.
    fun close() { target = null }
}

/** What Android currently lists for the default VPN. No traffic or resolver lookups. */
internal class VpnRoutes(
    val ipv4: Boolean, val ipv6: Boolean, val dns: Boolean, val privateDns: Boolean
) {
    data class Route(val addressBits: Int, val prefixLength: Int, val forwards: Boolean)
    enum class Report { UNAVAILABLE, MISMATCH, PRIVATE_DNS, MATCH }

    companion object {
        fun report(routes: VpnRoutes?): Report = when {
            routes == null -> Report.UNAVAILABLE
            !routes.ipv4 || !routes.ipv6 || !routes.dns -> Report.MISMATCH
            routes.privateDns -> Report.PRIVATE_DNS
            else -> Report.MATCH
        }

        // The worker can report its own TUN stopped, but it cannot say
        // whether Android still sends all traffic to that interface.
        fun recoveryLabel(state: String, report: Report): String = when {
            report == Report.MATCH -> state
            state == "Authenticated internet exit" -> "Exit authenticated · check VPN routes"
            state == "Recovering · internet traffic blocked" -> "Recovering · check VPN routes"
            state == "Tunnel unavailable · internet traffic blocked" -> "Tunnel unavailable · check VPN routes"
            else -> state
        }

        fun compare(assigned: List<InetAddress>, resolvers: List<InetAddress>,
                    sources: List<SourceAddress>, routes: List<Route>,
                    listedDns: List<InetAddress>, privateDns: Boolean): VpnRoutes {
            fun matches(bits: Int): Boolean {
                val expected = assigned.singleOrNull { it.address.size * 8 == bits } ?: return false
                // Link-local addresses, including those added by the kernel, cannot
                // satisfy a comparison against the assigned tunnel address.
                val address = sources.singleOrNull { it.address == expected }
                // A more specific route takes precedence over the default. Keystone
                // installs no exceptions, including for its DNS servers. Additional
                // on-link routes are fine when they still forward on the VPN.
                val family = routes.filter { it.addressBits == bits }
                return address?.prefixLength == bits && address.ready &&
                    family.count { it.prefixLength == 0 } == 1 && family.all { it.forwards }
            }
            return VpnRoutes(matches(32), matches(128), resolvers.isNotEmpty() &&
                resolvers.size == listedDns.size && listedDns.toSet() == resolvers.toSet(), privateDns)
        }
    }
}

// An authenticated exit is independent of Android's current default route.
// Include the report in notification equality so losing a route revokes the
// lock icon even if the same authenticated transport survives.
@ConsistentCopyVisibility
internal data class VpnNotice private constructor(val state: String, val routes: VpnRoutes.Report?) {
    val verified: Boolean get() = when (state) {
        "Authenticated internet exit" -> routes == VpnRoutes.Report.MATCH
        "Authenticated peer route" -> routes == null
        else -> false
    }

    companion object {
        fun forState(state: String, internet: Boolean, routes: VpnRoutes?): VpnNotice = when (state) {
            "Authenticated internet exit" -> if (internet) VpnNotice(state, VpnRoutes.report(routes))
                else VpnNotice("Session status unavailable", null)
            "Authenticated peer route" -> if (!internet) VpnNotice(state, null)
                else VpnNotice("Session status unavailable", null)
            else -> VpnNotice(VpnRoutes.recoveryLabel(state, VpnRoutes.report(routes)), null)
        }
    }
}

// All calls run on the main looper. Never combine a previous default's
// addresses with the new default's VPN capabilities or blocked status.
internal class DefaultVpnRoutes<N : Any> {
    private var current: N? = null
    private var owned = false
    private var allowed = false
    private var link: VpnRoutes? = null
    val routes: VpnRoutes? get() = if (owned && allowed) link else null

    fun available(network: N) {
        current = network
        owned = false
        allowed = false
        link = null
    }

    fun ownership(network: N, matches: Boolean) {
        if (network != current) return
        owned = matches
        if (!matches) link = null
    }

    fun properties(network: N, value: VpnRoutes?) {
        if (network == current && owned) link = value
    }

    fun blocked(network: N, value: Boolean) {
        if (network == current) allowed = !value
    }

    fun lost(network: N) {
        if (network != current) return
        current = null
        owned = false
        allowed = false
        link = null
    }
}

// Each visible chooser captures one reference, including when both the
// Activity and Quick Settings are open. Never persist this session override.
internal class SessionModes(initial: String, private val options: List<String>) {
    class Choice(val mode: String)
    var choice = Choice(initial)
        private set

    fun change(previous: Choice, mode: String, permitted: () -> Boolean): Boolean {
        if (previous !== choice || mode !in options || !permitted()) return false
        choice = Choice(mode)
        return true
    }
}

// A Quick Settings dialog can outlive the tile's binding. Limit it to one
// choice of one live session, even if the same mode is selected again.
internal class TileSelection(private val shown: SessionModes.Choice, private val openedMs: Long) {
    fun current(choice: SessionModes.Choice?, nowMs: Long, unlocked: Boolean): Boolean =
        unlocked && choice === shown && nowMs - openedMs in 0L until 120_000L
}
