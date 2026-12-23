// SPDX-License-Identifier: Apache-2.0 OR MIT
package org.keystone.identitytest

import android.app.Activity
import android.app.Instrumentation
import android.content.Context
import android.content.res.AssetFileDescriptor
import android.os.Bundle
import android.os.CancellationSignal
import android.os.OperationCanceledException
import android.os.ParcelFileDescriptor
import android.text.SpannableStringBuilder
import android.view.MotionEvent
import org.json.JSONArray
import org.json.JSONObject
import org.keystone.net.DeviceKey
import org.keystone.net.DocumentIo
import org.keystone.net.diagnosticDocument
import org.keystone.net.ScreenDraft
import org.keystone.net.TouchGuard
import org.keystone.net.VpnPeerChoice
import org.keystone.net.VpnProfile
import org.keystone.net.VpnShutdown
import org.keystone.net.connectionLimit
import org.keystone.net.readDocument
import java.io.ByteArrayInputStream
import java.io.EOFException
import java.io.File
import java.io.InputStream
import java.security.KeyStore
import java.security.MessageDigest
import java.util.concurrent.CountDownLatch
import java.util.concurrent.FutureTask
import java.util.concurrent.TimeUnit
import javax.crypto.AEADBadTagException

internal fun checkDiagnosticDocument() {
    val path = JSONObject().put("count", 2).put("jitter_ms", 1.5).put("p50_ms", 1)
        .put("p95_ms", 2).put("p99_ms", 2).put("address", "private").put("contact_index", 42)
    val metrics = JSONObject().put("schema", 1).put("profile", "Normal").put("underlay", "Wifi")
        .put("clock_status", "ok").put("metered", false).put("internet_profile", true)
        .put("neighbor_reachable", true).put("exit_verified", true).put("external_reply", true)
        .put("own_bytes", 1L shl 33).put("transit_bytes", 0).put("overhead_bytes", 100)
        .put("route_check_bytes", 80).put("rtt", path).put("contact", "private").put("peer_id", 21)
    val sample = JSONObject().put("metrics", metrics).put("requested_mode", "Low Latency")
        .put("tls_contact", 1).put("session_state", "private")
    fun render() = diagnosticDocument(sample, "0.1.56-alpha-test")
    for (mode in VpnProfile.MODES) {
        sample.put("active_mode", mode)
        metrics.put("profile", if (mode == "Low Latency") "Normal" else mode)
        val text = render()
        val report = JSONObject(text)
        check(!text.contains("private"))
        check(report.keys().asSequence().toSet() == setOf(
            "client", "schema", "profile", "underlay", "clock_status", "metered", "internet_profile",
            "neighbor_reachable", "exit_verified", "external_reply", "own_bytes", "transit_bytes",
            "overhead_bytes", "route_check_bytes", "rtt"
        ))
        check(report.getJSONObject("rtt").keys().asSequence().toSet() ==
            setOf("count", "p50_ms", "p95_ms", "p99_ms", "jitter_ms"))
        check(report.getString("profile") == mode && report.getLong("own_bytes") == (1L shl 33))
        check(!report.has("tls_contact") && !report.has("requested_mode"))
    }
    fun rejected(source: JSONObject, key: String, bad: Any) {
        val previous = source.get(key)
        source.put(key, bad)
        check(runCatching { render() }.isFailure)
        source.put(key, previous)
    }
    sample.put("active_mode", "Low Latency")
    metrics.put("profile", "Normal")
    rejected(sample, "active_mode", "private")
    rejected(metrics, "profile", "Economy")
    rejected(metrics, "underlay", "private")
    rejected(metrics, "clock_status", "private")
    rejected(metrics, "own_bytes", "9")
    rejected(metrics, "metered", "true")
    rejected(metrics, "schema", 2)
    rejected(metrics, "rtt", "private")
    rejected(path, "jitter_ms", "private")
    rejected(path, "count", 0)
    metrics.put("rtt", JSONObject.NULL)
    check(JSONObject(render()).get("rtt") === JSONObject.NULL)
}

