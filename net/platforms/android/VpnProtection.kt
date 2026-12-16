// SPDX-License-Identifier: Apache-2.0 OR MIT
package org.keystone.net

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
