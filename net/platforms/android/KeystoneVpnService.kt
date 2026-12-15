package org.keystone.net

import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.content.Context
import android.content.Intent
import android.content.SharedPreferences
import android.net.ConnectivityManager
import android.net.InetAddresses
import android.net.LinkAddress
import android.net.LinkProperties
import android.net.Network
import android.net.NetworkCapabilities
import android.net.NetworkRequest
import android.net.RouteInfo
import android.net.VpnService
import android.os.BatteryManager
import android.os.Handler
import android.os.Looper
import android.os.ParcelFileDescriptor
import android.os.PowerManager
import android.util.Log
import org.json.JSONArray
import org.json.JSONObject
import java.net.Inet6Address
import java.net.InetAddress
import java.util.concurrent.Executors

internal fun Context.words(en: String, ru: String): String =
    if (resources.configuration.locales[0].language == "ru") ru else en

internal fun Context.sessionLabel(state: String): String = when (state) {
    "Starting" -> words(state, "Запуск")
    "Stopped" -> words(state, "Не подключено")
    "Authenticated internet exit" -> words(state, "Выход подтверждён")
    "Authenticated peer route" -> words(state, "Связь с устройством подтверждена")
    "Interface stopped" -> words(state, "Туннель остановлен")
    "Recovering" -> words(state, "Восстановление связи")
    "Recovering · internet traffic blocked" -> words(state, "Восстановление связи · интернет-трафик остановлен")
    "Tunnel unavailable · internet traffic blocked" -> words(state, "Туннель недоступен · интернет-трафик остановлен")
    "Session status unavailable" -> words(state, "Состояние подключения неизвестно")
    else -> state
}

object Bridge {
    init { System.loadLibrary("keystone_android") }
    external fun identity(seed: ByteArray): String?
    external fun invitation(bytes: ByteArray, expected: String): String?
    external fun start(fd: Int, seed: ByteArray, profile: String, ledger: String, service: KeystoneVpnService): Int
    external fun stop()
    external fun underlay(json: String, generation: Long)
    external fun details(): String
    external fun status(): String
    external fun joinLocal(seed: ByteArray, network: String): Int
    external fun joinVpnPeer(seed: ByteArray, pin: String, endpoint: String, session: Any): Int
    external fun localNeighbors(): Int
    external fun leaveLocal()
}