class IdentityCheck : Instrumentation() {
    private var stage = "sandbox"

    override fun onCreate(arguments: Bundle?) {
        super.onCreate(arguments)
        start()
    }

    override fun onStart() {
        try {
            runChecks(targetContext)
            finish(Activity.RESULT_OK, Bundle().apply { putString("identity", "passed") })
        } catch (_: Exception) {
            // Return a fixed stage name only. Never include a key, ID, blob or exception text.
            finish(Activity.RESULT_CANCELED, Bundle().apply { putString("failed", stage) })
        }
    }

    private inline fun <reified E : Exception> refused(open: () -> ByteArray) {
        val unexpected = try {
            open()
        } catch (failure: Exception) {
            check(failure is E)
            return
        }
        unexpected.fill(0)
        error("Unexpected success")
    }

    private fun checkDraft() {
        val text = StringBuilder("a".repeat(VpnProfile.MAX_FORM_FIELD))
        val input = listOf(text, "", "", "", "", "")
        val draft = ScreenDraft(input, true, true, false, 2)
        text.append('b')
        check(draft.fields == listOf("a".repeat(VpnProfile.MAX_FORM_FIELD), "", "", "", "", ""))
        check(draft.expanded && draft.internet && !draft.nearby && draft.mode == 2)
        check(ScreenDraft(input, true, true, false, 2).fields == null)
        check(ScreenDraft(input.drop(1), true, true, false, 2).fields == null)
        val oversizedDns = "198.51.100.53" + ",".repeat(VpnProfile.MAX_FORM_FIELD)
        check(runCatching {
            VpnProfile.parse(true, "b".repeat(64), "", "192.0.2.1:443",
                "198.51.100.2", "2001:db8::2", oversizedDns)
        }.exceptionOrNull() is IllegalArgumentException)
    }

    private fun checkConsentTouches() {
        val guard = TouchGuard()
        for (mask in listOf(MotionEvent.FLAG_WINDOW_IS_OBSCURED, MotionEvent.FLAG_WINDOW_IS_PARTIALLY_OBSCURED)) {
            check(guard.check(MotionEvent.ACTION_DOWN, mask) == TouchGuard.Action.DROP)
            check(guard.check(MotionEvent.ACTION_UP, 0) == TouchGuard.Action.DROP)
            check(guard.check(MotionEvent.ACTION_DOWN, 0) == TouchGuard.Action.FORWARD)
            check(guard.check(MotionEvent.ACTION_MOVE, mask) == TouchGuard.Action.CANCEL)
            check(guard.check(MotionEvent.ACTION_UP, 0) == TouchGuard.Action.DROP)
            check(guard.check(MotionEvent.ACTION_DOWN, 0) == TouchGuard.Action.FORWARD)
            check(guard.check(MotionEvent.ACTION_UP, mask) == TouchGuard.Action.CANCEL)
            check(guard.check(MotionEvent.ACTION_DOWN, 0) == TouchGuard.Action.FORWARD)
            check(guard.check(MotionEvent.ACTION_UP, 0) == TouchGuard.Action.FORWARD)
        }
    }

    private fun checkInputLimits(code: String, device: String, exit: String) {
        val peer = "KNPPEER1|$exit|192.0.2.1|443"
        for (multi in listOf(false, true)) {
            val limit = if (multi) VpnPeerChoice.MAX_INPUT else VpnProfile.MAX_FORM_FIELD
            val value = if (multi) peer else code
            fun accepted(raw: String) = runCatching {
                if (multi) VpnPeerChoice.parse(raw, device).single()
                else VpnProfile.setupCode(raw, device)
            }.isSuccess
            val field = SpannableStringBuilder().apply { filters = arrayOf(connectionLimit(multi)) }
            field.append(value.padEnd(limit))
            check(accepted(field.toString()))
            field.append(' ')
            check(!accepted(field.toString()))
            for (tail in listOf("  \n$value", " \uD83D\uDD12\n$value")) {
                // Clip ordinary text and a surrogate pair at the filter boundary.
                field.replace(0, field.length, value.padEnd(limit) + tail)
                check(field.length in (limit + 1)..(limit + 2))
                check(field.toString().trim() == value && !accepted(field.toString()))
            }
            field.replace(0, field.length, " $value\r\n")
            check(accepted(field.toString()))
        }
        check(VpnProfile.fieldValue(" $exit ") == exit)
        check(VpnProfile.fieldValue(exit.padEnd(VpnProfile.MAX_FORM_FIELD + 1)) == null)
    }

