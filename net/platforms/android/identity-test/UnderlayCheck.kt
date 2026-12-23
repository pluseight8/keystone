// SPDX-License-Identifier: Apache-2.0 OR MIT
package org.keystone.identitytest

import org.keystone.net.UnderlayTracker
import org.keystone.net.CallbackRegistration
import org.keystone.net.VpnNotice
import org.keystone.net.UnderlayTracker.Change
import org.keystone.net.UnderlayUpdate
import org.keystone.net.MatchingRoute
import org.keystone.net.SourceAddress
import org.keystone.net.coversContact
import org.keystone.net.VpnProtection
import org.keystone.net.VpnProtection.State
import org.keystone.net.VpnRoutes
import org.keystone.net.DefaultVpnRoutes
import org.keystone.net.VpnRoutes.Route
import org.keystone.net.SessionModes
import org.keystone.net.SessionDisconnect
import org.keystone.net.TileSelection
import org.keystone.net.VpnShutdown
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

private fun checkDisconnect() {
    var always = false
    var blocked = false
    var reads = 0
    var stops = 0
    fun bind() = SessionDisconnect({ ++reads; always }, { ++reads; blocked }) { ++stops }
    val previous = bind()
    previous.close()
    val live = bind()
    check(!previous.request() && reads == 0)
    // No cached UI value can authorize a stop after a policy change.
    always = true
    check(!live.request())
    blocked = true
    check(!live.request())
    always = false
    check(!live.request() && reads == 6 && stops == 0)
    blocked = false
    check(live.request() && stops == 1)
    check(!live.request() && reads == 8 && stops == 1)
    live.close()
    check(!SessionDisconnect({ throw SecurityException() }, { false }) { ++stops }.request())
    check(!SessionDisconnect({ false }, { error("unavailable") }) { ++stops }.request())
    lateinit var stale: SessionDisconnect
    stale = SessionDisconnect({ false }, { stale.close(); false }) { ++stops }
    check(!stale.request() && stops == 1)
    lateinit var nested: SessionDisconnect
    nested = SessionDisconnect({ false }, { false }) {
        check(!nested.request())
        ++stops
    }
    check(nested.request() && stops == 2)
}

private fun checkNotices() {
    val exit = "Authenticated internet exit"
    val peer = "Authenticated peer route"
    val reports = (0..15).map { bits ->
        VpnRoutes(bits and 1 != 0, bits and 2 != 0, bits and 4 != 0, bits and 8 != 0)
    } + null
    val good = VpnNotice.forState(exit, true, reports[7])
    check(good.verified && good.routes == VpnRoutes.Report.MATCH)
    for ((index, report) in reports.withIndex()) {
        val shown = VpnNotice.forState(exit, true, report)
        check(shown.verified == (index == 7))
        check((shown == good) == (index == 7))
        check(shown.routes == VpnRoutes.report(report))
        val expectedTitle = if (index == 7) exit else "Exit authenticated · check VPN routes"
        check(VpnRoutes.recoveryLabel(exit, VpnRoutes.report(report)) == expectedTitle)
        check(VpnNotice.forState(peer, false, report).verified)
        check(!VpnNotice.forState(peer, true, report).verified)
        check(!VpnNotice.forState(exit, false, report).verified)
        for (stage in listOf("Recovering", "Tunnel unavailable")) {
            val blocked = "$stage · internet traffic blocked"
            val status = if (index == 7) blocked else "$stage · check VPN routes"
            check(VpnRoutes.recoveryLabel(blocked, VpnRoutes.report(report)) == status)
            val notice = VpnNotice.forState(blocked, true, report)
            check(!notice.verified && notice.state == status)
        }
        for (state in listOf("Starting", "Stopped", "Recovering", "Interface stopped", "Reconnecting to exit",
                             "Session status unavailable", VpnShutdown.STATUS, "unknown")) {
            for (internet in listOf(true, false)) {
                val inactive = VpnNotice.forState(state, internet, report)
                check(!inactive.verified && inactive.routes == null && inactive.state == state)
            }
        }
    }
    val observer = DefaultVpnRoutes<Int>()
    fun notice() = VpnNotice.forState(exit, true, observer.routes)
    observer.available(10)
    observer.ownership(10, true)
    observer.properties(10, reports[7])
    observer.blocked(10, false)
    check(notice() == good)
    observer.blocked(10, true)
    check(!notice().verified)
    observer.blocked(10, false)
    check(notice() == good)
    observer.properties(10, reports[15])
    check(notice().routes == VpnRoutes.Report.PRIVATE_DNS && !notice().verified)
    observer.properties(10, reports[6])
    check(notice().routes == VpnRoutes.Report.MISMATCH && !notice().verified)
    observer.available(11)
    observer.properties(10, reports[7])
    observer.blocked(10, false)
    check(notice().routes == VpnRoutes.Report.UNAVAILABLE && !notice().verified)
    observer.ownership(11, true)
    observer.properties(11, reports[7])
    observer.blocked(11, false)
    check(notice() == good)
    observer.lost(11)
    check(!notice().verified)
}