data class VpnProfile(
    val internet: Boolean, val target: String, val firstHop: String, val endpoint: String,
    val assigned: List<InetAddress>, val resolvers: List<InetAddress>,
    val backups: List<Pair<String, String>> = emptyList(), val mode: String = "Normal"
) {
    companion object {
        private fun id(pin: String): String {
            require(pin.matches(Regex("[a-fA-F0-9]{64}"))) { "Enter a full 64-digit NodeId" }
            return pin.lowercase(java.util.Locale.ROOT)
        }
        private fun address(value: String): InetAddress {
            require(value.isNotEmpty() && '%' !in value) { "Enter a numeric, unscoped address" }
            val addr = InetAddresses.parseNumericAddress(value)
            require(!addr.isAnyLocalAddress && !addr.isLoopbackAddress && !addr.isMulticastAddress && !addr.isLinkLocalAddress) {
                "Choose a usable unicast address"
            }
            return addr
        }
        private fun endpoint(value: String): String {
            val delimiter = value.lastIndexOf(':')
            require(delimiter > 0) { "Enter a numeric TLS address and port" }
            val port = value.substring(delimiter + 1).toIntOrNull()
            require(port != null && port in 1..65535) { "TLS port must be between 1 and 65535" }
            val host = value.substring(0, delimiter)
            val addr = InetAddresses.parseNumericAddress(host.removeSurrounding("[", "]"))
            require(!addr.isAnyLocalAddress && !addr.isMulticastAddress && '%' !in host) {
                "Choose a usable TLS endpoint"
            }
            val numeric = requireNotNull(addr.hostAddress)
            return if (addr is Inet6Address) "[$numeric]:$port" else "$numeric:$port"
        }
        fun parse(internet: Boolean, target: String, firstHop: String, endpoint: String,
                  local4: String, local6: String, dns: String): VpnProfile {
            val pin = id(target)
            val contact = endpoint(endpoint)
            if (!internet) return VpnProfile(false, pin, pin, contact, emptyList(), emptyList())
            val v4 = address(local4)
            val v6 = address(local6)
            require(v4 !is Inet6Address && v6 is Inet6Address) { "Enter an assigned IPv4 and IPv6 address" }
            val resolvers = dns.split(',').map(String::trim).filter(String::isNotEmpty).map(::address).distinct()
            require(resolvers.size in 1..2 && resolvers.none { it == v4 || it == v6 }) {
                "Enter one or two numeric DNS resolver addresses"
            }
            return VpnProfile(true, pin, if (firstHop.isBlank()) pin else id(firstHop), contact, listOf(v4, v6), resolvers)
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
            for (value in listOf(fields[1]) + fields.drop(3)) {
                require(value.matches(Regex("[0-9A-Fa-f:.]+")))
                val addr = address(value)
                // Android turns an IPv4-mapped IPv6 literal into an Inet4Address.
                require((':' in value) == (addr is Inet6Address))
            }
            val host = if (':' in fields[1]) "[${fields[1]}]" else fields[1]
            val contact = "$host:${fields[2]}"
            return if (peer) parse(false, fields[0], "", contact, "", "", "")
                else parse(true, fields[0], "", contact, fields[3], fields[4], fields[5])
        }
        // A setup code describes a direct exit. Its source and public pin
        // still need independent approval before it can become a profile.
        fun setupCode(raw: String, device: String) = setup(raw.trim(), device, false)
        fun packagedPeer(raw: String, device: String) = setup(raw.removeSuffix("\n"), device, true)
        fun contacts(prefs: SharedPreferences, target: String): List<Pair<String, String>> {
            val data = JSONArray(prefs.getString("contacts-" + id(target), "[]"))
            require(data.length() <= 3) { "Too many backup contacts" }
            return List(data.length()) { i ->
                val row = data.getJSONObject(i)
                id(row.getString("pin")) to endpoint(row.getString("endpoint"))
            }.distinct()
        }
        fun saveContacts(prefs: SharedPreferences, target: String, rows: List<Pair<String, String>>): Boolean {
            require(rows.size <= 3)
            val array = JSONArray()
            rows.forEach { (pin, addr) -> array.put(JSONObject().put("pin", id(pin)).put("endpoint", endpoint(addr))) }
            return prefs.edit().putString("contacts-" + id(target), array.toString()).commit()
        }
        fun saved(prefs: SharedPreferences): VpnProfile = parse(
            prefs.getBoolean("internet", false), prefs.getString("id", "") ?: "",
            prefs.getString("first_hop", "") ?: "", prefs.getString("endpoint", "") ?: "",
            prefs.getString("local4", "") ?: "", prefs.getString("local6", "") ?: "",
            prefs.getString("dns", "") ?: ""
        ).let { profile ->
            profile.copy(backups = contacts(prefs, profile.target).filter { (pin, addr) ->
                (profile.internet || pin == profile.target) && (pin != profile.firstHop || addr != profile.endpoint)
            }, mode = prefs.getString("resource_mode", "Normal") ?: "Normal")
        }
    }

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

    companion object {
        const val MAX_PEERS = 8

        // A v19 choice is already a one-line list. Never silently truncate a
        // pasted list or ignore a malformed contact during revalidation.
        fun parse(raw: String, device: String): List<VpnProfile> {
            require(raw.length <= MAX_PEERS * 322)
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
            val host = peer.endpoint.substringBeforeLast(':').removeSurrounding("[", "]")
            val port = peer.endpoint.substringAfterLast(':')
            "KNPPEER1|${peer.target}|$host|$port"
        }
        require(parse(code, device) == peers)
        prefs.edit().putString("device", device).putString("code", code).commit()
    }.getOrDefault(false)

    fun forget() = prefs.edit().clear().commit()
}

class KeystoneVpnService : VpnService() {
    private val cm by lazy { getSystemService(ConnectivityManager::class.java) }
    private val handler = Handler(Looper.getMainLooper())
    private data class ObservedLink(
        var capabilities: NetworkCapabilities? = null,
        var properties: LinkProperties? = null
    )
    private data class SocketPath(
        val network: Network, val addresses: Set<LinkAddress>, val routes: Set<RouteInfo>
    )
    private data class Binding(val path: SocketPath, val generation: Long)
    private val available = LinkedHashMap<Network, ObservedLink>()
    @Volatile private var binding: Binding? = null
    private var bindingGeneration = 0L
    @Volatile private var endpoints = emptyList<InetAddress>()
    private var running = false
    private var stopping = false
    private var registered = false
    private var internet = false
    private var statusText = ""
    private var underlayJson = ""
    private var guardTun: ParcelFileDescriptor? = null