    private fun checkApproval(ctx: Context) {
        stage = "exit-review"
        val prefs = ctx.getSharedPreferences("peer", Context.MODE_PRIVATE)
        check(prefs.all.isEmpty())
        val device = "a".repeat(64)
        val exit = "b".repeat(64)
        val relay = "c".repeat(64)
        val code = "KNP1|$device|$exit|192.0.2.1|443|198.51.100.2|2001:db8::2|198.51.100.53"
        val profile = VpnProfile.setupCode(code, device)
        checkInputLimits(code, device, exit)
        val form = listOf(exit, profile.endpoint, "", "198.51.100.2", "2001:db8::2", "198.51.100.53")
        check(VpnProfile.parseForm(true, form) == profile)
        check(VpnProfile.parseForm(true, form.toMutableList().apply { set(2, relay) }) == profile.copy(firstHop = relay))
        check(VpnProfile.parseForm(true, form.dropLast(1) + "198.51.100.54") != profile)
        check(runCatching { VpnProfile.parseForm(true, form.dropLast(1)) }.isFailure)
        stage = "contact-and-dns-input"
        fun contact(value: String) = form.toMutableList().apply { set(1, value) }
        val ipv6 = VpnProfile.setupCode(code.replace("192.0.2.1", "2001:db8::1"), device)
        check(VpnProfile.parseForm(true, contact("[2001:db8::1]:443")) == ipv6)
        for (raw in listOf("2001:db8::1:443", "[192.0.2.1]:443", "[2001:db8::1]", "192.0.2.1:65536")) {
            for (internet in listOf(true, false)) {
                check(runCatching { VpnProfile.parseForm(internet, contact(raw)) }
                    .exceptionOrNull() is VpnProfile.InvalidContact)
            }
            check(runCatching { VpnProfile.parse(false, exit, "", raw, "", "", "") }
                .exceptionOrNull() is VpnProfile.InvalidContact)
        }
        val dns = form.last()
        fun resolvers(raw: String) = form.dropLast(1) + raw
        val pair = VpnProfile.parseForm(true, resolvers("$dns, 2001:db8::53"))
        check(pair.resolvers.first() == profile.resolvers.single())
        check(pair.resolvers.size == 2 && pair.resolvers.last() is java.net.Inet6Address)
        for (raw in listOf(",$dns", "$dns,", "$dns, ,2001:db8::53", "$dns,$dns", "$dns,2001:db8::53,$dns",
                "2001:db8::53,2001:0db8:0:0:0:0:0:53", "198.51.100.2", "2001:db8::2", "bad")) {
            check(runCatching { VpnProfile.parseForm(true, resolvers(raw)) }
                .exceptionOrNull() is VpnProfile.InvalidDns)
            check(VpnProfile.parseForm(false, resolvers(raw)).resolvers.isEmpty())
        }
        check(VpnProfile.restoreForm(true, contact("2001:db8::1:443")) == ipv6)
        check(VpnProfile.restoreForm(true, resolvers("$dns,,$dns")) == profile)
        check(prefs.all.isEmpty())
        stage = "setup-document"
        fun parse(input: InputStream) =
            VpnProfile.setupDocument(input.readDocument(VpnProfile.SETUP_DOCUMENT_LIMIT), device)
        for (ending in listOf("", "\n", "\r\n")) {
            val input = object : ByteArrayInputStream((code + ending).toByteArray()) {
                override fun read(bytes: ByteArray, offset: Int, count: Int) =
                    super.read(bytes, offset, minOf(3, count))
            }
            check(parse(input) == profile)
        }
        for (invalid in listOf("", " $code", "$code\r", "$code\n\n", "$code\n$code", "$code\u0000",
                "\ufeff$code", code.replace(device, relay), code.replace("192.0.2.1", "127.0.0.1"),
                "KNPPEER1|$exit|198.51.100.12|443")) {
            check(runCatching { parse(invalid.byteInputStream()) }.isFailure)
        }
        val huge = ByteArrayInputStream(ByteArray(8192))
        check(runCatching { parse(huge) }.isFailure)
        check(huge.available() == 8192 - 323)
        stage = "invitation-read"
        val maximum = ByteArray(32768) { (it % 251).toByte() }
        val chunks = object : ByteArrayInputStream(maximum) {
            override fun read(bytes: ByteArray, offset: Int, count: Int) =
                super.read(bytes, offset, minOf(51, count))
        }
        check(chunks.readDocument(32768).contentEquals(maximum))
        val large = ByteArrayInputStream(ByteArray(65536))
        check(runCatching { large.readDocument(32768) }.isFailure)
        check(large.available() == 65536 - 32769)
        val stalled = object : ByteArrayInputStream(maximum) {
            override fun read(bytes: ByteArray, offset: Int, count: Int) = 0
        }
        check(runCatching { stalled.readDocument(32768) }.isFailure)
        check(runCatching { "".byteInputStream().readDocument(32768) }.isFailure)
        check(prefs.all.isEmpty())
        stage = "tunnel-addresses"
        for (invalid in listOf(
            code.replace("192.0.2.1", "198.51.100.2"),
            code.replace("192.0.2.1", "2001:db8:0:0:0:0:0:2"),
            code.replace("198.51.100.53", "255.255.255.255"),
            code.replace("198.51.100.2", "255.255.255.255"),
            code.replace("192.0.2.1", "255.255.255.255")
        )) {
            check(runCatching { VpnProfile.setupCode(invalid, device) }.exceptionOrNull() is IllegalArgumentException)
        }
        for (addr in listOf("192.0.2.1:443", "192.0.2.2:443", "[2001:db8:1::1]:443", "[2001:db8:1::2]:443")) {
            val personal = VpnProfile.parse(false, exit, "", addr, "", "", "")
            check(runCatching { personal.withTunnelContacts(prefs) }.exceptionOrNull() is IllegalArgumentException)
        }
        stage = "unusable-contact"
        for (value in listOf("0.0.0.0", "::", "127.0.0.2", "::1", "169.254.0.4", "fe80::2",
                "fe80::2%1", "ff02::2", "224.0.0.1", "255.255.255.255", "::ffff:198.51.100.3")) {
            val endpoint = if (':' in value) "[$value]:443" else "$value:443"
            check(runCatching { VpnProfile.parse(false, exit, "", endpoint, "", "", "") }.isFailure)
            check(runCatching { VpnProfile.packagedPeer("KNPPEER1|$exit|$value|443", device) }.isFailure)
            check(runCatching { VpnProfile.setupCode(code.replace("192.0.2.1", value), device) }.isFailure)
            check(runCatching { VpnProfile.saveContacts(prefs, exit, listOf(relay to endpoint)) }.isFailure)
            check(prefs.all.isEmpty())
        }
        check(runCatching { VpnProfile.parse(true, exit, "", profile.endpoint, "::ffff:198.51.100.2",
            "2001:db8::2", "198.51.100.53") }.isFailure)
        check(runCatching { VpnProfile.parse(true, exit, "", profile.endpoint, "198.51.100.2",
            "2001:db8::2", "::ffff:198.51.100.53") }.isFailure)
        check(runCatching { VpnProfile.setupCode(code + ",198.51.100.54", device) }.isFailure)
        check(VpnProfile.parse(false, exit, "", "[fd00:1::2]:443", "", "", "").target == exit)
        // A peer on an existing VPN does not establish a Keystone TUN.
        check(VpnProfile.packagedPeer("KNPPEER1|$exit|192.0.2.2|443", device).target == exit)
        check(profile.hasRemoteContacts(device))
        check(!profile.copy(target = device).hasRemoteContacts(device))
        check(!profile.copy(firstHop = device).hasRemoteContacts(device))
        check(!profile.copy(backups = listOf(device to profile.endpoint)).hasRemoteContacts(device))
        stage = "exit-review"
        // Code 22 persisted the original wire string followed by the DNS list.
        val prior = profile.wire() + JSONArray(profile.resolvers.map { it.hostAddress }).toString()
        check(prior == profile.approvalRecord())
        val values = mapOf("id" to exit, "first_hop" to "", "endpoint" to profile.endpoint,
            "local4" to "198.51.100.2", "local6" to "2001:db8::2", "dns" to "198.51.100.53")
        val editor = prefs.edit().putBoolean("internet", true)
        values.forEach { (key, value) -> editor.putString(key, value) }
        check(editor.commit())
        fun denied() {
            check(runCatching { VpnProfile.saved(prefs) }.exceptionOrNull() is IllegalArgumentException)
            check(!profile.permitsRetry(prefs, true) && !profile.permitsRetry(prefs, false))
        }
        denied()
        check(prefs.edit().putString("approved_profile", prior).commit())
        check(VpnProfile.saved(prefs) == profile)
        stage = "previous-format-approval"
        check(prefs.edit().putString("endpoint", "[192.0.2.1]:443").putString("dns", "$dns,,$dns").commit())
        check(VpnProfile.saved(prefs) == profile)
        check(prefs.edit().putString("dns", "$dns,,198.51.100.54").commit())
        denied()
        check(prefs.edit().putString("dns", dns).putString("endpoint", "2001:db8::1:443").commit())
        denied()
        check(prefs.edit().putString("approved_profile", ipv6.approvalRecord()).commit())
        check(VpnProfile.saved(prefs) == ipv6)
        check(profile.revokeApproval(prefs) == VpnProfile.Revocation.CHANGED)
        check(VpnProfile.approvedExit(prefs) == ipv6 && VpnProfile.saved(prefs) == ipv6)
        check(prefs.edit().putString("approved_profile", prior).putString("endpoint", profile.endpoint).commit())
        stage = "exit-retry"
        check(prefs.edit().putBoolean("resume", false).commit())
        check(!profile.permitsRetry(prefs, false) && profile.permitsRetry(prefs, true))
        check(prefs.edit().putBoolean("resume", true).commit())
        check(profile.permitsRetry(prefs, false))
        stage = "manual-start-binding"
        val request = profile.startDigest()
        check(VpnProfile.saved(prefs).matchesStart(request))
        check(!profile.matchesStart(null) && !profile.matchesStart(request.copyOf(31)))
        check(!profile.matchesStart(request.clone().also { it[7] = it[7].inc() }))
        for (changed in listOf(
            profile.copy(target = relay), profile.copy(firstHop = relay), profile.copy(internet = false),
            profile.copy(endpoint = "192.0.2.1:444"), profile.copy(assigned = profile.assigned.reversed()),
            profile.copy(resolvers = listOf(profile.assigned.first())), profile.copy(mode = "Economy"),
            profile.copy(backups = listOf(relay to "192.0.2.3:443"))
        )) {
            check(!changed.matchesStart(request))
            check(!changed.permitsRetry(prefs, false) && !changed.permitsRetry(prefs, true))
        }
        for ((key, replacement) in mapOf("id" to relay, "first_hop" to relay, "endpoint" to "192.0.2.1:444",
                "local4" to "198.51.100.3", "local6" to "2001:db8::3", "dns" to "198.51.100.54")) {
            stage = "changed-$key"
            check(prefs.edit().putString(key, replacement).commit())
            denied()
            check(prefs.edit().putString(key, values.getValue(key)).commit())
            check(VpnProfile.saved(prefs) == profile)
        }
        stage = "exit-resource-mode"
        check(prefs.edit().putString("resource_mode", "unexpected").commit())
        denied()
        stage = "backup-address"
        check(prefs.edit().putString("resource_mode", "Normal").commit())
        for (addr in listOf("198.51.100.2:443", "[2001:db8:0:0:0:0:0:2]:443")) {
            check(VpnProfile.saveContacts(prefs, exit, listOf(relay to addr)))
            denied()
            check(runCatching { profile.withTunnelContacts(prefs) }.exceptionOrNull() is IllegalArgumentException)
        }
        val backup = relay to "192.0.2.3:443"
        stage = "backup-review"
        val other = exit to "192.0.2.4:444"
        val primary = exit to profile.endpoint
        check(profile.backupDetails("Backup contact").isEmpty())
        check(VpnProfile.saveContacts(prefs, exit, listOf(backup, primary, other)))
        val reviewed = profile.withTunnelContacts(prefs)
        check(reviewed.contactsUnchanged(prefs) && !profile.contactsUnchanged(prefs))
        check(reviewed.backups == listOf(backup, other))
        for (label in listOf("Backup contact", "Резервный контакт")) {
            check(reviewed.backupDetails(label) ==
                "\n\n$label 1\n$relay\nTLS  192.0.2.3:443\n\n$label 2\n$exit\nTLS  192.0.2.4:444")
        }
        check(VpnProfile.saveContacts(prefs, exit, listOf(backup, other)))
        check(reviewed.contactsUnchanged(prefs))
        for (changed in listOf(listOf(other, backup), listOf(backup), emptyList())) {
            check(VpnProfile.saveContacts(prefs, exit, changed))
            check(!reviewed.contactsUnchanged(prefs))
        }
        stage = "legacy-contacts"
        val legacy = JSONArray().apply {
            put(JSONObject().put("pin", relay).put("endpoint", backup.second))
            put(JSONObject().put("pin", relay).put("endpoint", "127.0.0.1:443"))
            put(JSONObject().put("pin", relay).put("endpoint", "2001:db8::1:443"))
        }.toString()
        check(prefs.edit().putString("contacts-$exit", legacy).commit())
        denied()
        check(VpnProfile.approvedExit(prefs) == profile)
        check(!reviewed.contactsUnchanged(prefs) && !profile.contactsUnchanged(prefs))
        val review = VpnProfile.reviewContacts(prefs, exit)
        check(review.usable == listOf(backup))
        check(review.rejected == listOf(relay to "127.0.0.1:443", relay to "2001:db8::1:443"))
        check(prefs.getString("contacts-$exit", null) == legacy)
        check(VpnProfile.saveContacts(prefs, exit, review.usable))
        check(VpnProfile.saved(prefs).backups == listOf(backup))
        check(!profile.permitsRetry(prefs, true))
        stage = "exit-resource-mode"
        for (mode in VpnProfile.MODES) {
            check(prefs.edit().putString("resource_mode", mode).commit())
            val saved = VpnProfile.saved(prefs)
            check(saved.mode == mode && saved.backups == listOf(backup) && saved.approvalRecord() == prior)
            check(saved.permitsRetry(prefs, false) && saved.permitsRetry(prefs, true))
        }
        stage = "revoked-exit"
        val beforeRevocation = prefs.all
        val approved = checkNotNull(VpnProfile.approvedExit(prefs))
        check(approved == profile && approved.revokeApproval(prefs) == VpnProfile.Revocation.REVOKED)
        check(prefs.all == (beforeRevocation - "approved_profile") + ("resume" to false))
        check(VpnProfile.approvedExit(prefs) == null)
        check(approved.revokeApproval(prefs) == VpnProfile.Revocation.CHANGED)
        denied()
        // An obsolete restart request must still fail even with the resume bit set.
        check(prefs.edit().putBoolean("resume", true).commit())
        denied()
        stage = "personal-overlap"
        check(prefs.edit().putBoolean("internet", false).commit())
        // The exit's TLS host is the personal tunnel's local address.
        // Switching modes must reject it even with the old approval gone.
        denied()
        stage = "personal-contact"
        check(prefs.edit().putString("endpoint", "192.0.2.4:443").commit())
        val peer = VpnProfile.saved(prefs)
        check(VpnProfile.approvedExit(prefs) == null &&
                peer.revokeApproval(prefs) == VpnProfile.Revocation.CHANGED)
        check(!peer.permitsRetry(prefs, true) && !peer.permitsRetry(prefs, false))
        check(!peer.internet && peer.endpoint == "192.0.2.4:443" &&
                peer.resolvers.isEmpty() && peer.backups.isEmpty())
        check(prefs.edit().clear().commit())
    }

