package org.keystone.net

import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.content.Context
import android.content.Intent
import android.content.res.Configuration
import android.net.ConnectivityManager
import android.net.InetAddresses
import android.net.LinkProperties
import android.net.Network
import android.net.NetworkCapabilities
import android.net.NetworkRequest
import android.net.RouteInfo
import android.net.VpnService
import android.os.BatteryManager
import android.os.Build
import android.os.Handler
import android.os.Looper
import android.os.ParcelFileDescriptor
import android.os.PowerManager
import android.os.SystemClock
import android.util.Log
import org.json.JSONObject
import java.net.InetAddress
import java.util.concurrent.Executors

internal fun Context.words(en: String, ru: String): String =
    if (resources.configuration.locales[0].language == "ru") ru else en

internal val Context.clientName: String
    get() = applicationInfo.loadLabel(packageManager).toString()

internal fun Context.sessionLabel(state: String): String = when (state) {
    "Starting" -> words(state, "Запуск")
    VpnShutdown.STATUS -> words("Disconnecting…", "Отключение…")
    "Stopped" -> words(state, "Не подключено")
    "Authenticated internet exit" -> words(state, "Выход подтверждён")
    "Exit authenticated · check VPN routes" -> words(state, "Выход подтверждён · проверьте маршруты VPN")
    "Authenticated peer route" -> words(state, "Связь с устройством подтверждена")
    "Interface stopped" -> words(state, "Туннель остановлен")
    "Reconnecting to exit" -> words(state, "Повторное подключение к выходу")
    "Recovering" -> words(state, "Восстановление связи")
    "Recovering · check VPN routes" -> words(state, "Восстановление связи · проверьте маршруты VPN")
    "Tunnel unavailable · check VPN routes" -> words(state, "Туннель недоступен · проверьте маршруты VPN")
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
    external fun details(generation: Long): String
    external fun status(generation: Long): String
    external fun joinLocal(seed: ByteArray, network: String): Int
    external fun joinVpnPeer(seed: ByteArray, pin: String, endpoint: String, session: Any): Int
    external fun localNeighbors(): Int
    external fun leaveLocal()
}

class KeystoneVpnService : VpnService() {
    internal enum class StartIssue { PROFILE, PERMISSION, INTERFACE, SESSION, FOREGROUND }
    private val cm by lazy { getSystemService(ConnectivityManager::class.java) }
    private val handler = Handler(Looper.getMainLooper())
    private data class ObservedLink(
        var capabilities: NetworkCapabilities? = null,
        var properties: LinkProperties? = null,
        var blocked: Boolean? = null
    )
    private data class SocketPath(
        val network: Network, val addresses: Set<SourceAddress>, val routes: Set<RouteInfo>,
        val destinations: Set<InetAddress>
    )
    private val available = LinkedHashMap<Network, ObservedLink>()
    private val tracker = UnderlayTracker<SocketPath>()
    @Volatile private var endpoints = emptyList<InetAddress>()
    private var running = false
    @Volatile private var stopping = false
    private var internet = false
    private var lastNotice: VpnNotice? = null
    private var notificationLanguage = ""
    private var sentUnderlay: UnderlayUpdate? = null
    private var guardTun: ParcelFileDescriptor? = null

    // One passive default-network observer per internet session. It cannot
    // change the underlay, bind a socket or retain the service or an Activity.
    private class RouteWatch(
        private val assigned: List<InetAddress>, private val resolvers: List<InetAddress>
    ) : ConnectivityManager.NetworkCallback() {
        val state = DefaultVpnRoutes<Network>()

        override fun onAvailable(network: Network) = state.available(network)
        override fun onLost(network: Network) = state.lost(network)
        override fun onBlockedStatusChanged(network: Network, blocked: Boolean) = state.blocked(network, blocked)

        override fun onCapabilitiesChanged(network: Network, caps: NetworkCapabilities) {
            state.ownership(network, caps.hasTransport(NetworkCapabilities.TRANSPORT_VPN) &&
                (Build.VERSION.SDK_INT < 30 || caps.ownerUid == android.os.Process.myUid()))
        }

        override fun onLinkPropertiesChanged(network: Network, link: LinkProperties) {
            val routes = try { compare(link) } catch (_: RuntimeException) { null }
            state.properties(network, routes)
        }

        private fun compare(link: LinkProperties): VpnRoutes? {
            val name = link.interfaceName?.takeIf(String::isNotBlank) ?: return null
            val routes = link.routes.map {
                VpnRoutes.Route(it.destination.address.address.size * 8, it.destination.prefixLength,
                    it.getInterface() == name && (Build.VERSION.SDK_INT < 33 || it.type == RouteInfo.RTN_UNICAST))
            }
            return VpnRoutes.compare(assigned, resolvers, link.linkAddresses.map { it.sourceAddress() },
                routes, link.dnsServers, link.isPrivateDnsActive || link.privateDnsServerName != null)
        }
    }

