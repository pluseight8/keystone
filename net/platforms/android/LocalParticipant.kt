package org.keystone.net

import android.content.Context
import android.net.ConnectivityManager
import android.net.InetAddresses
import android.net.LinkAddress
import android.net.LinkProperties
import android.net.Network
import android.net.NetworkCapabilities
import android.net.RouteInfo
import android.net.wifi.WifiManager
import android.os.Build
import android.os.Handler
import android.os.Looper
import android.os.ParcelFileDescriptor
import android.system.OsConstants
import java.net.Inet4Address
import java.net.InetAddress
import java.util.concurrent.Executors

internal fun ConnectivityManager.activeVpn(): Network? = activeNetwork?.takeIf {
    getNetworkCapabilities(it)?.hasTransport(NetworkCapabilities.TRANSPORT_VPN) == true
}

internal fun LinkAddress.sourceAddress() = SourceAddress(address, prefixLength,
    flags and (OsConstants.IFA_F_TENTATIVE or OsConstants.IFA_F_DADFAILED) == 0)

internal fun LinkProperties.covers(destination: InetAddress,
                                   sources: List<SourceAddress> = linkAddresses.map { it.sourceAddress() }): Boolean {
    val name = interfaceName?.takeIf { it.isNotBlank() } ?: return false
    val matches = routes.mapNotNull { route ->
        if (!route.matches(destination)) return@mapNotNull null
        MatchingRoute(route.destination.prefixLength, route.`interface` == name &&
            (Build.VERSION.SDK_INT < 33 || route.type == RouteInfo.RTN_UNICAST))
    }
    return coversContact(destination, sources, matches)
}

private fun VpnProfile.vpnHost(): InetAddress =
    InetAddresses.parseNumericAddress(endpoint.substringBeforeLast(':').removeSurrounding("[", "]"))

// Keep a single ordered JNI queue across Activity recreation. A previous
// leave must finish before the next explicitly requested join can run.
internal class LocalParticipant(context: Context, private val changed: () -> Unit) {
    private val app = context.applicationContext
    private val cm = app.getSystemService(ConnectivityManager::class.java)
    private val main = Handler(Looper.getMainLooper())
    private data class Link(val network: Network, val address: String = "", val wifi: Boolean = false,
                            val vpn: LinkProperties? = null)
    private var multicast: WifiManager.MulticastLock? = null
    @Volatile private var session: Session? = null
    val active get() = session != null
    val viaVpn get() = session?.peer != null
    // A LAN host is ready after joinLocal and the first successful neighbor
    // count. Zero is a live standalone host. A pending VPN dial also reports
    // zero, but never opens the LAN listener.
    val hosting get() = active && !viaVpn && count >= 0
    val vpnProgress get() = session?.progress.orEmpty()
    var vpnInterrupted = false
        private set
    var count = 0
        private set
    var interrupted = false
        private set