    private fun checkDocumentFiles(ctx: Context) {
        val data = byteArrayOf(1, 2, 3)
        val file = File.createTempFile("document", ".tmp", ctx.cacheDir)
        fun asset(offset: Long, length: Long) = AssetFileDescriptor(
            ParcelFileDescriptor.open(file, ParcelFileDescriptor.MODE_READ_WRITE), offset, length)
        try {
            file.writeBytes(byteArrayOf(5, 6, 7, 8, 9))
            stage = "document-output-short"
            asset(1, 2).use {
                val io = DocumentIo(it, CancellationSignal())
                check(runCatching { io.write(data) }.exceptionOrNull() is IllegalArgumentException)
            }
            check(file.readBytes().contentEquals(byteArrayOf(5, 6, 7, 8, 9)))
            stage = "document-slice"
            asset(1, 3).use { DocumentIo(it, CancellationSignal()).write(data) }
            check(file.readBytes().contentEquals(byteArrayOf(5, 1, 2, 3, 9)))
            asset(1, 3).use { check(DocumentIo(it, CancellationSignal()).read(3).contentEquals(data)) }
            stage = "document-input-short"
            asset(0, 6).use { check(runCatching { DocumentIo(it, CancellationSignal()).read(6) }.isFailure) }
        } finally {
            check(file.delete())
        }
        for (writing in listOf(false, true)) {
            stage = if (writing) "document-stalled-output" else "document-stalled-input"
            val ends = ParcelFileDescriptor.createPipe()
            val signal = CancellationSignal()
            val started = CountDownLatch(1)
            ends[if (writing) 0 else 1].use {
                AssetFileDescriptor(ends[if (writing) 1 else 0], 0, AssetFileDescriptor.UNKNOWN_LENGTH).use { asset ->
                    val io = DocumentIo(asset, signal)
                    val work = FutureTask {
                        started.countDown()
                        runCatching { if (writing) io.write(ByteArray(1_048_577)) else io.read(322) }.exceptionOrNull()
                    }
                    Thread(work).start()
                    check(started.await(10, TimeUnit.SECONDS))
                    Thread.sleep(400)
                    check(!work.isDone)
                    signal.cancel()
                    check(work.get(10, TimeUnit.SECONDS) is OperationCanceledException)
                }
            }
        }
        stage = "document-stream-after-cancel"
        val (reader, writer) = ParcelFileDescriptor.createReliablePipe()
        reader.use {
            ParcelFileDescriptor.AutoCloseOutputStream(writer).use { it.write(data) }
            AssetFileDescriptor(reader, 0, AssetFileDescriptor.UNKNOWN_LENGTH).use {
                check(DocumentIo(it, CancellationSignal()).read(3).contentEquals(data))
            }
        }
    }