    // Only the main looper accesses this object. A dialog retained by an
    // older screen cannot apply its choice to a later VPN session.
    internal class Session(val profile: VpnProfile, private val end: SessionDisconnect) {
        fun disconnect(): Boolean = activeSession === this && end.request()

        private val registration = CallbackRegistration()
        private var routeWatch: RouteWatch? = null
        val routes get() = routeWatch?.state?.routes

        fun watchRoutes(now: Long, cm: ConnectivityManager, handler: Handler) {
            if (!profile.internet) return
            registration.ensureRegistered(now) {
                // Use fresh state even if a previous registration failed and
                // its callbacks are still queued on the service looper.
                val watch = RouteWatch(profile.assigned, profile.resolvers)
                cm.registerDefaultNetworkCallback(watch, handler)
                routeWatch = watch
            }
        }

        fun close(cm: ConnectivityManager) {
            end.close()
            val previous = routeWatch
            routeWatch = null
            registration.close { previous?.let { cm.unregisterNetworkCallback(it) } }
        }

        val saved = profile.mode
        private val preferences = SessionModes(saved, VpnProfile.MODES)
        val choice get() = preferences.choice
        val requested get() = choice.mode

        fun confirmed(): JSONObject? {
            if (activeSession !== this) return null
            val state = currentStatus()
            val expected = if (profile.internet) "Authenticated internet exit" else "Authenticated peer route"
            if (state != expected) return null
            val current = currentDetails(state) ?: return null
            val metrics = current.optJSONObject("metrics") ?: return null
            if (metrics.opt("internet_profile") != profile.internet ||
                (profile.internet && metrics.opt("exit_verified") != true) ||
                current.opt("requested_mode") != requested || current.optString("active_mode") !in VpnProfile.MODES)
                return null
            return current
        }

        fun select(previous: SessionModes.Choice, mode: String) =
            preferences.change(previous, mode) { confirmed() != null }
    }

    // One confirmation belongs to one worker instance. An old dialog, a
    // second tap or an ended VPN cannot restart a later connection.
    internal class ExitRetry(private val restart: () -> Boolean) {
        fun request(): Boolean = exitRetry === this && restart()
    }

    companion object {
        const val STATUS_CHANNEL = "keystone"
        // Both the Activity and service callbacks run on the main looper.
        internal var refreshNotification = false
        internal var activeSession: Session? = null
            private set
        internal var exitRetry: ExitRetry? = null
            private set
        const val CONNECT = "org.keystone.net.CONNECT"
        const val START_DIGEST = "org.keystone.net.START_DIGEST"
        private val worker = Executors.newSingleThreadExecutor()
        private val shutdown = VpnShutdown(worker)
        @Volatile internal var protection: VpnProtection? = null
            private set
        @Volatile private var serviceStatus: String? = null
        @Volatile private var underlayGeneration = 0L

        fun currentStatus() = serviceStatus ?: shutdown.status { Bridge.status(underlayGeneration) }

        fun currentDetails(state: String): JSONObject? {
            if (serviceStatus != null || shutdown.pending || state == VpnShutdown.STATUS || state == "Stopped") return null
            val value = Bridge.details(underlayGeneration).takeIf { it.isNotEmpty() } ?: return null
            return JSONObject(value).takeIf { it.optString("session_state") == state }
        }
        @Volatile internal var startIssue: StartIssue? = null
            private set
    }

