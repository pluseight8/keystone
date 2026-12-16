// SPDX-License-Identifier: Apache-2.0 OR MIT
package org.keystone.net

import android.content.res.AssetFileDescriptor
import android.os.CancellationSignal
import android.system.Os
import android.system.OsConstants
import android.system.StructPollfd
import org.json.JSONObject
import java.io.IOException
import java.io.InputStream

// The native snapshot also holds private display state. Rebuild the public
// schema here so a new metric, including a nested one, cannot silently become
// part of a document. Never coerce strings or objects into public counters.
internal fun diagnosticDocument(snapshot: JSONObject, client: String): String {
    fun counter(source: JSONObject, key: String): Long {
        val number = when (val raw = source.get(key)) {
            is Int -> raw.toLong()
            is Long -> raw
            else -> error("Expected a counter")
        }
        require(number >= 0)
        return number
    }
    val metrics = snapshot.getJSONObject("metrics")
    require(counter(metrics, "schema") == 1L)
    require(client.matches(Regex("[0-9]{1,4}[.][0-9]{1,4}[.][0-9]{1,9}(-alpha-test)?")))
    val mode = snapshot.get("active_mode") as String
    require(mode in VpnProfile.MODES)
    // Low Latency uses the Normal resource budget. Export the same effective
    // mode that is displayed, including a temporary fallback to Economy.
    require(metrics.get("profile") == if (mode == "Low Latency") "Normal" else mode)
    val underlay = metrics.get("underlay") as String
    val clock = metrics.get("clock_status") as String
    require(underlay in setOf("Unknown", "Ethernet", "Wifi", "Cellular", "TetheredHotspot"))
    require(clock in setOf("ok", "local_time_rollback", "peer_time_mismatch", "announcement_expired"))
    val report = JSONObject().put("client", client).put("schema", 1)
        .put("profile", mode).put("underlay", underlay).put("clock_status", clock)
    for (key in listOf("metered", "internet_profile", "neighbor_reachable", "exit_verified", "external_reply"))
        report.put(key, metrics.get(key) as Boolean)
    for (key in listOf("own_bytes", "transit_bytes", "overhead_bytes", "route_check_bytes"))
        report.put(key, counter(metrics, key))
    val rtt = metrics.get("rtt")
    if (rtt === JSONObject.NULL) {
        report.put("rtt", JSONObject.NULL)
    } else {
        require(rtt is JSONObject)
        val count = counter(rtt, "count")
        require(count > 0)
        val path = JSONObject().put("count", count)
        for (key in listOf("p50_ms", "p95_ms", "p99_ms", "jitter_ms")) {
            val value = (rtt.get(key) as Number).toDouble()
            require(value.isFinite() && value >= 0)
            path.put(key, value)
        }
        report.put("rtt", path)
    }
    return report.toString(2)
}

// For an unknown size, read one byte beyond the limit so a valid prefix
// never hides a second record. A declared slice must arrive in full.
internal fun InputStream.readDocument(limit: Int, length: Long = AssetFileDescriptor.UNKNOWN_LENGTH,
                                      ready: () -> Unit = {}): ByteArray {
    require(limit in 1..32768)
    require(length == AssetFileDescriptor.UNKNOWN_LENGTH || length in 1L..limit.toLong())
    val bytes = ByteArray(if (length < 0) limit + 1 else length.toInt())
    var used = 0
    while (used < bytes.size) {
        ready()
        val count = read(bytes, used, bytes.size - used)
        if (count < 0) break
        require(count > 0)
        used += count
    }
    require(used in 1..limit && (length < 0 || used.toLong() == length))
    return bytes.copyOf(used)
}

// After openAssetFileDescriptor returns, cancelling the open request does
// not interrupt a blocking pipe read. Poll only streaming providers and
// leave their shared descriptor flags and regular-file offsets untouched.
internal class DocumentIo(private val asset: AssetFileDescriptor, private val signal: CancellationSignal) {
    private val stream = Os.fstat(asset.fileDescriptor).st_mode.let { mode ->
        if (OsConstants.S_ISFIFO(mode) || OsConstants.S_ISSOCK(mode)) {
            require(asset.startOffset == 0L)
            arrayOf(StructPollfd().apply { fd = asset.fileDescriptor })
        } else null
    }

    private fun ready(event: Int) {
        signal.throwIfCanceled()
        val fds = stream ?: return
        val entry = fds[0]
        entry.events = event.toShort()
        while (Os.poll(fds, 200) == 0) signal.throwIfCanceled()
        signal.throwIfCanceled()
        val result = entry.revents.toInt()
        // A closed writer may still have data buffered. Let the input
        // stream consume it and report EOF or a reliable pipe error.
        val accepted = if (event == OsConstants.POLLIN) event or OsConstants.POLLHUP else event
        if (result and accepted == 0 || result and (OsConstants.POLLERR or OsConstants.POLLNVAL) != 0)
            throw IOException("Document stream unavailable")
    }

    fun read(limit: Int): ByteArray {
        signal.throwIfCanceled()
        return asset.createInputStream().use { input ->
            val data = input.readDocument(limit, asset.declaredLength) { ready(OsConstants.POLLIN) }
            signal.throwIfCanceled()
            data
        }
    }

    fun write(data: ByteArray) {
        signal.throwIfCanceled()
        // AutoCloseOutputStream silently clips writes to a declared
        // slice. Reject it before writing a partial JSON document.
        val length = asset.declaredLength
        require(length == AssetFileDescriptor.UNKNOWN_LENGTH || length in data.size.toLong()..Int.MAX_VALUE.toLong())
        asset.createOutputStream().use { output ->
            var offset = 0
            while (offset < data.size) {
                ready(OsConstants.POLLOUT)
                // Keep each pipe write within Linux PIPE_BUF.
                val size = if (stream == null) data.size else minOf(4096, data.size - offset)
                output.write(data, offset, size)
                offset += size
            }
        }
        signal.throwIfCanceled()
    }
}