private fun checkRegistrationLifetime() {
    val routes = CallbackRegistration()
    val underlay = UnderlayTracker<Int>()
    var attempts = 0
    var stops = 0
    check(underlay.ensureRegistered(0) {})
    // Failed route subscriptions must never cancel the transport subscription.
    for (now in listOf(0L, 2_000L, 6_000L, 14_000L, 30_000L, 62_000L, 122_000L)) {
        if (now > 0) check(!routes.ensureRegistered(now - 1) { attempts++ })
        check(!routes.ensureRegistered(now) { attempts++; throw SecurityException() })
        check(!routes.registered)
        check(underlay.ensureRegistered(now) { error("duplicate subscription") })
    }
    check(attempts == 7 && routes.ensureRegistered(182_000) { attempts++ })
    check(routes.ensureRegistered(183_000) { attempts++ } && attempts == 8)
    check(underlay.update(1) { true } == Change.APPLIED)
    routes.close { stops++; throw SecurityException() }
    routes.close { stops++ }
    check(stops == 1 && !routes.registered && underlay.selected?.path == 1)
    check(!routes.ensureRegistered(250_000) { attempts++ } && attempts == 8)
    underlay.close { stops++ }
    check(stops == 2)
}

private fun checkSessionRoutes() {
    val v4 = InetAddress.getByName("10.77.0.2")
    val v6 = InetAddress.getByName("fd42:77::2")
    val one = InetAddress.getByName("10.77.0.10")
    val two = InetAddress.getByName("fd42:77::10")
    val sources = listOf(SourceAddress(v4, 32, true), SourceAddress(v6, 128, true))
    val routes = listOf(Route(32, 0, true), Route(128, 0, true))
    val resolvers = listOf(one, two)
    fun view(assigned: List<SourceAddress> = sources, table: List<Route> = routes,
             dns: List<InetAddress> = resolvers, privateDns: Boolean = false) =
        VpnRoutes.compare(listOf(v4, v6), resolvers, assigned, table, dns, privateDns)

    val both = view(sources.reversed(), routes.reversed(), resolvers.reversed())
    check(both.ipv4 && both.ipv6 && both.dns && !both.privateDns)
    val private = view(privateDns = true)
    check(private.ipv4 && private.ipv6 && private.dns && private.privateDns)
    check(VpnRoutes.report(null) == VpnRoutes.Report.UNAVAILABLE)
    check(VpnRoutes.report(both) == VpnRoutes.Report.MATCH)
    check(VpnRoutes.report(private) == VpnRoutes.Report.PRIVATE_DNS)
    for (valid in 0..6) {
        val mismatch = VpnRoutes(valid and 1 != 0, valid and 2 != 0, valid and 4 != 0, valid == 6)
        check(VpnRoutes.report(mismatch) == VpnRoutes.Report.MISMATCH)
    }
    val observed = DefaultVpnRoutes<Int>()
    observed.available(1)
    observed.ownership(1, true)
    observed.properties(1, both)
    check(observed.routes == null)
    observed.blocked(1, false)
    check(observed.routes === both)
    observed.blocked(1, true)
    check(observed.routes == null)
    observed.properties(1, private)
    observed.blocked(1, false)
    check(observed.routes === private)
    observed.available(2)
    observed.blocked(2, false)
    observed.ownership(1, true)
    observed.properties(1, both)
    observed.blocked(1, false)
    check(observed.routes == null)
    observed.properties(2, both)
    observed.ownership(2, true)
    check(observed.routes == null)
    observed.properties(2, both)
    observed.lost(1)
    check(observed.routes === both)
    observed.ownership(2, false)
    observed.ownership(2, true)
    check(observed.routes == null)
    observed.properties(2, both)
    observed.properties(2, null)
    check(observed.routes == null)
    observed.properties(2, both)
    observed.lost(2)
    observed.ownership(2, true)
    observed.properties(2, both)
    observed.blocked(2, false)
    check(observed.routes == null)
    check(!view(dns = emptyList()).dns && !view(dns = listOf(two, two)).dns)
    check(!view(dns = listOf(two)).dns && !view(dns = listOf(two, v4)).dns)
    check(!view(dns = resolvers + v4).dns)
    for (i in sources.indices) {
        val other = 1 - i
        val address = sources[i]
        val default = routes[i]
        for (prefix in listOf(1, default.addressBits / 2, default.addressBits)) {
            val specific = default.copy(prefixLength = prefix)
            check(VpnRoutes.report(view(table = routes + specific)) == VpnRoutes.Report.MATCH)
            val excluded = specific.copy(forwards = false)
            for (table in listOf(routes + excluded, listOf(excluded) + routes, routes + specific + excluded)) {
                val report = view(table = table)
                check(report.ipv4 == (i == 1) && report.ipv6 == (i == 0))
                val notice = VpnNotice.forState("Authenticated internet exit", true, report)
                check(!notice.verified && notice.routes == VpnRoutes.Report.MISMATCH)
            }
        }
        for (changed in listOf(
                view(listOf(sources[other])),
                view(listOf(sources[other], address.copy(ready = false))),
                view(listOf(sources[other], address.copy(prefixLength = 24))),
                view(listOf(sources[other], address.copy(address = resolvers[i]))),
                view(sources + address),
                view(table = listOf(routes[other])),
                view(table = listOf(routes[other], default.copy(forwards = false))),
                view(table = routes + default.copy(forwards = false)),
                view(table = routes + default))) {
            check(changed.ipv4 == (i == 1) && changed.ipv6 == (i == 0) && changed.dns)
        }
    }
}