    companion object {
        const val CONNECT = "org.keystone.net.CONNECT"
        const val DISCONNECT = "org.keystone.net.DISCONNECT"
        private val worker = Executors.newSingleThreadExecutor()
        @Volatile var systemPolicy = ""
            private set
        @Volatile var serviceStatus: String? = null
            private set
        @Volatile var alwaysOn = false
            private set
    }

    // Only the pinned TLS transport socket is exempt. Duplicating the descriptor
    // updates the shared socket without making Java responsible for Rust's descriptor.
    fun protectTransport(fd: Int, expectedGeneration: Long, contactIndex: Int): Boolean {
        val selected = binding ?: return false
        val destination = endpoints.getOrNull(contactIndex) ?: return false
        if (selected.generation != expectedGeneration ||
            selected.path.routes.none { it.matches(destination) } || !protect(fd)) return false
        return try {
            ParcelFileDescriptor.fromFd(fd).use { selected.path.network.bindSocket(it.fileDescriptor) }
            binding?.generation == expectedGeneration
        } catch (_: Exception) { false }
    }

    // Only fixed stage names and an ephemeral generation reach Android logcat.
    // Never log a Network object, address, identity, resolver or application traffic.
    fun pathEvent(generation: Long, stage: String) {
        Log.i("KeystonePath", "gen=$generation stage=$stage")
    }

    private fun networkType(caps: NetworkCapabilities?): String = when {
        caps == null -> "Unknown"
        caps.hasTransport(NetworkCapabilities.TRANSPORT_CELLULAR) -> "Cellular"
        caps.hasTransport(NetworkCapabilities.TRANSPORT_ETHERNET) -> "Ethernet"
        caps.hasTransport(NetworkCapabilities.TRANSPORT_WIFI) -> "Wifi"
        else -> "Unknown"
    }

    private fun updateUnderlay() {
        if (endpoints.isEmpty()) return
        if (!running || stopping) return
        val choice = available.mapNotNull { (network, observed) ->
            val caps = observed.capabilities ?: return@mapNotNull null
            val props = observed.properties ?: return@mapNotNull null
            if (!caps.hasCapability(NetworkCapabilities.NET_CAPABILITY_INTERNET) ||
                !caps.hasCapability(NetworkCapabilities.NET_CAPABILITY_NOT_SUSPENDED) ||
                caps.hasTransport(NetworkCapabilities.TRANSPORT_VPN)
            ) return@mapNotNull null
            val routes = props.routes.filter { route -> endpoints.any { route.matches(it) } }.toSet()
            val addresses = props.linkAddresses.filter {
                !it.address.isLinkLocalAddress && endpoints.any { ep -> (it.address is Inet6Address) == (ep is Inet6Address) }
            }.toSet()
            if (routes.isEmpty() || addresses.isEmpty()) return@mapNotNull null
            SocketPath(network, addresses, routes) to caps
        }.maxByOrNull { (_, caps) ->
            (if (caps.hasCapability(NetworkCapabilities.NET_CAPABILITY_VALIDATED)) 4 else 0) +
                when (networkType(caps)) {
                    "Ethernet" -> 3
                    "Wifi" -> 2
                    "Cellular" -> 1
                    else -> 0
                }
        }
        val path = choice?.first
        val caps = choice?.second
        val type = networkType(caps)
        if (path != binding?.path) {
            val generation = ++bindingGeneration
            binding = path?.let { Binding(it, generation) }
            val updated = setUnderlyingNetworks(path?.let { arrayOf(it.network) } ?: emptyArray())
            pathEvent(generation, if (!updated) "underlay-update-rejected" else "underlay-$type")
        }
        val metered = caps == null || !caps.hasCapability(NetworkCapabilities.NET_CAPABILITY_NOT_METERED)
        val bm = getSystemService(BatteryManager::class.java)
        val pm = getSystemService(PowerManager::class.java)
        val json = JSONObject().apply {
            put("link_type", type)
            put("metered", metered)
            put("roaming", caps != null && !caps.hasCapability(NetworkCapabilities.NET_CAPABILITY_NOT_ROAMING))
            put("os_data_saver", cm.restrictBackgroundStatus == ConnectivityManager.RESTRICT_BACKGROUND_STATUS_ENABLED)
            put("captive_portal", caps != null && caps.hasCapability(NetworkCapabilities.NET_CAPABILITY_CAPTIVE_PORTAL))
            put("interface_id", path?.let { bindingGeneration.toString() } ?: "")
            put("battery_percent", bm.getIntProperty(BatteryManager.BATTERY_PROPERTY_CAPACITY).coerceIn(0, 100))
            put("charging", bm.isCharging)
            put("thermal", when (pm.currentThermalStatus) {
                PowerManager.THERMAL_STATUS_NONE, PowerManager.THERMAL_STATUS_LIGHT -> "Nominal"
                PowerManager.THERMAL_STATUS_MODERATE -> "Fair"
                PowerManager.THERMAL_STATUS_SEVERE -> "Serious"
                else -> "Critical"
            })
            put("own_app_active_load", false)
        }.toString()
        if (json != underlayJson) {
            underlayJson = json
            val generation = bindingGeneration
            pathEvent(generation, if (metered) "cost-metered" else "cost-unmetered")
            worker.execute { Bridge.underlay(json, generation) }
        }
    }

