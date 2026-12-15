package org.keystone.net

import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.content.Context
import android.content.Intent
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