private fun checkSessionModes() {
    val options = listOf("Normal", "Economy", "Low Latency")
    val live = SessionModes("Normal", options)
    val original = live.choice
    val later = SessionModes("Normal", options)
    val picker = TileSelection(original, 10_000L)
    check(picker.current(live.choice, 10_000L, true))
    check(picker.current(live.choice, 60_592L, true))
    check(picker.current(live.choice, 129_999L, true))
    check(!picker.current(live.choice, 130_000L, true))
    check(!picker.current(live.choice, 9_999L, true))
    check(!picker.current(live.choice, 20_000L, false))
    check(!picker.current(null, 20_000L, true))
    check(!picker.current(later.choice, 20_000L, true))
    check(!later.change(original, "Low Latency") { error("wrong session") })
    check(!live.change(original, "Other") { error("invalid mode") })
    check(!live.change(SessionModes.Choice("Normal"), "Economy") { true })
    check(!live.change(original, "Economy") { false })
    check(live.choice === original)
    check(live.change(original, "Economy") { true })
    check(!live.change(original, "Low Latency") { true })
    check(live.choice.mode == "Economy")
    check(live.change(live.choice, "Normal") { true })
    check(!live.change(original, "Low Latency") { error("stale choice") })
    check(live.change(live.choice, "Low Latency") { true })
    check(live.choice.mode == "Low Latency" && later.choice.mode == "Normal")
    check(live.change(live.choice, "Normal") { true })
    check(!picker.current(live.choice, 20_000L, true))
}

private fun checkNetworkCostEvents() {
    val awake = UnderlayUpdate(1L, false, """{"interactive":true}""")
    val asleep = awake.copy(json = """{"interactive":false}""")
    check(awake.reportsCostSince(null))
    check(awake != asleep)
    check(!awake.reportsCostSince(awake))
    check(!asleep.reportsCostSince(awake))
    check(!awake.reportsCostSince(asleep))
    val metered = asleep.copy(metered = true)
    check(metered.reportsCostSince(asleep) && asleep.reportsCostSince(metered))
    check(!metered.copy(json = """{"session_mode":"Economy"}""").reportsCostSince(metered))
    check(metered.copy(generation = 2L).reportsCostSince(metered))
}

private fun checkShutdown() {
    val queue = java.util.ArrayDeque<Runnable>()
    val shutdown = VpnShutdown { queue.addLast(it) }
    var native = "Authenticated internet exit"
    var closed = false
    fun closing() {
        check(shutdown.pending)
        check(shutdown.status { error("read native state during VPN shutdown") } == "Disconnecting")
    }
    check(shutdown.status { native } == native)
    val guard = java.io.Closeable {
        check(native == "Stopped" && !closed)
        closing()
        closed = true
    }
    shutdown.enqueue(guard) {
        closing()
        native = "Stopped"
        closing()
    }
    closing()
    check(!closed)
    queue.removeFirst().run()
    check(closed && !shutdown.pending && shutdown.status { native } == "Stopped")

    // A previous service completing its stop cannot enable a new start
    // while a later release is already queued on the same worker.
    shutdown.enqueue(null) { closing() }
    shutdown.enqueue(null) { closing() }
    queue.removeFirst().run()
    closing()
    queue.removeFirst().run()
    check(!shutdown.pending && queue.isEmpty())
    closed = false
    val failed = IllegalStateException("stop")
    shutdown.enqueue(guard) { throw failed }
    check(runCatching { queue.removeFirst().run() }.exceptionOrNull() === failed)
    check(closed && !shutdown.pending)
    native = "Recovering"
    check(shutdown.status { native } == native)
}

internal fun checkUnderlay() {
    checkShutdown()
    checkNetworkCostEvents()
    checkSessionModes()
    checkVpnProtection()
    checkDisconnect()
    checkSessionRoutes()
    checkNotices()
    checkRegistrationLifetime()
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