    private val networkCallback = object : ConnectivityManager.NetworkCallback() {
        override fun onCapabilitiesChanged(network: Network, caps: NetworkCapabilities) {
            if (!running || stopping) return
            available.getOrPut(network, ::ObservedLink).capabilities = caps
            updateUnderlay()
        }
        override fun onLinkPropertiesChanged(network: Network, properties: LinkProperties) {
            if (!running || stopping) return
            available.getOrPut(network, ::ObservedLink).properties = properties
            updateUnderlay()
        }
        override fun onLost(network: Network) {
            available.remove(network)
            updateUnderlay()
        }
    }

    private val statusTick = object : Runnable {
        override fun run() {
            if (!running || stopping) return
            val state = serviceStatus ?: Bridge.status()
            if (state != statusText) {
                statusText = state
                getSystemService(NotificationManager::class.java).notify(1, notification(state))
            }
            alwaysOn = isAlwaysOn
            systemPolicy = when {
                isLockdownEnabled -> words("Android blocks connections outside this VPN",
                    "Android блокирует соединения вне этого VPN")
                isAlwaysOn -> words("Android Always-on is enabled · blocking outside VPN is off",
                    "Постоянный VPN включён. Соединения вне VPN разрешены.")
                internet -> words("Enable Always-on and Block connections without VPN in Android settings for process-loss protection",
                    "Чтобы сохранить защиту при остановке приложения, включите постоянный VPN и блокировку соединений без VPN в настройках Android.")
                else -> ""
            }
            updateUnderlay()
            handler.postDelayed(this, 2000)
        }
    }

