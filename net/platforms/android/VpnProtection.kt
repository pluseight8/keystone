// SPDX-License-Identifier: Apache-2.0 OR MIT
package org.keystone.net

import java.net.InetAddress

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
                 alwaysOn: () -> Boolean, lockdown: () -> Boolean): VpnProtection {
            val state = try {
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
            return VpnProtection(internet, watching, now, state)
        }
    }
}

/** What Android currently lists for the default VPN. No traffic or resolver lookups. */
internal class VpnRoutes(
    val ipv4: Boolean, val ipv6: Boolean, val dns: Boolean, val privateDns: Boolean
) {
    data class DefaultRoute(val addressBits: Int, val forwards: Boolean)

    companion object {
        fun compare(assigned: List<InetAddress>, resolvers: List<InetAddress>,
                    sources: List<SourceAddress>, defaults: List<DefaultRoute>,
                    listedDns: List<InetAddress>, privateDns: Boolean): VpnRoutes {
            fun matches(bits: Int): Boolean {
                val expected = assigned.singleOrNull { it.address.size * 8 == bits } ?: return false
                // Link-local addresses, including those added by the kernel, cannot
                // satisfy a comparison against the assigned tunnel address.
                val address = sources.singleOrNull { it.address == expected }
                return address?.prefixLength == bits && address.ready &&
                    defaults.singleOrNull { it.addressBits == bits }?.forwards == true
            }
            return VpnRoutes(matches(32), matches(128), resolvers.isNotEmpty() &&
                resolvers.size == listedDns.size && listedDns.toSet() == resolvers.toSet(), privateDns)
        }
    }
}