    // Only the pinned TLS transport socket is exempt. Duplicating the descriptor
    // updates the shared socket without making Java responsible for Rust's descriptor.
    fun protectTransport(fd: Int, expectedGeneration: Long, contactIndex: Int): Boolean {
        val selected = tracker.selected ?: return false
        val destination = endpoints.getOrNull(contactIndex) ?: return false
        if (selected.generation != expectedGeneration || destination !in selected.path.destinations) return false
        return try {
            if (!protect(fd)) return false
            ParcelFileDescriptor.fromFd(fd).use { selected.path.network.bindSocket(it.fileDescriptor) }
            tracker.selected?.generation == expectedGeneration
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
            // API 29+ delivers the initial blocked status after the link
            // properties. Wait for explicit access before selecting a path.
            if (observed.blocked != false) return@mapNotNull null
            val caps = observed.capabilities ?: return@mapNotNull null
            val props = observed.properties ?: return@mapNotNull null
            if (!caps.hasCapability(NetworkCapabilities.NET_CAPABILITY_INTERNET) ||
                !caps.hasCapability(NetworkCapabilities.NET_CAPABILITY_NOT_SUSPENDED) ||
                caps.hasTransport(NetworkCapabilities.TRANSPORT_VPN)
            ) return@mapNotNull null
            val sources = props.linkAddresses.map { it.sourceAddress() }
            val destinations = endpoints.filterTo(mutableSetOf()) { props.covers(it, sources) }
            if (destinations.isEmpty()) return@mapNotNull null
            val routes = props.routes.filter { route -> destinations.any { route.matches(it) } }.toSet()
            val addresses = sources.filterTo(mutableSetOf()) { source -> destinations.any(source::serves) }
            SocketPath(network, addresses, routes, destinations) to caps
        }.maxByOrNull { (_, caps) ->
            (if (caps.hasCapability(NetworkCapabilities.NET_CAPABILITY_VALIDATED)) 4 else 0) +
                when (networkType(caps)) {
                    "Ethernet" -> 3
                    "Wifi" -> 2
                    "Cellular" -> 1
                    else -> 0
                }
        }
        val change = tracker.update(choice?.first) { path ->
            setUnderlyingNetworks(path?.let { arrayOf(it.network) } ?: emptyArray())
        }
        val selected = tracker.selected
        val generation = tracker.generation
        val changed = underlayGeneration != generation
        if (changed) {
            // The worker can still be queueing a previous radio update.
            underlayGeneration = generation
            if (lastNotice?.state?.startsWith("Authenticated ") == true) showStatus("Recovering")
        }
        val caps = if (selected == null) null else choice?.second
        val type = networkType(caps)
        when (change) {
            UnderlayTracker.Change.REJECTED -> pathEvent(tracker.generation, "underlay-update-rejected")
            UnderlayTracker.Change.APPLIED -> pathEvent(tracker.generation, "underlay-$type")
            UnderlayTracker.Change.UNCHANGED -> Unit
        }
        val metered = caps == null || !caps.hasCapability(NetworkCapabilities.NET_CAPABILITY_NOT_METERED)
        val bm = getSystemService(BatteryManager::class.java)
        val pm = getSystemService(PowerManager::class.java)
        val json = JSONObject().apply {
            put("session_mode", activeSession?.requested)
            put("link_type", type)
            put("metered", metered)
            put("roaming", caps != null && !caps.hasCapability(NetworkCapabilities.NET_CAPABILITY_NOT_ROAMING))
            put("os_data_saver", cm.restrictBackgroundStatus == ConnectivityManager.RESTRICT_BACKGROUND_STATUS_ENABLED)
            put("os_power_saver", pm.isPowerSaveMode)
            put("interactive", pm.isInteractive && !pm.isDeviceIdleMode)
            put("captive_portal", caps != null && caps.hasCapability(NetworkCapabilities.NET_CAPABILITY_CAPTIVE_PORTAL))
            put("interface_id", selected?.generation?.toString() ?: "")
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
        val update = UnderlayUpdate(generation, metered, json)
        if (changed || update != sentUnderlay) {
            if (update.reportsCostSince(sentUnderlay))
                pathEvent(generation, if (metered) "cost-metered" else "cost-unmetered")
            sentUnderlay = update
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
        override fun onBlockedStatusChanged(network: Network, blocked: Boolean) {
            if (!running || stopping) return
            available.getOrPut(network, ::ObservedLink).blocked = blocked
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
            val now = SystemClock.elapsedRealtime()
            val watching = tracker.ensureRegistered(now) {
                val request = NetworkRequest.Builder().addCapability(NetworkCapabilities.NET_CAPABILITY_INTERNET)
                    .addCapability(NetworkCapabilities.NET_CAPABILITY_NOT_VPN).build()
                cm.registerNetworkCallback(request, networkCallback, handler)
            }
            activeSession?.watchRoutes(now, cm, handler)
            showStatus(currentStatus())
            protection = VpnProtection.read(internet, watching, SystemClock.elapsedRealtime(),
                { isAlwaysOn }, { isLockdownEnabled })
            updateUnderlay()
            handler.postDelayed(this, 2000)
        }
    }

    private fun createStatusChannel() {
        val name = words("$clientName tunnel", "Туннель $clientName")
        getSystemService(NotificationManager::class.java).createNotificationChannel(
            NotificationChannel(STATUS_CHANNEL, name, NotificationManager.IMPORTANCE_LOW))
        notificationLanguage = resources.configuration.locales[0].language
    }

    override fun onConfigurationChanged(config: Configuration) {
        super.onConfigurationChanged(config)
        if (!running || stopping || notificationLanguage == config.locales[0].language) return
        // The service keeps running across a per-app language change. Keep
        // the channel ID and the user's notification preferences intact.
        refreshNotification = true
        try {
            createStatusChannel()
        } catch (_: SecurityException) {
            // A channel rename is optional, including when notifications are off.
        } catch (_: IllegalStateException) {
            // The next service start will set up the channel again.
        }
    }

    private fun showStatus(state: String) {
        val notice = VpnNotice.forState(state, internet, activeSession?.routes)
        if (notice == lastNotice && !refreshNotification) return
        refreshNotification = false
        lastNotice = notice
        try {
            getSystemService(NotificationManager::class.java).notify(1, notification(notice))
        } catch (_: SecurityException) {
            // A notification permission change must never tear down the VPN.
        }
    }

    private fun notification(notice: VpnNotice): Notification {
        val intent = PendingIntent.getActivity(this, 0, Intent(this, MainActivity::class.java), PendingIntent.FLAG_IMMUTABLE)
        val verified = notice.verified
        val text = when (notice.routes) {
            VpnRoutes.Report.UNAVAILABLE -> words("Exit authenticated · VPN routes unavailable",
                "Выход подтверждён · нет данных о маршрутах VPN")
            VpnRoutes.Report.MISMATCH -> words("Exit authenticated · check routes and DNS",
                "Выход подтверждён · проверьте маршруты и DNS")
            VpnRoutes.Report.PRIVATE_DNS -> words("Exit authenticated · check Private DNS",
                "Выход подтверждён · проверьте частный DNS")
            VpnRoutes.Report.MATCH, null -> sessionLabel(notice.state)
        }
        return Notification.Builder(this, STATUS_CHANNEL)
            .setSmallIcon(if (verified) android.R.drawable.ic_lock_lock else android.R.drawable.stat_notify_sync)
            .setContentTitle(when {
                !verified -> clientName
                internet -> clientName + words(" · internet via exit", " · интернет через выход")
                else -> clientName + words(" · peer routes", " · связь с устройством")
            })
            .setCategory(Notification.CATEGORY_SERVICE).setVisibility(Notification.VISIBILITY_PRIVATE)
            .setOnlyAlertOnce(true)
            .setContentText(text).setContentIntent(intent).setOngoing(true).build()
    }

    // Confirm with Android at the time of the action. The UI cache cannot authorize an override.
    private fun managedByAndroid(): Boolean? = try { isAlwaysOn } catch (_: RuntimeException) { null }

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        val action = intent?.action
        val prefs = getSharedPreferences("peer", Context.MODE_PRIVATE)
        if (running || stopping) return if (internet) START_STICKY else START_NOT_STICKY
        startIssue = null
        fun refused(reason: StartIssue? = null): Int {
            startIssue = reason
            stopSelf(startId)
            return START_NOT_STICKY
        }
        try {
            createStatusChannel()
            startForeground(1, notification(VpnNotice.forState("Starting", false, null)))
        } catch (_: SecurityException) {
            return refused(StartIssue.FOREGROUND)
        } catch (_: IllegalStateException) {
            return refused(StartIssue.FOREGROUND)
        }
        val managed = managedByAndroid()
        if (action != CONNECT && managed != true && !runCatching { prefs.getBoolean("resume", false) }.getOrDefault(false)) {
            return refused()
        }
        val profile = runCatching { VpnProfile.saved(prefs) }.getOrNull() ?: return refused(StartIssue.PROFILE)
        // An explicit Connect may be delivered after a second screen has
        // saved a different profile. System-managed restarts use saved policy.
        if (action == CONNECT && !runCatching {
                prefs.getBoolean("resume", false) && profile.matchesStart(intent.getByteArrayExtra(START_DIGEST))
            }.getOrDefault(false)) return refused(StartIssue.PROFILE)
        // A VPN may have appeared after consent, or before a sticky restart.
        // Never ask Android to replace it. A running Keystone service returned above.
        if ((action != CONNECT && !profile.internet) || cm.activeVpn() != null ||
            (managed != true && VpnPeerChoice(this).selected)) return refused()
        if (!runCatching { prepare(this) == null }.getOrDefault(false)) return refused(StartIssue.PERMISSION)
        internet = profile.internet
        endpoints = (listOf(profile.endpoint) + profile.backups.map { it.second }).map { addr ->
            InetAddresses.parseNumericAddress(addr.substringBeforeLast(':').removeSurrounding("[", "]"))
        }
        val tun = try {
            val builder = Builder().setSession(if (internet) "$clientName internet exit" else "$clientName peer")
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
        if (tun == null) return refused(StartIssue.INTERFACE)
        // Keep the all-destination route during an unexpected packet-pump stop.
        // After whole-process loss Android owns blocking. DNS may still
        // leave the device outside the VPN even with lockdown enabled.
        guardTun = if (internet) tun else null
        activeSession = Session(profile, SessionDisconnect({ isAlwaysOn }, { isLockdownEnabled }) {
            prefs.edit().putBoolean("resume", false).commit()
            finishTunnel()
        })
        running = true
        serviceStatus = if (internet) "Recovering · internet traffic blocked" else "Recovering"
        startWorker(tun, profile, replacing = false)
        statusTick.run()
        return if (internet) START_STICKY else START_NOT_STICKY
    }

    private fun retryApproved(profile: VpnProfile): Boolean = try {
        !stopping && profile.permitsRetry(getSharedPreferences("peer", Context.MODE_PRIVATE),
            managedByAndroid() == true) && prepare(this) == null
    } catch (_: RuntimeException) {
        false
    }

    private fun retryExit(tun: ParcelFileDescriptor, profile: VpnProfile): Boolean {
        if (!running || guardTun !== tun || !tun.fileDescriptor.valid() || !retryApproved(profile)) return false
        serviceStatus = "Reconnecting to exit"
        showStatus("Reconnecting to exit")
        pathEvent(tracker.generation, "exit-restart-requested")
        startWorker(tun, profile, replacing = true)
        return true
    }

    private fun startWorker(tun: ParcelFileDescriptor, profile: VpnProfile, replacing: Boolean) {
        exitRetry = null
        worker.execute {
            // JNI borrows the descriptor only for the duration of start(). The
            // guard remains owned by this service even if preparing arguments,
            // duplicating the TUN or starting the packet pump fails.
            val ok = try {
                // stop() joins the old reader and releases only its duplicate
                // descriptor. Never close or re-establish Android's VPN here.
                if (replacing) Bridge.stop()
                val seed = DeviceKey.load(this)
                try {
                    (!replacing || retryApproved(profile)) &&
                        Bridge.start(tun.fd, seed, profile.wire(),
                            noBackupFilesDir.resolve("bytes.json").path, this) == 0
                } finally { seed.fill(0) }
            } catch (_: Exception) {
                false
            } finally {
                if (!profile.internet) runCatching { tun.close() }
            }
            handler.post {
                if (stopping) return@post
                serviceStatus = if (ok) null else if (internet) "Tunnel unavailable · internet traffic blocked" else null
                if (replacing) pathEvent(tracker.generation, if (ok) "exit-worker-started" else "exit-worker-failed")
                if (internet) exitRetry = ExitRetry { retryExit(tun, profile) }
                if (ok || internet) {
                    sentUnderlay = null
                    updateUnderlay()
                    handler.removeCallbacks(statusTick)
                    statusTick.run()
                } else {
                    startIssue = StartIssue.SESSION
                    finishTunnel()
                }
            }
        }
    }

    private fun finishTunnel() {
        if (stopping) return
        stopping = true
        tracker.close { cm.unregisterNetworkCallback(networkCallback) }
        available.clear()
        handler.removeCallbacks(statusTick)
        activeSession?.close(cm)
        activeSession = null
        exitRetry = null
        if (running) {
            running = false
            val guard = guardTun
            guardTun = null
            shutdown.enqueue(guard) { Bridge.stop() }
        }
        serviceStatus = null
        underlayGeneration = 0L
        protection = null
        stopForeground(STOP_FOREGROUND_REMOVE)
        stopSelf()
        ModeTileService.dismissPicker()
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
