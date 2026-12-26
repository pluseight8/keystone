// SPDX-License-Identifier: Apache-2.0 OR MIT
package org.keystone.net

import android.content.Context
import android.content.SharedPreferences
import android.net.InetAddresses
import org.json.JSONArray
import org.json.JSONObject
import java.net.Inet6Address
import java.net.InetAddress
import java.security.MessageDigest

data class VpnProfile(
    val internet: Boolean, val target: String, val firstHop: String, val endpoint: String,
    val assigned: List<InetAddress>, val resolvers: List<InetAddress>,
    val backups: List<Pair<String, String>> = emptyList(), val mode: String = "Normal"
) {
    data class ContactReview(
        val usable: List<Pair<String, String>>,
        val rejected: List<Pair<String, String>>
    )

    internal class InvalidContact : IllegalArgumentException("Use IPv4:port or [IPv6]:port")
    internal class InvalidDns : IllegalArgumentException("Enter one or two distinct numeric DNS addresses")

    companion object {
        const val MAX_FORM_FIELD = 512
        val MODES = listOf("Normal", "Economy", "Low Latency")

        // Android can clip a long paste. Reject a clipped field before
        // trimming, even when the visible tail contains only spaces.
        internal fun fieldValue(raw: CharSequence): String? =
            if (raw.length <= MAX_FORM_FIELD) raw.toString().trim() else null

        internal fun parseForm(internet: Boolean, fields: List<String>) =
            readFields(internet, fields, stored = false)

        // An old named draft can still be opened for correction. Connecting
        // and saving both re-read the visible fields through parseForm.
        internal fun restoreForm(internet: Boolean, fields: List<String>) =
            readFields(internet, fields, stored = true)

        private fun readFields(internet: Boolean, fields: List<String>, stored: Boolean): VpnProfile {
            require(fields.size == 6)
            // The saved form puts the TLS endpoint before the optional relay.
            return decode(internet, fields[0], fields[2], fields[1], fields[3], fields[4], fields[5], stored)
        }

        private fun id(pin: String): String {
            require(pin.matches(Regex("[a-fA-F0-9]{64}"))) { "Enter a full 64-digit NodeId" }
            return pin.lowercase(java.util.Locale.ROOT)
        }
        private fun address(value: String): InetAddress {
            require(value.matches(Regex("[0-9A-Fa-f:.]+"))) { "Enter a numeric, unscoped address" }
            val addr = InetAddresses.parseNumericAddress(value)
            // Android normalizes IPv4-mapped IPv6 to Inet4Address. Never
            // silently change the family the operator submitted.
            require((':' in value) == (addr is Inet6Address)) { "Use an unmapped IP address" }
            require(addr.usableUnicast()) { "Choose a usable unicast address" }
            return addr
        }
        private fun endpoint(value: String, stored: Boolean = false): String {
            val delimiter = value.lastIndexOf(':')
            if (delimiter <= 0) throw InvalidContact()
            val port = value.substring(delimiter + 1).takeIf { s -> s.all { it in '0'..'9' } }?.toIntOrNull()
            if (port == null || port !in 1..65535) throw InvalidContact()
            val host = value.substring(0, delimiter)
            val bare = host.removeSurrounding("[", "]")
            // Without brackets an IPv6 address can itself look like host:port.
            val bracketed = bare != host
            if (!stored && bracketed != (':' in bare)) throw InvalidContact()
            val addr = try { address(bare) } catch (_: IllegalArgumentException) { throw InvalidContact() }
            val numeric = requireNotNull(addr.hostAddress)
            return if (addr is Inet6Address) "[$numeric]:$port" else "$numeric:$port"
        }
        fun parse(internet: Boolean, target: String, firstHop: String, endpoint: String,
                  local4: String, local6: String, dns: String) =
            decode(internet, target, firstHop, endpoint, local4, local6, dns, stored = false)

        private fun decode(internet: Boolean, target: String, firstHop: String, endpoint: String,
                           local4: String, local6: String, dns: String, stored: Boolean): VpnProfile {
            require(listOf(target, firstHop, endpoint, local4, local6, dns).all { it.length <= MAX_FORM_FIELD }) {
                "Connection field is too long"
            }
            val pin = id(target)
            val contact = endpoint(endpoint, stored)
            if (!internet) return VpnProfile(false, pin, pin, contact, emptyList(), emptyList())
            val v4 = address(local4)
            val v6 = address(local6)
            require(v4 !is Inet6Address && v6 is Inet6Address) { "Enter an assigned IPv4 and IPv6 address" }
            val entries = dns.split(',').map(String::trim)
            if (!stored && (entries.size !in 1..2 || entries.any(String::isEmpty))) throw InvalidDns()
            val resolvers = try {
                entries.filter(String::isNotEmpty).map(::address).distinct()
            } catch (_: IllegalArgumentException) { throw InvalidDns() }
            if (resolvers.size !in 1..2 || resolvers.any { it == v4 || it == v6 } ||
                (!stored && entries.size != resolvers.size)) throw InvalidDns()
            return VpnProfile(true, pin, if (firstHop.isBlank()) pin else id(firstHop), contact, listOf(v4, v6), resolvers)
                .also { it.checkTunnelAddresses() }
        }
        private fun setup(code: String, device: String, peer: Boolean): VpnProfile {
            require(code.length <= 320 && code.all { it.code in 33..126 })
            val parts = code.split('|')
            val pin = Regex("[0-9a-f]{64}")
            require(pin.matches(device))
            if (peer) require(parts.size == 4 && parts[0] == "KNPPEER1")
            else require(parts.size == 8 && parts[0] == "KNP1" && parts[1] == device)
            val fields = parts.drop(if (peer) 1 else 2)
            require(pin.matches(fields[0]) && fields[0] != device)
            require(fields[2].matches(Regex("[1-9][0-9]{0,4}")) && fields[2].toInt() <= 65535)
            // Codes carry a bare host. parse() applies the same address
            // checks to the contact, assignments and DNS as manual input.
            require(fields[1].matches(Regex("[0-9A-Fa-f:.]+")))
            if (!peer) require(fields[5].matches(Regex("[0-9A-Fa-f:.]+")))
            val host = if (':' in fields[1]) "[${fields[1]}]" else fields[1]
            val contact = "$host:${fields[2]}"
            return if (peer) parse(false, fields[0], "", contact, "", "", "")
                else parse(true, fields[0], "", contact, fields[3], fields[4], fields[5])
        }
        // A setup code describes a direct exit. Its source and public pin
        // still need independent approval before it can become a profile.
        fun setupCode(raw: String, device: String) = setup(requireNotNull(fieldValue(raw)), device, false)
        const val SETUP_DOCUMENT_LIMIT = 322
        fun setupDocument(bytes: ByteArray, device: String): VpnProfile {
            // One 320-byte ASCII code with an optional LF or CRLF.
            require(bytes.size in 1..SETUP_DOCUMENT_LIMIT)
            val text = String(bytes, Charsets.US_ASCII)
            val code = if (text.endsWith("\r\n")) text.dropLast(2) else text.removeSuffix("\n")
            return setup(code, device, false)
        }
        fun packagedPeer(raw: String, device: String): VpnProfile {
            val line = raw.removeSuffix("\n")
            if ('@' !in line) return setup(line, device, true) // Previously saved contacts
            val pin = line.substringBefore('@')
            val endpoint = line.substringAfter('@')
            require(device.matches(Regex("[0-9a-f]{64}")) && pin != device && pin.matches(Regex("[0-9a-f]{64}")))
            require(endpoint.substringAfterLast(':').matches(Regex("[1-9][0-9]{0,4}")))
            return parse(false, pin, "", endpoint, "", "", "")
        }
        // Retain old, unsupported TLS contacts until the user explicitly
        // removes them. Never silently skip one during a connection.
        fun reviewContacts(prefs: SharedPreferences, target: String): ContactReview {
            val data = JSONArray(prefs.getString("contacts-" + id(target), "[]"))
            require(data.length() <= 3) { "Too many backup contacts" }
            val usable = mutableListOf<Pair<String, String>>()
            val rejected = mutableListOf<Pair<String, String>>()
            for (i in 0 until data.length()) {
                val row = data.getJSONObject(i)
                val pin = id(row.getString("pin"))
                val raw = row.getString("endpoint")
                try {
                    // Backup contacts are persisted in normalized form by saveContacts.
                    usable.add(pin to endpoint(raw))
                } catch (_: IllegalArgumentException) {
                    rejected.add(pin to raw)
                }
            }
            return ContactReview(usable.distinct(), rejected)
        }
        fun contacts(prefs: SharedPreferences, target: String): List<Pair<String, String>> {
            val review = reviewContacts(prefs, target)
            require(review.rejected.isEmpty()) { "Review invalid backup contact addresses" }
            return review.usable
        }
        fun saveContacts(prefs: SharedPreferences, target: String, rows: List<Pair<String, String>>): Boolean {
            require(rows.size <= 3)
            val array = JSONArray()
            rows.forEach { (pin, addr) -> array.put(JSONObject().put("pin", id(pin)).put("endpoint", endpoint(addr))) }
            return prefs.edit().putString("contacts-" + id(target), array.toString()).commit()
        }
        // Preserve the normalized address and DNS list covered by an older
        // approval. A different normalized profile still fails the approval check.
        private fun savedSelection(prefs: SharedPreferences): VpnProfile = decode(
            prefs.getBoolean("internet", false), prefs.getString("id", "") ?: "",
            prefs.getString("first_hop", "") ?: "", prefs.getString("endpoint", "") ?: "",
            prefs.getString("local4", "") ?: "", prefs.getString("local6", "") ?: "",
            prefs.getString("dns", "") ?: "", stored = true
        ).also { profile ->
            // Revalidate on every service start, including Always-on and a sticky restart.
            if (profile.internet) {
                require(prefs.getString("approved_profile", null) == profile.approvalRecord()) {
                    "Review the selected exit before reconnecting"
                }
            }
        }

        // An approval covers the selected exit, addresses and resolvers. The
        // approval must remain removable even when a backup needs repair.
        internal fun approvedExit(prefs: SharedPreferences): VpnProfile? = runCatching {
            if (prefs.getBoolean("internet", false)) savedSelection(prefs) else null
        }.getOrNull()

        fun saved(prefs: SharedPreferences): VpnProfile = savedSelection(prefs).let { profile ->
            val mode = prefs.getString("resource_mode", "Normal") ?: "Normal"
            require(mode in MODES) { "Unknown resource mode" }
            profile.withTunnelContacts(prefs).copy(mode = mode)
        }
    }

    // Match the native packet pump before saving a profile or establishing a
    // TUN. Foreground contacts over someone else's VPN never use our peer IPs.
    private fun checkTunnelAddresses() {
        val tunnel = if (internet) assigned else
            listOf("192.0.2.1", "192.0.2.2", "2001:db8:1::1", "2001:db8:1::2")
                .map(InetAddresses::parseNumericAddress)
        for (contact in listOf(endpoint) + backups.map { it.second }) {
            val host = contact.substringBeforeLast(':').removeSurrounding("[", "]")
            require(InetAddresses.parseNumericAddress(host) !in tunnel) {
                "Use a contact address different from the tunnel addresses"
            }
        }
    }

    fun withTunnelContacts(prefs: SharedPreferences): VpnProfile {
        val rows = contacts(prefs, target).filter { (pin, addr) ->
            (internet || pin == target) && (pin != firstHop || addr != endpoint)
        }
        return copy(backups = rows).also { it.checkTunnelAddresses() }
    }

    fun hasRemoteContacts(device: String): Boolean =
        target != device && firstHop != device && backups.none { it.first == device }

    // Compare the effective ordered fallback list again before persisting
    // consent. Other screens can change it while the review is visible.
    internal fun contactsUnchanged(prefs: SharedPreferences): Boolean =
        runCatching { withTunnelContacts(prefs).backups == backups }.getOrDefault(false)

    internal enum class Revocation { REVOKED, CHANGED, WRITE_FAILED }

    // Like the profile editor, this runs on the main looper. A dialog from an
    // earlier screen cannot revoke a different selection or change a peer.
    internal fun revokeApproval(prefs: SharedPreferences): Revocation {
        if (approvedExit(prefs) != this) return Revocation.CHANGED
        val saved = try {
            prefs.edit().remove("approved_profile").putBoolean("resume", false).commit()
        } catch (_: RuntimeException) {
            false
        }
        return if (saved) Revocation.REVOKED else Revocation.WRITE_FAILED
    }

    internal fun backupDetails(label: String) = buildString {
        backups.forEachIndexed { index, (pin, address) ->
            append("\n\n$label ${index + 1}\n$pin\nTLS  $address")
        }
    }

    // Preserve the record written by earlier Activities. Contacts have their own
    // approval flow. Resource preferences do not change the authorized exit.
    fun approvalRecord(): String = copy(backups = emptyList(), mode = "Normal").wire() +
        JSONArray(resolvers.map { it.hostAddress }).toString()

    // A manual start authorizes one exact selection. Include the DNS list
    // omitted by the packet pump and the backups and mode omitted by consent.
    fun startDigest(): ByteArray = MessageDigest.getInstance("SHA-256").digest(
        (wire() + JSONArray(resolvers.map { it.hostAddress })).toByteArray(Charsets.UTF_8))

    fun matchesStart(expected: ByteArray?): Boolean =
        expected != null && expected.size == 32 && startDigest().contentEquals(expected)

    // A repair can only reopen this exact internet profile, including the
    // contacts, DNS and saved mode. A live mode selection is session-local.
    fun permitsRetry(prefs: SharedPreferences, alwaysOn: Boolean): Boolean = internet && runCatching {
        (alwaysOn || prefs.getBoolean("resume", false)) && saved(prefs).matchesStart(startDigest())
    }.getOrDefault(false)

    fun wire(): String = JSONObject().apply {
        put("target", target)
        put("first_hop", firstHop)
        put("endpoint", endpoint)
        put("internet", internet)
        put("mode", mode)
        put("backups", JSONArray().apply {
            backups.forEach { (pin, addr) -> put(JSONObject().put("pin", pin).put("endpoint", addr)) }
        })
        put("assigned", JSONArray(assigned.map { it.hostAddress }))
    }.toString()
}