    private companion object {
        val worker = Executors.newSingleThreadExecutor()

        fun subnet(entry: LinkAddress): String? {
            if (!entry.sourceAddress().ready) return null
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

    private fun currentLink(vpn: Boolean): Link? {
        val network = cm.activeNetwork ?: return null
        val caps = cm.getNetworkCapabilities(network) ?: return null
        val properties = cm.getLinkProperties(network) ?: return null
        if (vpn) {
            if (!caps.hasTransport(NetworkCapabilities.TRANSPORT_VPN)) return null
            return Link(network, vpn = properties)
        }
        val wifi = transport(caps) ?: return null
        val address = properties.linkAddresses.mapNotNull(::subnet).singleOrNull() ?: return null
        return Link(network, address, wifi)
    }

    // A provider with a point-to-point /32 cannot advertise an on-link peer network.
    private fun discoveryInterface(link: Link): String? {
        val properties = link.vpn ?: return null
        val name = properties.interfaceName ?: return null
        val address = properties.linkAddresses.mapNotNull(::subnet).singleOrNull() ?: return null
        val group = InetAddresses.parseNumericAddress("239.255.75.78")
        val route = properties.routes.filter { it.matches(group) }.maxByOrNull { it.destination.prefixLength }
            ?: return null
        if (route.`interface` != name || (Build.VERSION.SDK_INT >= 33 && route.type != RouteInfo.RTN_UNICAST)) return null
        val index = java.net.NetworkInterface.getByName(name)?.index ?: return null
        return "$address@$name@$index"
    }

    private inner class Session(val link: Link, private val peers: List<VpnProfile>,
                                val onVerified: (() -> Unit)?) : ConnectivityManager.NetworkCallback() {
        // Keep the user's order and original indices. No dial for a destination
        // outside this VPN. A later change of routes stops the entire session.
        private val eligible = peers.indices.filter { link.vpn?.covers(peers[it].vpnHost()) == true }
        @Volatile private var position = 0
        val peer get() = eligible.getOrNull(position)?.let { peers[it] }
        val progress get() = if (peers.size <= 1) "" else
            "\n${eligible[position] + 1}/${peers.size} · ${peers[eligible[position]].endpoint}"
        var pending = true
        fun current(): Boolean {
            if (session !== this) return false
            val now = currentLink(link.vpn != null) ?: return false
            return now == link && (now.vpn == null || peers.isEmpty() || peer?.let { now.vpn.covers(it.vpnHost()) } == true)
        }

        fun advance(): Boolean {
            if (count > 0 || position + 1 >= eligible.size) return false
            position++
            return true
        }

        // Called by JNI immediately before each TCP dial. Only the duplicate
        // descriptor is closed here. Never exempt the socket from the active VPN.
        fun bindVpnSocket(fd: Int): Boolean = runCatching {
            if (peer == null || !current()) return false
            ParcelFileDescriptor.fromFd(fd).use { link.network.bindSocket(it.fileDescriptor) }
            current()
        }.getOrDefault(false)

        override fun onAvailable(network: Network) {
            if (session === this && network != link.network) stop(true)
        }
        override fun onCapabilitiesChanged(network: Network, caps: NetworkCapabilities) {
            val allowed = if (link.vpn != null) caps.hasTransport(NetworkCapabilities.TRANSPORT_VPN)
                else transport(caps) == link.wifi
            if (session === this && (network != link.network || !allowed)) stop(true)
        }
        override fun onLinkPropertiesChanged(network: Network, properties: LinkProperties) {
            val same = if (link.vpn != null) properties == link.vpn
                else properties.linkAddresses.mapNotNull(::subnet).singleOrNull() == link.address
            if (session === this && (network != link.network || !same)) stop(true)
        }
        override fun onBlockedStatusChanged(network: Network, blocked: Boolean) {
            if (session === this && link.vpn != null && network == link.network && blocked) stop(true)
        }
        override fun onLost(network: Network) {
            if (session === this && network == link.network) stop(true)
        }
    }

    fun start(vpn: Network? = null, peers: List<VpnProfile> = emptyList(), onVerified: (() -> Unit)? = null): Boolean {
        if (active || (vpn == null && peers.isNotEmpty()) || peers.size > VpnPeerChoice.MAX_PEERS ||
            peers.any { it.internet || it.target != it.firstHop }) return false
        val link = currentLink(vpn != null) ?: return false
        if (vpn != null && link.network != vpn) return false
        val next = Session(link, peers, onVerified)
        if (vpn != null && peers.isNotEmpty() && next.peer == null) return false
        session = next
        count = -1
        interrupted = false
        vpnInterrupted = false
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
        join(next)
        return true
    }

    private fun join(next: Session, replacing: Boolean = false) {
        next.pending = true
        val peer = next.peer
        worker.execute {
            if (session !== next) return@execute
            val ok = runCatching {
                if (replacing) Bridge.leaveLocal()
                if (!next.current()) return@runCatching false
                val seed = if (peer == null) ByteArray(32).also { java.security.SecureRandom().nextBytes(it) }
                    else DeviceKey.load(app)
                try {
                    next.current() && if (peer != null) {
                        Bridge.joinVpnPeer(seed, peer.target, peer.endpoint, next) == 0
                    } else {
                        val address = if (next.link.vpn == null) next.link.address
                            else discoveryInterface(next.link) ?: return@runCatching false
                        next.current() && Bridge.joinLocal(seed, address) == 0
                    }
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
    }

    fun poll() {
        val current = session ?: return
        if (!current.current()) { stop(true); return }
        if (current.pending) return
        current.pending = true
        worker.execute {
            if (session !== current) return@execute
            val result = runCatching { Bridge.localNeighbors() }.getOrDefault(-1)
            main.post {
                if (session === current) {
                    current.pending = false
                    if (!current.current()) stop(true)
                    else if (result < 0) {
                        // Only the initial, explicit Connect walks the list.
                        // Losing an authenticated session never restarts it.
                        if (current.advance()) join(current, replacing = true) else stop(true)
                    } else if (count != result) {
                        val first = current.peer != null && count <= 0 && result > 0
                        count = result
                        if (first) current.onVerified?.invoke()
                        changed()
                    }
                }
            }
        }
    }

    fun clearVpnNotice() {
        if (!active) vpnInterrupted = false
    }

    fun stop(unexpected: Boolean = false) {
        val current = session ?: return
        session = null
        worker.execute { Bridge.leaveLocal() }
        runCatching { cm.unregisterNetworkCallback(current) }
        multicast?.let { if (it.isHeld) it.release() }
        multicast = null
        count = 0
        interrupted = unexpected && current.link.vpn == null
        vpnInterrupted = unexpected && current.link.vpn != null
        changed()
    }
}