    private fun notification(state: String): Notification {
        val intent = PendingIntent.getActivity(this, 0, Intent(this, MainActivity::class.java), PendingIntent.FLAG_IMMUTABLE)
        return Notification.Builder(this, "keystone").setSmallIcon(android.R.drawable.ic_lock_lock)
            .setContentTitle(when {
                state == "Starting" -> "Keystone"
                internet -> words("Keystone · internet via exit", "Keystone · интернет через выход")
                else -> words("Keystone · peer routes", "Keystone · связь с устройством")
            })
            .setContentText(sessionLabel(state)).setContentIntent(intent).setOngoing(true).build()
    }

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        val action = intent?.action
        val prefs = getSharedPreferences("peer", Context.MODE_PRIVATE)
        if (action == DISCONNECT) {
            if (!isAlwaysOn) {
                prefs.edit().putBoolean("resume", false).commit()
                finishTunnel()
            }
            return if (internet) START_STICKY else START_NOT_STICKY
        }
        if (running || stopping) return if (internet) START_STICKY else START_NOT_STICKY
        getSystemService(NotificationManager::class.java)
            .createNotificationChannel(NotificationChannel("keystone", words("Keystone tunnel", "Туннель Keystone"), NotificationManager.IMPORTANCE_LOW))
        startForeground(1, notification("Starting"))
        val profile = runCatching { VpnProfile.saved(prefs) }.getOrNull()
        // A VPN may have appeared after consent, or before a sticky restart.
        // Never ask Android to replace it. A running Keystone service returned above.
        if (profile == null || cm.activeVpn() != null ||
            (!isAlwaysOn && VpnPeerChoice(this).selected) || prepare(this) != null ||
            (action != CONNECT && (!profile.internet || (!isAlwaysOn && !prefs.getBoolean("resume", false))))) {
            stopSelf(startId)
            return START_NOT_STICKY
        }
        internet = profile.internet
        endpoints = (listOf(profile.endpoint) + profile.backups.map { it.second }).map { addr ->
            InetAddresses.parseNumericAddress(addr.substringBeforeLast(':').removeSurrounding("[", "]"))
        }
        val tun = try {
            val builder = Builder().setSession(if (internet) "Keystone internet exit" else "Keystone peer")
                .setMtu(1280).setBlocking(false).setMetered(profile.mode == "Economy")
                .setUnderlyingNetworks(emptyArray())
            if (internet) {
                builder.addAddress(profile.assigned[0], 32).addAddress(profile.assigned[1], 128)
                    .addRoute("0.0.0.0", 0).addRoute("::", 0)
                profile.resolvers.forEach { builder.addDnsServer(it) }
            } else {
                builder.addAddress("192.0.2.1", 32).addRoute("192.0.2.2", 32)
                    .addAddress("2001:db8:1::1", 128).addRoute("2001:db8:1::2", 128)
            }
            if (cm.activeVpn() == null) builder.establish() else null
        } catch (_: Exception) { null }
        if (tun == null) { stopSelf(startId); return START_NOT_STICKY }
        // Keep the all-destination route during an unexpected packet-pump stop.
        // Android's optional lockdown protects the separate whole-process loss case.
        guardTun = if (internet) tun else null
        val input = try { if (internet) tun.dup() else tun } catch (_: Exception) {
            tun.close()
            guardTun = null
            stopSelf(startId)
            return START_NOT_STICKY
        }
        running = true
        serviceStatus = if (internet) "Recovering · internet traffic blocked" else "Recovering"
        val underlayRequest = NetworkRequest.Builder().addCapability(NetworkCapabilities.NET_CAPABILITY_INTERNET)
            .addCapability(NetworkCapabilities.NET_CAPABILITY_NOT_VPN).build()
        worker.execute {
            var ok = false
            input.use {
                val seed = runCatching { DeviceKey.load(this) }.getOrNull()
                if (seed != null) {
                    try {
                        ok = Bridge.start(it.detachFd(), seed, profile.wire(),
                            noBackupFilesDir.resolve("bytes.json").path, this) == 0
                    } finally { seed.fill(0) }
                }
            }
            handler.post {
                if (stopping) return@post
                serviceStatus = if (ok) null else if (internet) "Tunnel unavailable · internet traffic blocked" else null
                if (ok || internet) {
                    underlayJson = ""
                    updateUnderlay()
                    handler.removeCallbacks(statusTick)
                    statusTick.run()
                } else stopSelf(startId)
            }
        }
        cm.registerNetworkCallback(underlayRequest, networkCallback, handler)
        registered = true
        statusTick.run()
        return if (internet) START_STICKY else START_NOT_STICKY
    }

    private fun finishTunnel() {
        if (stopping) return
        stopping = true
        binding = null
        available.clear()
        if (registered) {
            cm.unregisterNetworkCallback(networkCallback)
            registered = false
        }
        handler.removeCallbacks(statusTick)
        if (running) {
            running = false
            val guard = guardTun
            guardTun = null
            worker.execute {
                Bridge.stop()
                guard?.close()
            }
        }
        serviceStatus = null
        systemPolicy = ""
        alwaysOn = false
        stopForeground(STOP_FOREGROUND_REMOVE)
        stopSelf()
    }

    override fun onRevoke() { handler.post {
        getSharedPreferences("peer", Context.MODE_PRIVATE).edit().putBoolean("resume", false).remove("approved_profile").commit()
        finishTunnel()
    } }

    override fun onDestroy() {
        finishTunnel()
        super.onDestroy()
    }
}
