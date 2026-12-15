// SPDX-License-Identifier: Apache-2.0 OR MIT
package org.keystone.identitytest

import org.keystone.net.UnderlayTracker
import org.keystone.net.UnderlayTracker.Change

// Uses the production selection and retry logic without any real network.
// AOSP tests separately exercise the framework and the protected sockets.
internal fun checkUnderlay() {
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