    private fun checkShutdownDescriptor() {
        stage = "vpn-shutdown"
        val started = CountDownLatch(1)
        val finish = CountDownLatch(1)
        lateinit var work: FutureTask<Unit>
        val shutdown = VpnShutdown { task ->
            work = FutureTask { task.run() }
            Thread(work).start()
        }
        val (reader, writer) = ParcelFileDescriptor.createPipe()
        ParcelFileDescriptor.AutoCloseInputStream(reader).use { input ->
            writer.use {
                val descriptor = writer.fileDescriptor
                shutdown.enqueue(writer) {
                    started.countDown()
                    check(finish.await(30, TimeUnit.SECONDS))
                }
                try {
                    check(started.await(10, TimeUnit.SECONDS))
                    check(descriptor.valid() && shutdown.status { "Stopped" } == VpnShutdown.STATUS)
                } finally {
                    finish.countDown()
                }
                work.get(10, TimeUnit.SECONDS)
                check(!descriptor.valid() && input.read() == -1)
                check(!shutdown.pending && shutdown.status { "Stopped" } == "Stopped")
            }
        }
    }

    private fun runChecks(ctx: Context) {
        check(ctx.packageName == "org.keystone.identitytest")
        val dir = ctx.noBackupFilesDir
        val file = dir.resolve("identity.gcm")
        val held = dir.resolve("held-test-copy")
        val store = KeyStore.getInstance("AndroidKeyStore").apply { load(null) }
        fun fresh() {
            check(!store.aliases().hasMoreElements() && checkNotNull(dir.list()).isEmpty())
        }

        stage = "read-before-enrollment"
        fresh()
        refused<IllegalStateException> { DeviceKey.load(ctx) }
        fresh()
        for (name in listOf("identity.gcm.new", "bytes.json")) {
            stage = name
            val marker = dir.resolve(name)
            check(marker.createNewFile())
            refused<IllegalStateException> { DeviceKey.loadOrCreate(ctx) }
            check(marker.length() == 0L && marker.delete())
            fresh()
        }
        for (name in listOf("peer", "named-profiles", "vpn-peer")) {
            stage = name
            val prefs = ctx.getSharedPreferences(name, Context.MODE_PRIVATE)
            check(prefs.all.isEmpty() && prefs.edit().putBoolean("test-entry", true).commit())
            refused<IllegalStateException> { DeviceKey.loadOrCreate(ctx) }
            check(prefs.getBoolean("test-entry", false) && prefs.edit().remove("test-entry").commit())
            fresh()
        }

        checkApproval(ctx)
        stage = "diagnostic-export"
        checkDiagnosticDocument()
        checkDocumentFiles(ctx)
        checkShutdownDescriptor()
        fresh()
        stage = "underlay"
        checkUnderlay()
        stage = "obscured-consent"
        checkConsentTouches()
        stage = "private-draft"
        checkDraft()
        stage = "enroll"
        val original = DeviceKey.loadOrCreate(ctx)
        try {
            check(original.size == 32 && store.containsAlias("knp-identity"))
            val sealed = file.readBytes()
            check(sealed.size == 60)
            fun same(actual: ByteArray) {
                try {
                    check(MessageDigest.isEqual(original, actual))
                } finally {
                    actual.fill(0)
                }
            }
            fun reopen() {
                same(DeviceKey.load(ctx))
                same(DeviceKey.loadOrCreate(ctx))
                check(file.readBytes().contentEquals(sealed))
            }
            stage = "reopen"
            reopen()
            for (fault in listOf("missing", "truncated", "damaged")) {
                stage = fault
                check(!held.exists() && file.renameTo(held))
                val fixture = when (fault) {
                    "missing" -> null
                    "truncated" -> sealed.copyOf(20)
                    else -> sealed.copyOf().apply { this[59] = (this[59].toInt() xor 1).toByte() }
                }
                if (fixture != null) file.writeBytes(fixture)
                for (open in listOf(DeviceKey::load, DeviceKey::loadOrCreate)) {
                    when (fault) {
                        "missing" -> refused<IllegalStateException> { open(ctx) }
                        "truncated" -> refused<EOFException> { open(ctx) }
                        else -> refused<AEADBadTagException> { open(ctx) }
                    }
                    check(if (fixture == null) !file.exists() else file.readBytes().contentEquals(fixture))
                    check(held.readBytes().contentEquals(sealed) && store.containsAlias("knp-identity"))
                    check(checkNotNull(dir.list()).all { it == file.name || it == held.name })
                }
                stage = "restore-$fault"
                if (fixture != null) check(file.delete())
                check(held.renameTo(file))
                reopen()
            }
        } finally {
            original.fill(0)
        }
    }
}