// This choice only authorizes foreground peers through an active VPN.
// Never merge it with the tunnel profile, exit consent or restart flag.
internal class VpnPeerChoice(context: Context) {
    private val prefs = context.getSharedPreferences("vpn-peer", Context.MODE_PRIVATE)
    val selected get() = prefs.all.isNotEmpty()

    // A previous client treats this nonempty record as unavailable, never as
    // permission to join a LAN. Mixed or damaged records do not opt into discovery.
    val discoveryOnly get() = prefs.all == mapOf("discovery" to true)

    fun requireVpnForDiscovery(): Boolean = runCatching {
        require(!selected || discoveryOnly)
        prefs.edit().putBoolean("discovery", true).commit()
    }.getOrDefault(false)

    companion object {
        const val MAX_PEERS = 8
        const val MAX_INPUT = MAX_PEERS * VpnProfile.SETUP_DOCUMENT_LIMIT

        // A v19 choice is already a one-line list. Never silently truncate a
        // pasted list or ignore a malformed contact during revalidation.
        fun parse(raw: String, device: String): List<VpnProfile> {
            require(raw.length <= MAX_INPUT)
            val rows = raw.trim().lines()
            require(rows.size in 1..MAX_PEERS)
            val peers = rows.map { VpnProfile.packagedPeer(it.trim(), device) }
            require(peers.distinct().size == peers.size)
            return peers
        }
    }

    fun read(device: String): List<VpnProfile>? = runCatching {
        require(prefs.getString("device", null) == device)
        parse(requireNotNull(prefs.getString("code", null)), device)
    }.getOrNull()

    fun remember(device: String, peers: List<VpnProfile>): Boolean = runCatching {
        val code = peers.joinToString("\n") { peer ->
            "${peer.target}@${peer.endpoint}"
        }
        require(parse(code, device) == peers)
        prefs.edit().remove("discovery").putString("device", device).putString("code", code).commit()
    }.getOrDefault(false)

    fun forget() = prefs.edit().clear().commit()
}
