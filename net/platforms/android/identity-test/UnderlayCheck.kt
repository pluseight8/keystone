// SPDX-License-Identifier: Apache-2.0 OR MIT
package org.keystone.identitytest

import org.keystone.net.UnderlayTracker
import org.keystone.net.UnderlayTracker.Change
import org.keystone.net.MatchingRoute
import org.keystone.net.SourceAddress
import org.keystone.net.coversContact
import org.keystone.net.VpnProtection
import org.keystone.net.VpnProtection.State
import java.net.InetAddress

private fun checkContacts() {
    // Numeric literals only. The instrumentation has no network permission.
    fun ip(value: String) = InetAddress.getByName(value)
    val v4 = ip("192.0.2.10")
    val v6 = ip("2001:db8::10")
    val local4 = SourceAddress(ip("192.0.2.1"), 24, true)
    val local6 = SourceAddress(ip("2001:db8::1"), 64, true)
    val default = MatchingRoute(0, true)
    val excluded = MatchingRoute(24, false)
    val sources = listOf(local4, local6)
    for (destination in listOf(v4, v6)) {
        check(coversContact(destination, sources, listOf(default)))
        check(!coversContact(destination, sources, emptyList()))
        for (ready in listOf(false, true)) {
            val local = SourceAddress(destination, if (destination == v4) 24 else 64, ready)
            check(!coversContact(destination, sources + local, listOf(default)))
        }
        check(!coversContact(destination, emptyList(), listOf(default)))
        check(!coversContact(destination, sources, listOf(default, excluded)))
        check(!coversContact(destination, sources, listOf(excluded, default, MatchingRoute(24, true))))
        check(coversContact(destination, sources, listOf(excluded, MatchingRoute(32, true))))
    }
    // Mixed primary/backup. The IPv4 route and IPv6 source cannot be joined.
    check(!coversContact(v4, listOf(local6), listOf(default)))
    check(!coversContact(v6, listOf(local4), listOf(default)))
    check(coversContact(v6, listOf(local6), listOf(default)))
    check(!coversContact(v6, listOf(local4, local6.copy(ready = false)), listOf(default)))
    check(!coversContact(v4, listOf(local4.copy(ready = false), local6), listOf(default)))
    check(coversContact(v6, listOf(local6, local6.copy(address = ip("2001:db8::2"), ready = false)), listOf(default)))
    check(local6 != local6.copy(prefixLength = 48))
    for (value in listOf("0.0.0.0", "127.0.0.1", "169.254.1.2", "224.0.0.1", "255.255.255.255",
                         "::", "::1", "fe80::1", "ff02::1")) {
        val address = ip(value)
        check(!coversContact(address, sources, listOf(default)))
        check(!coversContact(if (':' in value) v6 else v4, listOf(SourceAddress(address, 24, true)), listOf(default)))
    }
}

// Uses the production selection and retry logic without any real network.
// AOSP tests separately exercise the framework and the protected sockets.
private fun checkVpnProtection() {
    for ((always, blocks, expected) in listOf(
            Triple(false, false, State.OFF), Triple(true, false, State.ALWAYS_ON),
            Triple(true, true, State.LOCKDOWN), Triple(false, true, State.UNKNOWN))) {
        val sample = VpnProtection.read(true, false, 100L, { always }, { blocks })
        check(sample.internet && !sample.watching)
        check(sample.current(99) == State.UNKNOWN)
        check(sample.current(100) == expected)
        check(sample.current(5_099) == expected)
        check(sample.current(5_100) == State.UNKNOWN)
    }
    val unavailable = VpnProtection.read(false, true, 50L, { throw SecurityException() }, { true })
    check(unavailable.current(50) == State.UNKNOWN && !unavailable.internet && unavailable.watching)
    check(VpnProtection.read(true, true, 50L, { true }, { error("service unavailable") })
        .current(50) == State.UNKNOWN)
}

internal fun checkUnderlay() {
    checkVpnProtection()
    checkContacts()
    val paths = UnderlayTracker<String>()
    var calls = 0
    fun unavailable(): Unit {
        calls++
        throw IllegalStateException()
    }
    check(!paths.ensureRegistered(0, ::unavailable))
    check(paths.update("wifi") { error("unregistered") } == Change.UNCHANGED)
    check(!paths.ensureRegistered(1_999, ::unavailable) && calls == 1)
    check(!paths.ensureRegistered(2_000, ::unavailable) && calls == 2)
    check(!paths.ensureRegistered(5_999, ::unavailable) && calls == 2)
    check(paths.ensureRegistered(6_000) { calls++ })
    check(paths.ensureRegistered(8_000) { calls++ } && calls == 3)
    check(paths.update(null) { error("already empty") } == Change.UNCHANGED)
    check(paths.update("wifi") { it == "wifi" } == Change.APPLIED)
    val first = requireNotNull(paths.selected)
    check(paths.update("wifi") { error("cost change") } == Change.UNCHANGED)
    check(paths.selected == first)

    var retired = false
    check(paths.update("mobile") {
        retired = paths.selected == null && paths.generation > first.generation
        false
    } == Change.REJECTED)
    check(retired && paths.selected == null)
    check(paths.update("mobile") { throw SecurityException() } == Change.REJECTED)
    check(paths.selected == null)
    check(paths.update("mobile") { true } == Change.APPLIED)
    val next = requireNotNull(paths.selected)
    check(next.path == "mobile" && next.generation > first.generation)

    check(paths.update(null) { false } == Change.REJECTED)
    check(paths.selected == null)
    check(paths.update(null) { it == null } == Change.APPLIED)
    check(paths.update(null) { error("already cleared") } == Change.UNCHANGED)
    check(paths.update("wifi") { true } == Change.APPLIED)
    check(requireNotNull(paths.selected).generation > next.generation)

    var stops = 0
    paths.close { stops++; throw IllegalArgumentException() }
    paths.close { stops++ }
    check(stops == 1 && paths.selected == null)
    check(!paths.ensureRegistered(100_000) { calls++ } && calls == 3)
    check(paths.update("wifi") { true } == Change.UNCHANGED)

    val capped = UnderlayTracker<String>()
    calls = 0
    for (t in listOf(0L, 2_000L, 6_000L, 14_000L, 30_000L, 62_000L, 122_000L)) {
        check(!capped.ensureRegistered(t, ::unavailable))
    }
    check(calls == 7)
    check(!capped.ensureRegistered(181_999) { error("early retry") })
    check(capped.ensureRegistered(182_000) { calls++ } && calls == 8)
}
