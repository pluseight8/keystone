package org.keystone.net

import android.content.Context
import android.net.ConnectivityManager
import android.net.LinkAddress
import android.net.LinkProperties
import android.net.Network
import android.net.NetworkCapabilities
import android.net.wifi.WifiManager
import android.os.Handler
import android.os.Looper
import java.net.Inet4Address
import java.util.concurrent.Executors

// Keep a single ordered JNI queue across Activity recreation. A previous
// leave must finish before the next explicitly requested join can run.
internal class LocalParticipant(context: Context, private val changed: () -> Unit) {
    private val app = context.applicationContext
    private val cm = app.getSystemService(ConnectivityManager::class.java)
    private val main = Handler(Looper.getMainLooper())
    private data class Link(val network: Network, val address: String, val wifi: Boolean)
    private var multicast: WifiManager.MulticastLock? = null
    @Volatile private var session: Session? = null
    val active get() = session != null
    var count = 0
        private set
    var interrupted = false
        private set

    private companion object {
        val worker = Executors.newSingleThreadExecutor()

        fun subnet(entry: LinkAddress): String? {
            val address = entry.address as? Inet4Address ?: return null
            val bytes = address.address.map { it.toInt() and 255 }
            val prefix = entry.prefixLength
            val block = when {
                bytes[0] == 10 -> 8
                bytes[0] == 172 && bytes[1] in 16..31 -> 12
                bytes[0] == 192 && bytes[1] == 168 -> 16
                else -> return null
            }
            if (prefix !in block..30) return null
            val mask = (1 shl (32 - prefix)) - 1
            val host = bytes.fold(0) { n, byte -> (n shl 8) or byte } and mask
            if (host == 0 || host == mask) return null
            return "${address.hostAddress}/$prefix"
        }
    }

    private fun transport(caps: NetworkCapabilities): Boolean? {
        val wifi = caps.hasTransport(NetworkCapabilities.TRANSPORT_WIFI)
        if (!caps.hasCapability(NetworkCapabilities.NET_CAPABILITY_NOT_VPN) ||
            caps.hasTransport(NetworkCapabilities.TRANSPORT_CELLULAR) ||
            caps.hasTransport(NetworkCapabilities.TRANSPORT_VPN) ||
            (!wifi && !caps.hasTransport(NetworkCapabilities.TRANSPORT_ETHERNET))) return null
        return wifi
    }

    private fun currentLink(): Link? {
        val network = cm.activeNetwork ?: return null
        val wifi = transport(cm.getNetworkCapabilities(network) ?: return null) ?: return null
        val address = cm.getLinkProperties(network)?.linkAddresses?.mapNotNull(::subnet)?.singleOrNull()
            ?: return null
        return Link(network, address, wifi)
    }

    private inner class Session(val link: Link) : ConnectivityManager.NetworkCallback() {
        var pending = true
        override fun onAvailable(network: Network) {
            if (session === this && network != link.network) stop(true)
        }
        override fun onCapabilitiesChanged(network: Network, caps: NetworkCapabilities) {
            if (session === this && (network != link.network || transport(caps) != link.wifi)) stop(true)
        }
        override fun onLinkPropertiesChanged(network: Network, properties: LinkProperties) {
            if (session === this && (network != link.network ||
                    properties.linkAddresses.mapNotNull(::subnet).singleOrNull() != link.address)) stop(true)
        }
        override fun onLost(network: Network) {
            if (session === this && network == link.network) stop(true)
        }
    }

    fun start(): Boolean {
        if (active) return false
        val link = currentLink() ?: return false
        val next = Session(link)
        session = next
        count = -1
        interrupted = false
        try {
            cm.registerDefaultNetworkCallback(next, main)
            if (link.wifi) {
                multicast = app.getSystemService(WifiManager::class.java)
                    .createMulticastLock("Keystone:nearby").apply { acquire() }
            }
        } catch (_: RuntimeException) {
            stop(true)
            return false
        }
        worker.execute {
            if (session !== next) return@execute
            val ok = runCatching {
                val seed = DeviceKey.load(app)
                try {
                    session === next && currentLink() == link && Bridge.joinLocal(seed, link.address) == 0
                } finally { seed.fill(0) }
            }.getOrDefault(false)
            main.post {
                if (session === next) {
                    next.pending = false
                    if (!ok) stop(true) else poll()
                }
            }
        }
        changed()
        return true
    }

    fun poll() {
        val current = session ?: return
        if (currentLink() != current.link) { stop(true); return }
        if (current.pending) return
        current.pending = true
        worker.execute {
            if (session !== current) return@execute
            val result = runCatching { Bridge.localNeighbors() }.getOrDefault(-1)
            main.post {
                if (session === current) {
                    current.pending = false
                    if (result < 0) stop(true)
                    else if (count != result) { count = result; changed() }
                }
            }
        }
    }

    fun stop(unexpected: Boolean = false) {
        val current = session ?: return
        session = null
        worker.execute { Bridge.leaveLocal() }
        runCatching { cm.unregisterNetworkCallback(current) }
        multicast?.let { if (it.isHeld) it.release() }
        multicast = null
        count = 0
        interrupted = unexpected
        changed()
    }
}
