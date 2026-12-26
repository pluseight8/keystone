package org.keystone.net

import android.app.Activity
import android.app.AlertDialog
import android.app.NotificationManager
import android.content.ClipData
import android.content.ClipboardManager
import android.content.ContentResolver
import android.content.Context
import android.content.Intent
import android.content.res.ColorStateList
import android.content.res.Configuration
import android.graphics.Canvas
import android.graphics.Color
import android.graphics.Paint
import android.graphics.Typeface
import android.graphics.drawable.GradientDrawable
import android.graphics.drawable.RippleDrawable
import android.net.ConnectivityManager
import android.net.Network
import android.net.Uri
import android.net.VpnService
import android.os.Build
import android.os.Bundle
import android.os.CancellationSignal
import android.os.Handler
import android.os.Looper
import android.os.SystemClock
import android.provider.Settings
import android.text.InputType
import android.view.Gravity
import android.view.View
import android.view.WindowInsets
import android.view.WindowInsetsController
import org.keystone.net.VpnProtection.State as Protection
import android.view.inputmethod.EditorInfo
import android.view.inputmethod.InputMethodManager
import android.widget.ScrollView
import android.widget.ArrayAdapter
import android.widget.Spinner
import android.widget.Button
import android.widget.CheckBox
import android.widget.EditText
import android.widget.LinearLayout
import android.widget.TextView
import android.widget.Toast
import org.json.JSONObject
import java.lang.ref.WeakReference
import java.util.concurrent.atomic.AtomicBoolean

// A provider may ignore cancellation. Bound outstanding work for all
// document operations across Activity recreation.
private val documentBusy = AtomicBoolean()

class MainActivity : Activity() {
    private companion object {
        // Access the waiting screens only on the main looper. Rotation
        // joins any read in progress without keeping an Activity alive.
        private val waiting = mutableListOf<WeakReference<MainActivity>>()
        private var opening = false

        private fun openIdentity(screen: MainActivity) {
            waiting.add(WeakReference(screen))
            if (opening) return
            opening = true
            val app = screen.applicationContext
            val main = screen.handler
            Thread({
                val own = kotlin.runCatching {
                    val seed = if (VpnPeerChoice(app).selected) DeviceKey.load(app) else DeviceKey.loadOrCreate(app)
                    try { Bridge.identity(seed) } finally { seed.fill(0) }
                }.getOrNull()
                main.post {
                    opening = false
                    val screens = waiting.toList()
                    waiting.clear()
                    screens.forEach { it.get()?.identityReady(own) }
                }
            }, "Keystone device key").start()
        }
    }

    private data class SystemResult(val request: Int, val status: Int, val uri: Uri?)
    private class Requests {
        var vpn: ByteArray? = null
        var result: SystemResult? = null
        var screen: ScreenDraft? = null
        var interrupted = false
        var pendingExport: String? = null
        var importTarget = ""
        var importPin = ""
        var choosingSetup = false
    }
    private lateinit var requests: Requests
    private var foreground = false
    private lateinit var status: TextView
    private lateinit var details: TextView
    private lateinit var clockWarning: TextView
    private lateinit var export: Button
    private lateinit var action: Button
    private lateinit var scope: TextView
    private lateinit var mark: View
    private lateinit var draftFields: List<EditText>
    private lateinit var nearby: CheckBox
    private lateinit var resourceMode: Spinner
    private lateinit var sessionMode: Button
    private lateinit var protection: Button
    private lateinit var retryExit: Button
    private val local by lazy { LocalParticipant(this) { render() } }
    private val cm by lazy { getSystemService(ConnectivityManager::class.java) }
    private val vpnChoice by lazy { VpnPeerChoice(this) }
    private var rememberedVpnPeers: List<VpnProfile>? = null
    private lateinit var forgetVpnPeer: Button
    private lateinit var profileControls: LinearLayout
    private lateinit var revokeExit: Button
    private val peerSettings by lazy { getSharedPreferences("peer", MODE_PRIVATE) }
    private lateinit var reviewProfile: Button
    private class ProfileReview(val session: KeystoneVpnService.Session, val dialog: AlertDialog,
                                private val body: String, private var heading: String) {
        fun update(next: String) {
            if (next != heading) {
                heading = next
                dialog.setMessage("$next\n\n$body")
            }
        }
    }
    private var profileReview: ProfileReview? = null
    private lateinit var enterCode: Button
    private var displayedVpn: Network? = null
    private var vpnPeers: List<VpnProfile>? = null
    private var vpnDraft: List<String>? = null
    private lateinit var showSettings: (Boolean) -> Unit
    private var expanded = false
    private var showConnect = true
    private var displayedSession: KeystoneVpnService.Session? = null
    private var disconnectDialog: AlertDialog? = null
    private val dark by lazy { resources.configuration.uiMode and Configuration.UI_MODE_NIGHT_MASK == Configuration.UI_MODE_NIGHT_YES }
    private val primaryText by lazy { Color.parseColor(if (dark) "#EFF7F4" else "#142723") }
    private val accent by lazy { Color.parseColor(if (dark) "#73E1CA" else "#006854") }
    private val subdued by lazy { Color.parseColor(if (dark) "#B8C9C4" else "#465B55") }
    private lateinit var systemPolicy: TextView
    private lateinit var notificationSettings: Button
    private val editable = mutableListOf<View>()
    private var hasKey = false
    private val handler = Handler(Looper.getMainLooper())
    private fun currentStatus() = KeystoneVpnService.currentStatus()
    private val refresh = object : Runnable {
        override fun run() {
            if (local.active && currentStatus() != "Stopped") local.stop(true)
            local.poll()
            render()
            handler.postDelayed(this, 1500)
        }
    }

    private fun render() {
        val raw = currentStatus()
        val stopped = raw == "Stopped"
        val disconnecting = raw == VpnShutdown.STATUS
        val vpn = if (stopped) cm.activeVpn() else null
        if (vpn != displayedVpn || (vpnPeers != null && vpnDraft != peerDraft())) {
            vpnPeers = null
            vpnDraft = null
        }
        displayedVpn = vpn
        val vpnOnly = vpnChoice.selected
        val discoveryOnly = vpnChoice.discoveryOnly
        val live = KeystoneVpnService.activeSession.takeUnless { stopped || local.active }
        if (displayedSession !== live) disconnectDialog?.dismiss()
        displayedSession = live
        val routing = VpnRoutes.report(live?.takeIf { foreground && !disconnecting }?.routes)
        // An unsaved form may differ from an Always-on connection started
        // by Android. Never present draft fields as the current VPN profile.
        profileControls.visibility = if (vpnOnly || !stopped) View.GONE else View.VISIBLE
        reviewProfile.visibility = if (live == null) View.GONE else View.VISIBLE
        val forget = if (discoveryOnly) words("Allow local discovery", "Разрешить поиск в локальной сети")
            else if (rememberedVpnPeers.orEmpty().size > 1) words("Forget VPN peers", "Забыть VPN-контакты")
            else words("Forget VPN peer", "Забыть VPN-контакт")
        if (forgetVpnPeer.text != forget) forgetVpnPeer.text = forget
        forgetVpnPeer.visibility = if (vpnOnly && hasKey) View.VISIBLE else View.GONE
        val codeLabel = if (vpn == null) words("Enter setup code", "Ввести код подключения")
            else words("VPN server settings", "Настройки сервера VPN")
        if (enterCode.text != codeLabel) enterCode.text = codeLabel
        val result = KeystoneVpnService.currentDetails(raw)
        val metrics = result?.getJSONObject("metrics")
        val verifiedExit = raw == "Authenticated internet exit" && metrics?.optBoolean("exit_verified") == true
        val verifiedPeer = raw == "Authenticated peer route" && metrics?.optBoolean("internet_profile") == false
        profileReview?.let { review ->
            if (review.session !== live) {
                review.dialog.dismiss()
                profileReview = null
            } else {
                review.update(profileHeading(review.session.profile, result))
            }
        }
        val displayed = when {
            raw == "Authenticated internet exit" && !verifiedExit -> words("Verifying exit…", "Проверка выхода…")
            raw == "Authenticated peer route" && !verifiedPeer -> sessionLabel("Recovering")
            else -> sessionLabel(VpnRoutes.recoveryLabel(raw, routing))
        }
        val title = when {
            !hasKey && stopped -> words("Device key unavailable", "Ключ недоступен")
            local.viaVpn && local.count > 0 -> words("Peer verified via VPN", "Контакт подтверждён через VPN")
            local.viaVpn -> words("Verifying peer via VPN…", "Проверка контакта через VPN…")
            local.hosting && local.count > 0 -> words("Networks joined", "Сети объединены")
            local.hosting -> words("Your network is active", "Ваша сеть активна")
            local.active -> words("Starting your network…", "Запуск вашей сети…")
            stopped && local.vpnInterrupted -> words("VPN peer disconnected", "Связь через VPN прервана")
            stopped && vpnOnly && !discoveryOnly && rememberedVpnPeers == null -> words("VPN peer unavailable", "Контакт для VPN недоступен")
            stopped && vpnOnly && vpn == null -> words("VPN required", "Нужен VPN")
            stopped && vpn == null && nearby.isChecked && local.interrupted -> words("Local connection stopped", "Связь с участниками прервана")
            else -> displayed
        }
        if (status.text != title) status.text = title
        val verified = verifiedPeer || (verifiedExit && routing == VpnRoutes.Report.MATCH) ||
            (local.active && local.count > 0)
        val standalone = local.hosting && local.count == 0
        if (mark.isActivated != verified || mark.isSelected != standalone) {
            mark.isActivated = verified
            mark.isSelected = standalone
            mark.invalidate()
        }
        showConnect = stopped && !local.active
        showRevokeExit(showConnect)
        val policy = KeystoneVpnService.protection.takeUnless { stopped || local.active }
        val blocking = policy?.current(SystemClock.elapsedRealtime())
        val managed = blocking == Protection.ALWAYS_ON || blocking == Protection.LOCKDOWN
        val button = if (showConnect) words("Connect", "Подключиться") else words("Disconnect", "Отключиться")
        if (action.text != button) action.text = button
        action.isEnabled = if (showConnect) hasKey && (!vpnOnly || (vpn != null && (discoveryOnly || rememberedVpnPeers != null)))
            else !disconnecting && (local.active || (live != null && !managed))
        action.alpha = if (action.isEnabled) 1f else .5f
        editable.forEach { it.isEnabled = showConnect }
        notificationSettings.isEnabled = !local.active
        val current = result?.optString("active_mode")
        if (live != null && current != null && current in VpnProfile.MODES &&
            !local.active && (verifiedExit || verifiedPeer)) {
            sessionMode.visibility = View.VISIBLE
            val pending = result.optString("requested_mode") != live.requested
            val label = if (pending) words("Changing mode…", "Смена режима…")
                else words("Session mode · ", "Режим сеанса · ") + modeLabel(current) +
                    if (result.optBoolean("mode_limited")) "\n" + limitLabel(result) else ""
            if (sessionMode.text != label) sessionMode.text = label
            sessionMode.isEnabled = !pending
        } else sessionMode.visibility = View.GONE
        showProtection(policy, blocking)
        retryExit.visibility = if (policy?.internet == true && KeystoneVpnService.exitRetry != null &&
            (expanded || raw.startsWith("Recovering") || raw.startsWith("Tunnel unavailable") ||
                raw == "Session status unavailable")) View.VISIBLE else View.GONE
        updateScope(stopped, metrics, verifiedExit, routing, managed, disconnecting)
        export.isEnabled = metrics != null
        val warning = when (metrics?.optString("clock_status")) {
            "local_time_rollback" -> words("Clock stopped or moved back. Check automatic time.",
                                           "Часы остановились или переведены назад. Проверьте синхронизацию.")
            "peer_time_mismatch" -> words("Contact time differs. Check the clocks on both devices.",
                                          "Время контакта отличается. Проверьте часы обоих устройств.")
            "announcement_expired" -> words("Route authorization expired. Check connectivity and time.",
                                            "Срок разрешения маршрута истёк. Проверьте сеть и время.")
            else -> ""
        }
        if (clockWarning.text != warning) clockWarning.text = warning
        clockWarning.visibility = if (warning.isEmpty()) View.GONE else View.VISIBLE
        val description = if (metrics == null || !expanded) "" else describe(result, metrics)
        if (details.text != description) details.text = description
    }
    private lateinit var primaryEndpoint: EditText
    private lateinit var primaryRelay: EditText
    private lateinit var selectedTarget: EditText
    private lateinit var internetMode: CheckBox
    private var documentRequest: CancellationSignal? = null
    private var setupDevice: String? = null
    private var bundledPeer: VpnProfile? = null
    private lateinit var reviewSetup: (VpnProfile?) -> Unit

    private fun peerDraft() = listOf(nearby.isChecked.toString(), internetMode.isChecked.toString(),
        selectedTarget.text.toString(), primaryEndpoint.text.toString())

    private fun vpnPeerList(peers: List<VpnProfile>) =
        peers.joinToString("\n\n") { it.target + "\nTLS  " + it.endpoint }

    // Lockdown is a system policy observation. Once our process has
    // stopped we cannot observe or enforce the platform resolver's path.
    private fun stoppedDnsNotice() = words(
        "If Keystone stops, Android may send DNS requests outside the VPN even with blocking on.",
        "После остановки Keystone Android может отправлять DNS-запросы вне VPN даже при включённой блокировке.")

    private fun showProtection(policy: VpnProtection?, state: Protection?) {
        protection.visibility = if (policy?.internet == true && !expanded) View.VISIBLE else View.GONE
        val label = when (state) {
            Protection.LOCKDOWN -> words("Block without VPN · on", "Блокировка без VPN · вкл.")
            Protection.ALWAYS_ON -> words("Always-on · blocking off", "Постоянный VPN · без блокировки")
            Protection.OFF -> words("Block without VPN · off", "Блокировка без VPN · выкл.")
            Protection.UNKNOWN -> words("Check blocking without VPN", "Проверьте блокировку без VPN")
            null -> ""
        }
        if (protection.text != label) protection.text = label
        val description = when (state) {
            Protection.LOCKDOWN -> words("Android reports that Block connections without VPN is enabled for this VPN.",
                "По данным Android, блокировка соединений без этого VPN включена.")
            Protection.ALWAYS_ON -> words("Android Always-on is enabled · blocking outside VPN is off",
                "Постоянный VPN включён. Соединения вне VPN разрешены.")
            Protection.OFF -> if (policy?.internet == true) words(
                "Enable Always-on and Block connections without VPN in Android settings.",
                "В настройках Android включите постоянный VPN и блокировку соединений без VPN.") else ""
            Protection.UNKNOWN -> words("VPN blocking status unavailable. Check Android VPN settings.",
                "Нет данных о блокировке. Проверьте настройки VPN в Android.")
            null -> ""
        }
        val text = listOfNotNull(
            if (policy?.watching == false) words(
                "Waiting for Android network updates. Keystone will retry automatically.",
                "Ожидаем сведения о сети от Android. Keystone повторит попытку автоматически."
            ) else null,
            description.takeIf(String::isNotEmpty),
            if (policy?.internet == true) stoppedDnsNotice() else null
        ).joinToString("\n")
        if (systemPolicy.text != text) systemPolicy.text = text
    }

    // The index comes from the same short-lived private screen sample as
    // session_state. Never infer a successful contact from the configured list.
    private fun contactLabel(profile: VpnProfile, snapshot: JSONObject?): String {
        val confirmed = when (snapshot?.optString("session_state")) {
            "Authenticated internet exit" -> profile.internet &&
                snapshot.optJSONObject("metrics")?.optBoolean("exit_verified") == true
            "Authenticated peer route" -> !profile.internet &&
                snapshot.optJSONObject("metrics")?.optBoolean("internet_profile") == false
            else -> false
        }
        val index = snapshot?.opt("tls_contact") as? Int
        if (!confirmed || index == null || index !in 0..profile.backups.size)
            return words("TLS contact unconfirmed", "Контакт TLS не подтверждён")
        return if (index == 0) words("Verified TLS contact · Primary", "Подтверждённый контакт TLS · Основной")
            else words("Verified TLS contact · Backup $index", "Подтверждённый контакт TLS · Резервный $index")
    }

    private fun profileHeading(profile: VpnProfile, snapshot: JSONObject?): String {
        val contact = contactLabel(profile, snapshot.takeIf { foreground })
        if (!profile.internet) return contact
        val routes = KeystoneVpnService.activeSession?.takeIf { foreground && it.profile === profile }?.routes
        if (routes == null) return contact + "\n" + words("Android VPN routes unavailable",
            "Нет данных о маршрутах VPN в Android")
        fun route(matches: Boolean) = if (matches) words("address and default route match",
            "адрес и основной маршрут совпадают") else words("check address and VPN routes",
            "проверьте адрес и маршруты VPN")
        return buildString {
            append(contact)
            append("\nAndroid VPN\nIPv4 · " + route(routes.ipv4) + "\nIPv6 · " + route(routes.ipv6))
            append("\nDNS · " + if (routes.dns) words("server list matches", "список серверов совпадает")
                else words("check server list", "проверьте список серверов"))
            if (routes.privateDns) append("\n" + words("Android reports Private DNS. The resolver may differ.",
                "В Android включён частный DNS. Запросы могут идти к другому серверу."))
        }
    }

    private fun requestDisconnect() {
        val session = displayedSession ?: return
        if (!foreground || session !== KeystoneVpnService.activeSession || disconnectDialog?.isShowing == true) return
        val policy = KeystoneVpnService.protection?.current(SystemClock.elapsedRealtime())
        if (policy == Protection.ALWAYS_ON || policy == Protection.LOCKDOWN) return

        fun confirm() {
            if (!foreground || isFinishing || isDestroyed || displayedSession !== session) return
            if (!session.disconnect()) {
                message(words("VPN changed or is managed by Android. Check VPN settings.",
                    "Сеанс изменился или VPN управляет Android. Проверьте настройки VPN."))
            }
            render()
        }
        if (!session.profile.internet) {
            confirm()
            return
        }
        disconnectDialog = AlertDialog.Builder(this)
            .setTitle(words("Disconnect internet VPN?", "Отключить интернет через VPN?"))
            .setMessage(words("Apps and DNS queries may immediately use the network outside Keystone. Pause sensitive transfers first.",
                "Трафик приложений и запросы DNS могут сразу пойти в обход Keystone. Сначала приостановите передачу конфиденциальных данных."))
            .setNegativeButton(android.R.string.cancel, null)
            .setPositiveButton(words("Disconnect VPN", "Отключить VPN")) { dialog, _ ->
                if (disconnectDialog === dialog && disconnectDialog?.isShowing == true) confirm()
            }
            .setOnDismissListener { if (disconnectDialog === it) disconnectDialog = null }
            .showProtected()
    }

    private fun showSessionProfile() {
        val session = KeystoneVpnService.activeSession ?: return
        val state = currentStatus()
        if (state == "Stopped" || local.active || profileReview?.dialog?.isShowing == true) return
        val profile = session.profile
        val heading = profileHeading(profile, KeystoneVpnService.currentDetails(state))
        val text = buildString {
            append(words("Configured for this VPN session. Check the main screen for connection status.",
                "Параметры текущего сеанса VPN. Состояние подключения показано на главном экране."))
            append("\n\n")
            append(if (profile.internet) words("Exit NodeId", "NodeId выхода") else words("Peer NodeId", "NodeId контакта"))
            append("\n" + profile.target)
            if (profile.firstHop != profile.target)
                append("\n\n" + words("First relay", "Первый ретранслятор") + "\n" + profile.firstHop)
            append("\n\n" + words("Primary TLS address", "Основной адрес TLS") + "\n" + profile.endpoint)
            append(profile.backupDetails(words("Backup contact", "Резервный контакт")))
            if (profile.internet) {
                append("\n\nIP  " + profile.assigned.joinToString(", ") { it.hostAddress.orEmpty() })
                append("\nDNS  " + profile.resolvers.joinToString(", ") { it.hostAddress.orEmpty() })
            } else {
                append("\n\n" + words("Only the paired device uses Keystone. DNS follows Android routes.",
                    "Через Keystone доступно только выбранное устройство. DNS использует маршруты Android."))
            }
            append("\n\n" + words("Saved mode · ", "Сохранённый режим · ") + modeLabel(session.saved))
        }
        val dialog = AlertDialog.Builder(this)
            .setTitle(words("VPN session profile", "Профиль сеанса VPN"))
            .setMessage("$heading\n\n$text")
            .setPositiveButton(android.R.string.ok, null)
            .showProtected()
        profileReview = ProfileReview(session, dialog, text, heading)
        dialog.setOnDismissListener {
            if (profileReview?.dialog === it) profileReview = null
        }
    }

    private fun confirmRetry() {
        val retry = KeystoneVpnService.exitRetry ?: return
        AlertDialog.Builder(this)
            .setTitle(words("Reconnect to exit?", "Переподключиться к выходу?"))
            .setMessage(words(
                "Keystone will restart the connection to the same approved exit. The VPN interface, routes and DNS stay in place. Open connections may close and internet access may pause.",
                "Keystone заново подключится к тому же подтверждённому выходу. Интерфейс VPN, маршруты и DNS сохранятся. Действующие соединения могут прерваться, а интернет временно пропасть."))
            .setNegativeButton(android.R.string.cancel, null)
            .setPositiveButton(words("Reconnect", "Переподключиться")) { _, _ ->
                if (retry.request()) showSettings(false) else message(words(
                    "Could not restart this connection. Check the current session, approved profile and Android VPN permission.",
                    "Не удалось перезапустить подключение. Проверьте текущий сеанс, подтверждённый профиль и разрешение VPN в Android."))
                render()
            }
            .showProtected()
    }

    private fun protectionHelp() {
        val app = applicationInfo.loadLabel(packageManager).toString()
        AlertDialog.Builder(this)
            .setTitle(words("If the VPN stops", "Если VPN остановится"))
            .setMessage(stoppedDnsNotice() + "\n\n" + words(
                "Always-on lets Android restart the VPN. Until it reconnects, apps may use another route unless blocking is on.\n\n" +
                    "In Android VPN settings, open the settings for $app. Enable Always-on VPN, then Block connections without VPN. Apps can lose connectivity if the exit is unavailable.\n\n" +
                    "This setting applies to the current Android profile. Device policy can exempt apps.",
                "Постоянный VPN позволяет Android снова запустить туннель. Пока связь восстанавливается, без блокировки приложения могут выйти в сеть напрямую.\n\n" +
                    "В настройках VPN Android откройте параметры $app. Включите постоянный VPN, затем блокировку соединений без VPN. Если выход недоступен, приложения могут остаться без связи.\n\n" +
                    "Настройка действует в текущем профиле Android. Администратор устройства может задать исключения."))
            .setPositiveButton(words("Android VPN settings", "Настройки VPN Android")) { _, _ ->
                openSystemScreen(Intent(Settings.ACTION_VPN_SETTINGS))
            }
            .setNegativeButton(android.R.string.cancel, null)
            .showProtected()
    }

    private fun updateScope(stopped: Boolean, metrics: JSONObject?, verifiedExit: Boolean,
                            routing: VpnRoutes.Report = VpnRoutes.Report.UNAVAILABLE,
                            managed: Boolean = false, disconnecting: Boolean = false) {
        val internet = if (stopped) internetMode.isChecked else KeystoneVpnService.activeSession?.profile?.internet
            ?: metrics?.optBoolean("internet_profile")
            ?: getSharedPreferences("peer", MODE_PRIVATE).getBoolean("internet", false)
        val saved = rememberedVpnPeers
        val summary = when {
            disconnecting -> words(
                "Android may resume regular routing while the VPN closes. Wait before reconnecting.",
                "При отключении VPN Android может вернуть обычные маршруты. Дождитесь завершения отключения.")
            !hasKey && stopped -> words("Keep app data and restore the original device key.",
                "Сохраните данные приложения и восстановите исходный ключ устройства.")
            local.viaVpn -> words(
                "One peer through your VPN. Internet routing stays unchanged. Keep Keystone on screen.",
                "Один контакт через ваш VPN. Интернет работает как прежде. При сворачивании связь прервётся.") +
                local.vpnProgress
            local.hosting -> words(
                "Direct neighbors · ${local.count}\nNearby hosts connect automatically. No traffic forwarding. Keep Keystone on screen.",
                "Прямых соседей · ${local.count}\nУчастники рядом подключаются автоматически. Чужой трафик не пересылается. При сворачивании сеть отключится.")
            stopped && vpnChoice.discoveryOnly && displayedVpn == null -> words(
                "Turn on your VPN to reconnect. To connect without it, choose Allow local discovery in Settings.",
                "Включите VPN для подключения. Для работы без него разрешите поиск в локальной сети в настройках.")
            stopped && vpnChoice.selected && !vpnChoice.discoveryOnly && saved == null -> words(
                "Check your device ID or forget the saved peer in Settings.",
                "Проверьте ID устройства или забудьте сохранённый контакт в настройках.")
            stopped && saved != null && saved.size > 1 && displayedVpn == null -> words(
                "Turn on your VPN to reconnect. To use another mode, forget the VPN peers in Settings.",
                "Включите VPN для подключения. Для другого режима забудьте VPN-контакты в настройках.")
            stopped && saved != null && displayedVpn == null -> words(
                "Turn on your VPN to reconnect. To use another mode, forget the VPN peer in Settings.",
                "Включите VPN для подключения. Для другого режима забудьте VPN-контакт в настройках.")
            stopped && saved != null && saved.size > 1 -> words(
                "Saved peers through your active VPN · ${saved.size}",
                "Сохранённые контакты через ваш VPN · ${saved.size}")
            stopped && saved != null -> words(
                "Saved peer through your active VPN. Internet routing stays unchanged.",
                "Сохранённый контакт через ваш VPN. Интернет работает как прежде.") + "\n" + saved.single().endpoint
            stopped && displayedVpn != null && (vpnPeers != null ||
                    (!nearby.isChecked && !internet && selectedTarget.text.isNotBlank())) -> words(
                "Verify one personal peer through your active VPN. Keystone won’t change your internet connection.",
                "Проверка одного личного контакта через ваш VPN. Интернет продолжит работать как прежде.")
            stopped && displayedVpn != null -> words(
                "Your VPN is active. Connect looks for hosts only inside the VPN. Your VPN IP and session ID are visible.",
                "Поиск участников только внутри VPN. Участники увидят IP в VPN и временный ID сеанса.")
            stopped && nearby.isChecked -> words(
                "Your IP and a fresh session ID are visible on this network. Connect starts your network and links nearby Keystone hosts automatically. Internet routing stays unchanged.",
                "В локальной сети видны IP и новый ID сеанса. Участники Keystone подключаются автоматически. Интернет не изменится.")
            stopped && !expanded && draftFields.all { it.text.isBlank() } ->
                words("Tap Connect to enter a setup code from a trusted operator.",
                    "Нажмите «Подключиться» и введите код от доверенного оператора.")
            stopped && expanded && internet -> words(
                "Profile scope when connected: IPv4, IPv6 and system DNS through the selected exit.",
                "При подключении IPv4, IPv6 и системный DNS пойдут через выбранный выход.")
            stopped && expanded -> words(
                "Profile scope when connected: TCP and UDP to the paired device at 192.0.2.2 and 2001:db8:1::2. DNS uses system routes.",
                "TCP и UDP к устройству по адресам 192.0.2.2 и 2001:db8:1::2. DNS использует маршруты Android.")
            stopped && internet -> words("Connect to route IPv4, IPv6 and system DNS through the selected exit.",
                "После подключения IPv4, IPv6 и системный DNS пойдут через выбранный выход.") +
                "\n" + stoppedDnsNotice()
            internet -> when (routing) {
                VpnRoutes.Report.UNAVAILABLE -> words(
                    "VPN routes unconfirmed. Check Android VPN settings before sending data.",
                    "Маршруты VPN не подтверждены. До передачи данных проверьте настройки VPN в Android.")
                VpnRoutes.Report.MISMATCH -> words(
                    "VPN settings differ. Check IPv4, IPv6 and DNS under Settings → VPN session profile.",
                    "Настройки VPN отличаются. Проверьте IPv4, IPv6 и DNS в разделе «Настройки → Профиль сеанса VPN».")
                VpnRoutes.Report.PRIVATE_DNS -> words(
                    "IPv4 and IPv6 match. Android Private DNS may use another resolver.",
                    "IPv4 и IPv6 совпадают. Частный DNS в Android может использовать другой сервер.")
                VpnRoutes.Report.MATCH -> words(
                    "Android VPN · IPv4, IPv6 and DNS match the profile.",
                    "VPN в Android · IPv4, IPv6 и DNS совпадают с профилем.")
            }
            else -> words("Paired device only. Other traffic and DNS follow Android routes.",
                "Только выбранное устройство. Остальной трафик и DNS идут по маршрутам Android.") +
                if (stopped && primaryEndpoint.text.isNotBlank()) "\n${primaryEndpoint.text.toString().trim()}" else ""
        }
        val reachability = if (!verifiedExit) "" else if (metrics?.optBoolean("external_reply") == true)
            words("\nExternal reply observed", "\nПолучен ответ из внешней сети")
        else words("\nExternal availability unconfirmed", "\nДоступ в интернет пока не подтверждён")
        val policy = if (!stopped && managed)
            words("\nManaged by Android Always-on", "\nПодключением управляет Android Always-on") else ""
        val issue = if (stopped && !local.active && hasKey && !nearby.isChecked &&
            displayedVpn == null && !vpnChoice.selected) KeystoneVpnService.startIssue else null
        val guidance = when (issue) {
            KeystoneVpnService.StartIssue.PROFILE -> words(
                "Check the saved profile in Settings. Confirm the exit again before connecting.",
                "Проверьте профиль в настройках. Перед подключением заново подтвердите выход.")
            KeystoneVpnService.StartIssue.PERMISSION -> words(
                "Android VPN permission is required. Tap Connect to review it.",
                "Нужно разрешение Android на VPN. Нажмите «Подключиться», чтобы проверить его.")
            KeystoneVpnService.StartIssue.INTERFACE -> words(
                "Android could not create the tunnel. Check Android VPN settings before retrying.",
                "Android не удалось создать туннель. Проверьте настройки VPN в Android и повторите попытку.")
            KeystoneVpnService.StartIssue.SESSION -> words(
                "The session could not start. Keep app data and check the device key and peer settings.",
                "Не удалось начать сеанс. Сохраните данные приложения и проверьте ключ устройства и параметры контакта.")
            KeystoneVpnService.StartIssue.FOREGROUND -> words(
                "Android could not start the VPN service. Open Keystone and check Android VPN settings.",
                "Android не удалось запустить службу VPN. Откройте Keystone и проверьте настройки VPN в Android.")
            null -> ""
        }
        val warning = if (!stopped && !expanded && internet) "\n" + stoppedDnsNotice() else ""
        val text = (if (guidance.isEmpty()) "" else guidance + "\n\n") + summary + reachability + policy + warning
        if (scope.text != text) scope.text = text
    }

    private fun message(text: String) {
        AlertDialog.Builder(this).setMessage(text).setPositiveButton(android.R.string.ok, null).showProtected()
    }

    private fun showRevokeExit(idle: Boolean) {
        revokeExit.visibility = if (idle && expanded && VpnProfile.approvedExit(peerSettings) != null)
            View.VISIBLE else View.GONE
    }

    private fun confirmRevocation() {
        if (local.active || currentStatus() != "Stopped") return
        val approved = VpnProfile.approvedExit(peerSettings) ?: return
        val warning = words(
            "Keystone will ask again before connecting. Always-on cannot reconnect until you approve an exit. Android may continue blocking connections. Your key, contacts and profiles will stay on this device.",
            "Для подключения потребуется новое разрешение. До этого постоянный VPN не сможет подключиться, а Android может продолжать блокировать соединения. Ключ, контакты и профили останутся на устройстве.")
        AlertDialog.Builder(this)
            .setTitle(words("Revoke exit approval?", "Отозвать разрешение на выход?"))
            .setMessage("NodeId\n" + approved.target + "\n\nTLS  " + approved.endpoint + "\n\n" + warning)
            .setNegativeButton(android.R.string.cancel, null)
            .setPositiveButton(words("Revoke", "Отозвать")) { _, _ ->
                if (!foreground || isFinishing || isDestroyed) return@setPositiveButton
                if (local.active || currentStatus() != "Stopped" || KeystoneVpnService.activeSession != null) {
                    message(words("Disconnect before changing the exit.", "Отключитесь перед сменой выхода."))
                    return@setPositiveButton
                }
                when (approved.revokeApproval(peerSettings)) {
                    VpnProfile.Revocation.REVOKED -> message(words(
                        "Exit approval revoked. Review the exit before connecting again.",
                        "Разрешение отозвано. Перед подключением снова проверьте выход."))
                    VpnProfile.Revocation.CHANGED -> message(words(
                        "The saved exit changed. Review it again.",
                        "Сохранённый выход изменился. Проверьте его ещё раз."))
                    VpnProfile.Revocation.WRITE_FAILED -> message(words(
                        "Could not save this change. The exit may still be approved after restart. Check available storage.",
                        "Не удалось сохранить изменение. После перезапуска разрешение может остаться в силе. Проверьте свободное место."))
                }
                render()
            }.showProtected()
    }

    private fun profileError(error: Throwable, fallback: String) {
        message(when (error) {
            is VpnProfile.InvalidContact -> words(
                "Check the TLS address. Use IPv4:port or [IPv6]:port, with a port from 1 to 65535.",
                "Проверьте TLS-адрес. Введите IPv4:порт или [IPv6]:порт и укажите порт от 1 до 65535.")
            is VpnProfile.InvalidDns -> words(
                "Enter one DNS server IP or two different IPs separated by a comma. Remove empty entries and your own tunnel addresses.",
                "Укажите IP-адрес DNS-сервера или два разных адреса через запятую. Уберите пустые значения и IP своего туннеля.")
            else -> fallback
        })
    }

    private fun connectionField(multiline: Boolean = false) = EditText(this).apply {
        inputType = InputType.TYPE_CLASS_TEXT or InputType.TYPE_TEXT_FLAG_NO_SUGGESTIONS or
            (if (multiline) InputType.TYPE_TEXT_FLAG_MULTI_LINE else 0)
        imeOptions = imeOptions or EditorInfo.IME_FLAG_NO_PERSONALIZED_LEARNING
        importantForAutofill = View.IMPORTANT_FOR_AUTOFILL_NO
        isSaveEnabled = false
        if (!multiline) setSingleLine()
        filters = arrayOf(connectionLimit(multiline))
    }

    private fun openSystemScreen(intent: Intent, request: Int? = null): Boolean {
        return try {
            if (request == null) startActivity(intent) else startActivityForResult(intent, request)
            true
        } catch (_: android.content.ActivityNotFoundException) {
            message(words("This Android system screen is unavailable on this device.",
                "Этот системный экран Android недоступен на устройстве."))
            false
        } catch (_: SecurityException) {
            message(words("Android denied access. Check device permissions.",
                "Android запретил доступ. Проверьте разрешения на устройстве."))
            false
        }
    }

    private fun updateNotificationButton() {
        if (!::notificationSettings.isInitialized) return
        val manager = getSystemService(NotificationManager::class.java)
        val channel = manager.getNotificationChannel(KeystoneVpnService.STATUS_CHANNEL)
        val allowed = manager.areNotificationsEnabled() && channel?.importance != NotificationManager.IMPORTANCE_NONE
        if (allowed && !notificationSettings.isSelected) KeystoneVpnService.refreshNotification = true
        notificationSettings.isSelected = allowed
        notificationSettings.text = if (allowed) words("VPN notifications · on", "Уведомления VPN включены")
            else words("VPN notifications · off", "Уведомления VPN выключены")
    }

    // Never interrupt first launch or VPN consent. After a denial the system
    // settings screen remains available without repeated permission prompts.
    private fun configureNotifications() {
        if (local.active) return
        val preferences = getSharedPreferences("notification_ui", MODE_PRIVATE)
        if (Build.VERSION.SDK_INT >= 33 &&
            checkSelfPermission(android.Manifest.permission.POST_NOTIFICATIONS) !=
                android.content.pm.PackageManager.PERMISSION_GRANTED &&
            !preferences.getBoolean("asked", false)) {
            try {
                requestPermissions(arrayOf(android.Manifest.permission.POST_NOTIFICATIONS), 36)
                preferences.edit().putBoolean("asked", true).apply()
                return
            } catch (_: SecurityException) {
                // The device may only allow the user to change it in Settings.
            }
        }
        val manager = getSystemService(NotificationManager::class.java)
        val channel = manager.getNotificationChannel(KeystoneVpnService.STATUS_CHANNEL)
        val intent = if (manager.areNotificationsEnabled() && channel != null) {
            Intent(Settings.ACTION_CHANNEL_NOTIFICATION_SETTINGS)
                .putExtra(Settings.EXTRA_CHANNEL_ID, channel.id)
        } else Intent(Settings.ACTION_APP_NOTIFICATION_SETTINGS)
        openSystemScreen(intent.putExtra(Settings.EXTRA_APP_PACKAGE, packageName))
    }

    override fun onRequestPermissionsResult(code: Int, permissions: Array<out String>, results: IntArray) {
        super.onRequestPermissionsResult(code, permissions, results)
        if (code == 36 && !isFinishing && !isDestroyed) updateNotificationButton()
    }

    private fun chooseSessionMode() {
        val live = KeystoneVpnService.activeSession ?: return
        if (live.confirmed() == null) return render()
        modeDialog(live, unlocked = { foreground && deviceUnlocked() }, refresh = ::render).showProtected()
    }

    private fun describe(snapshot: JSONObject, metrics: JSONObject): String {
        val profile = modeLabel(snapshot.optString("active_mode", metrics.getString("profile")))
        val network = when (metrics.getString("underlay")) {
            "Cellular" -> words("Cellular", "Мобильная сеть")
            "Wifi" -> words("Wifi", "Wi-Fi")
            "Unknown" -> words("Unknown", "Сеть неизвестна")
            else -> metrics.getString("underlay")
        }
        val cost = if (metrics.getBoolean("metered")) words("metered", "тарифицируемая")
                   else words("unmetered", "безлимитная")
        val rows = mutableListOf("$profile · $network · $cost")
        val live = KeystoneVpnService.activeSession
        if (live != null && live.requested != live.saved) {
            rows += words("Next VPN session · ", "Следующий сеанс VPN · ") + modeLabel(live.saved)
        }
        if (snapshot.optBoolean("mode_limited")) {
            rows += limitLabel(snapshot)
            rows += words("When limits end · ", "После снятия ограничений · ") +
                modeLabel(snapshot.getString("requested_mode"))
        }
        val internet = metrics.getBoolean("internet_profile")
        if (internet) {
            rows += if (metrics.getBoolean("neighbor_reachable")) words("Neighbor reachable", "Сосед доступен")
                    else words("No reachable neighbor", "Нет доступного соседа")
            rows += if (metrics.getBoolean("exit_verified")) words("Selected exit verified", "Выбранный выход подтверждён")
                    else words("Awaiting exit verification", "Ожидание подтверждения выхода")
            rows += if (metrics.getBoolean("external_reply")) words("External reply observed", "Получен внешний ответ")
                    else words("External availability unconfirmed", "Внешняя доступность не подтверждена")
            if (!snapshot.isNull("reply_age_s")) {
                val age = snapshot.getLong("reply_age_s")
                rows += words("Last reply $age s ago", "Последний ответ $age с назад")
            }
            when (snapshot.optString("last_change")) {
                "relay_changed" -> rows += words("Relay switched, same exit", "Сменился ретранслятор, выход прежний")
                "exit_session_reestablished" -> rows += words("Exit session renewed", "Сессия выхода обновлена")
                "exit_changed" -> rows += words("Exit changed", "Выход изменён")
            }
        }
        val path = if (internet) words("Exit", "Выход") else words("Peer", "Устройство")
        metrics.optJSONObject("rtt")?.let {
            rows += "$path RTT · " + words("ms", "мс") + " · n=" + it.getInt("count")
            rows += "p50 %.1f · p95 %.1f · p99 %.1f".format(
                it.getDouble("p50_ms"), it.getDouble("p95_ms"), it.getDouble("p99_ms"))
            rows += words("Jitter", "Джиттер") + " %.1f ".format(it.getDouble("jitter_ms")) + words("ms", "мс")
        }
        rows += words("KNP bytes today", "Байт KNP за день")
        rows += words("Own", "Свой трафик") + " " + metrics.getLong("own_bytes") + " · " +
            words("Transit", "Транзит") + " " + metrics.getLong("transit_bytes")
        rows += words("Overhead", "Служебный") + " " + metrics.getLong("overhead_bytes") + " · " +
            words("including route checks", "из них проверки пути") + " " + metrics.getLong("route_check_bytes")
        rows += words("Phone relay unavailable · Exit operation off", "Транзит на телефоне недоступен · Выход выключен")
        return rows.joinToString("\n")
    }

    private fun saveDiagnostics(snapshot: JSONObject) {
        val contents = try {
            diagnosticDocument(snapshot, checkNotNull(packageManager.getPackageInfo(packageName, 0).versionName))
        } catch (_: Exception) {
            message(words("Could not verify the diagnostics. Nothing was saved.",
                "Не удалось проверить данные диагностики. Файл не сохранён."))
            return
        }
        AlertDialog.Builder(this)
            .setTitle(words("Review diagnostics", "Проверка диагностики"))
            .setMessage(contents)
            .setNegativeButton(android.R.string.cancel, null)
            .setPositiveButton(words("Save", "Сохранить")) { _, _ ->
                requests.pendingExport = contents
                if (!openSystemScreen(Intent(Intent.ACTION_CREATE_DOCUMENT).apply {
                    addCategory(Intent.CATEGORY_OPENABLE)
                    type = "application/json"
                    putExtra(Intent.EXTRA_TITLE, "keystone-diagnostics.json")
                }, 33)) requests.pendingExport = null
            }.showProtected()
    }

    private fun <T : Any> transferDocument(uri: Uri, mode: String, work: (DocumentIo) -> T?,
                                           display: MainActivity.(T?) -> Unit) {
        if (!documentBusy.compareAndSet(false, true)) {
            message(words("Another file operation is still in progress. You can enter a code manually.",
                "Работа с другим файлом ещё не завершена. Код можно ввести вручную."))
            return
        }
        val request = CancellationSignal()
        documentRequest = request
        val resolver = applicationContext.contentResolver
        val owner = WeakReference(this)
        val main = handler
        val timeout = Runnable {
            val activity = owner.get() ?: return@Runnable
            if (activity.documentRequest === request) {
                activity.documentRequest = null
                request.cancel()
                if (!activity.isFinishing && !activity.isDestroyed) {
                    activity.message(activity.words("The file operation timed out. Check the selected file.",
                        "Истекло время ожидания. Проверьте выбранный файл."))
                }
            }
        }
        main.postDelayed(timeout, 30_000)
        Thread {
            // The implicit receiver overload captures MainActivity in the
            // Runnable, keeping its entire view tree alive if a provider stalls.
            val result = kotlin.runCatching {
                require(uri.scheme == ContentResolver.SCHEME_CONTENT && !uri.authority.isNullOrBlank())
                requireNotNull(resolver.openAssetFileDescriptor(uri, mode, request)).use { file ->
                    request.throwIfCanceled()
                    work(DocumentIo(file, request))
                }
            }.getOrNull()
            main.removeCallbacks(timeout)
            documentBusy.set(false)
            main.post {
                val activity = owner.get() ?: return@post
                if (activity.documentRequest !== request || activity.isFinishing || activity.isDestroyed) return@post
                activity.documentRequest = null
                activity.display(result)
            }
        }.start()
    }

    private fun readSetupFile(uri: Uri, device: String) {
        transferDocument(uri, "r", { file ->
            VpnProfile.setupDocument(file.read(VpnProfile.SETUP_DOCUMENT_LIMIT), device)
        }) { reviewSetup(it) }
    }

    // A personal invitation supplies the first contact. Backup invitations
    // still require an independently selected destination.
    private fun chooseInvitation(target: String? = null) {
        val pin = connectionField().apply {
            hint = words("Full NodeId from the operator", "Полный NodeId от владельца")
        }
        val dialog = AlertDialog.Builder(this)
            .setTitle(words("Verify the contact identity", "Проверка идентификатора контакта"))
        if (target == null) {
            dialog.setMessage(words(
                "Ask the peer operator for their full NodeId separately from the signed file. Enter it here, then choose the file on this device.",
                "Получите у владельца узла полный NodeId отдельно от подписанного файла. Введите его здесь и выберите файл на устройстве."))
        }
        dialog.setView(pin).setPositiveButton(words("Choose file", "Выбрать файл")) { _, _ ->
            val expected = VpnProfile.fieldValue(pin.text).orEmpty().lowercase(java.util.Locale.ROOT)
            if (!expected.matches(Regex("[0-9a-f]{64}"))) {
                message(words("A full 64-digit NodeId is required.", "Нужны все 64 цифры NodeId."))
            } else {
                requests.importTarget = target.orEmpty()
                requests.importPin = expected
                if (!openSystemScreen(Intent(Intent.ACTION_OPEN_DOCUMENT).apply {
                    addCategory(Intent.CATEGORY_OPENABLE)
                    type = "*/*"
                    if (target == null) putExtra(Intent.EXTRA_LOCAL_ONLY, true)
                }, if (target == null) 34 else 32)) {
                    requests.importTarget = ""
                    requests.importPin = ""
                }
            }
        }.setNegativeButton(android.R.string.cancel, null).showProtected()
    }

    private fun manageContacts(target: String) {
        val prefs = getSharedPreferences("peer", MODE_PRIVATE)
        val review = runCatching { VpnProfile.reviewContacts(prefs, target) }.getOrElse {
            message(words("Check the destination NodeId and saved contacts.", "Проверьте NodeId назначения и сохранённые контакты."))
            return
        }
        val rows = review.usable
        if (review.rejected.isNotEmpty()) {
            val invalid = review.rejected.joinToString("\n\n") { (pin, address) ->
                val safe = address.takeIf { it.matches(Regex("[0-9a-fA-F.:\\[\\]]{1,64}")) }
                if (safe == null) pin else "$pin\n$safe"
            }
            AlertDialog.Builder(this)
                .setTitle(words("Unsupported backup addresses", "Недопустимые резервные адреса"))
                .setMessage(invalid + "\n\n" + words(
                    "These contacts block connection. Remove only those listed above? Other contacts will be kept.",
                    "Эти контакты блокируют подключение. Удалить только указанные выше? Остальные контакты сохранятся."))
                .setPositiveButton(words("Remove listed", "Удалить указанные")) { _, _ ->
                    val saved = runCatching {
                        VpnProfile.reviewContacts(prefs, target) == review && VpnProfile.saveContacts(prefs, target, rows)
                    }.getOrDefault(false)
                    if (saved) manageContacts(target)
                    else message(words("Could not save contacts", "Не удалось сохранить контакты"))
                }.setNegativeButton(android.R.string.cancel, null).showProtected()
            return
        }
        val choices = rows.map { (id, addr) -> "${id.take(12)}…   $addr" } +
            if (rows.size < 3) listOf(words("Import signed invitation…", "Импорт подписанного приглашения…")) else emptyList()
        AlertDialog.Builder(this).setTitle(words("Backup contacts for this destination", "Резервные контакты для этого узла"))
            .setItems(choices.toTypedArray()) { _, index ->
                if (index < rows.size) {
                    val (id, addr) = rows[index]
                    AlertDialog.Builder(this).setMessage("$id\n$addr")
                        .setPositiveButton(words("Remove", "Удалить")) { _, _ ->
                            val saved = runCatching {
                                VpnProfile.reviewContacts(prefs, target) == review &&
                                    VpnProfile.saveContacts(prefs, target, rows.filterIndexed { i, _ -> i != index })
                            }.getOrDefault(false)
                            if (!saved)
                                message(words("Could not save contacts", "Не удалось сохранить контакты"))
                        }.setNegativeButton(android.R.string.cancel, null).showProtected()
                } else {
                    chooseInvitation(target)
                }
            }.setNegativeButton(android.R.string.cancel, null).showProtected()
    }

    private fun importContact(uri: Uri, target: String?, pin: String) {
        transferDocument(uri, "r", { file ->
            val bytes = file.read(32768)
            Bridge.invitation(bytes, pin)
        }) { endpoint -> reviewContact(target, pin, endpoint) }
    }

    private fun reviewContact(target: String?, pin: String, endpoint: String?) {
        fun editableTarget() = hasKey && !local.active && currentStatus() == "Stopped" &&
            if (target == null) !internetMode.isChecked else VpnProfile.fieldValue(selectedTarget.text) == target
        if (endpoint == null) {
            message(words("Check the invitation signature, expiry, NodeId and TLS address.",
                "Проверьте подпись, срок действия, NodeId и TLS-адрес приглашения."))
        } else if (!editableTarget()) {
            message(words("Check the connection and destination before importing the invitation again.",
                "Проверьте подключение и назначение перед повторным импортом приглашения."))
        } else if (target == null) {
            AlertDialog.Builder(this).setTitle(words("Use this personal peer?", "Выбрать этот личный узел?"))
                .setMessage("$pin\n$endpoint\n\n" + words(
                    "This fills the peer and contact fields. Tap Connect to request the personal route. Internet and DNS keep using Android's routes.",
                    "Будут заполнены поля узла и адреса. Для связи с узлом нажмите «Подключиться». Интернет и DNS сохранят маршруты Android."))
                .setPositiveButton(words("Use peer", "Выбрать узел")) { _, _ ->
                    if (editableTarget()) {
                        selectedTarget.setText(pin)
                        primaryEndpoint.setText(endpoint)
                    } else {
                        message(words("Disconnect and select personal peer mode first.",
                            "Сначала отключитесь и выберите режим личного узла."))
                    }
                }.setNegativeButton(android.R.string.cancel, null).showProtected()
        } else {
            AlertDialog.Builder(this).setTitle(words("Allow this neighbor?", "Разрешить этого соседа?"))
                .setMessage("$pin\n$endpoint\n\n" + words("Destination", "Назначение") + "\n$target")
                .setNeutralButton(words("Use as primary", "Сделать основным")) { _, _ ->
                    if (editableTarget() && (pin == target.lowercase() || internetMode.isChecked)) {
                        primaryEndpoint.setText(endpoint)
                        primaryRelay.setText(if (pin == target.lowercase()) "" else pin)
                    } else message(words("Check the selected destination and exit mode.", "Проверьте выбранное назначение и режим выхода."))
                }
                .setPositiveButton(words("Allow contact", "Разрешить")) { _, _ ->
                    val prefs = getSharedPreferences("peer", MODE_PRIVATE)
                    val saved = runCatching {
                        require(editableTarget())
                        val rows = VpnProfile.contacts(prefs, target)
                        rows.size < 3 && VpnProfile.saveContacts(prefs, target, (rows + (pin to endpoint)).distinct())
                    }.getOrDefault(false)
                    if (!saved)
                        message(words("Could not add this contact.", "Не удалось добавить контакт."))
                }.setNegativeButton(android.R.string.cancel, null).showProtected()
        }
    }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        requestWindowFeature(android.view.Window.FEATURE_NO_TITLE)
        window.protectInput()
        if (Build.VERSION.SDK_INT >= 33) setRecentsScreenshotEnabled(false)
        requests = lastNonConfigurationInstance as? Requests ?: Requests().apply {
            interrupted = savedInstanceState != null
        }
        setContentView(TextView(this).apply {
            gravity = Gravity.CENTER
            textSize = 18f
            text = words("Opening device key…", "Чтение ключа устройства…")
            setTextColor(primaryText)
            setBackgroundColor(Color.parseColor(if (dark) "#101917" else "#F7FAF9"))
        })
        openIdentity(this)
    }

    private fun identityReady(own: String?) {
        if (isFinishing || isDestroyed) return
        val screen = requests.screen
        requests.screen = null
        val lostDraft = requests.interrupted || (screen != null && screen.fields == null)
        // Key loading may finish before onResume or while a system picker
        // covers us. Keep the notice until it can actually be presented.
        requests.interrupted = lostDraft
        val prefs = getSharedPreferences("peer", MODE_PRIVATE)
        fun dp(value: Int) = (value * resources.displayMetrics.density + 0.5f).toInt()
        val pad = dp(16)
        val page = LinearLayout(this).apply {
            isSaveFromParentEnabled = false
            orientation = LinearLayout.VERTICAL
            setBackgroundColor(Color.parseColor(if (dark) "#101917" else "#F7FAF9"))
        }
        val header = LinearLayout(this).apply {
            gravity = Gravity.CENTER_VERTICAL
            setPadding(pad, dp(8), pad, 0)
        }
        header.addView(TextView(this).apply {
            text = clientName
            setTextColor(primaryText)
            textSize = 23f
            typeface = Typeface.create("sans-serif-medium", Typeface.NORMAL)
            isAccessibilityHeading = true
        }, LinearLayout.LayoutParams(0, -2, 1f))
        val toggle = Button(this, null, android.R.attr.borderlessButtonStyle).apply {
            isAllCaps = false
            minimumHeight = dp(48)
            setTextColor(accent)
            setOnClickListener { showSettings(!expanded); render() }
        }
        header.addView(toggle)
        page.addView(header)
        val scroll = ScrollView(this).apply { isFillViewport = true }
        page.addView(scroll, LinearLayout.LayoutParams(LinearLayout.LayoutParams.MATCH_PARENT, 0, 1f))
        val overview = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setPadding(pad, pad, pad, pad)
            isFocusableInTouchMode = true
        }
        scroll.addView(overview)
        val column = LinearLayout(this).apply { orientation = LinearLayout.VERTICAL }
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.R) {
            // Target SDK 35 uses edge-to-edge by default on Android 15.
            if (Build.VERSION.SDK_INT < 35) {
                @Suppress("DEPRECATION")
                window.setDecorFitsSystemWindows(false)
            }
            page.setOnApplyWindowInsetsListener { view, insets ->
                val bars = insets.getInsets(WindowInsets.Type.systemBars() or WindowInsets.Type.displayCutout())
                val ime = insets.getInsets(WindowInsets.Type.ime())
                view.setPadding(bars.left, bars.top, bars.right, maxOf(ime.bottom, bars.bottom))
                insets
            }
        }
        fun label(text: String, container: LinearLayout = column) =
            TextView(this).also { it.text = text; container.addView(it) }
        fun input(title: String, hint: String, key: String, container: LinearLayout = column): EditText {
            val name = label(title, container)
            return connectionField().also {
                it.id = View.generateViewId()
                name.labelFor = it.id
                it.hint = hint
                it.setText(prefs.getString(key, ""))
                container.addView(it)
                editable.add(it)
            }
        }
        mark = object : View(this) {
            private val ink = Paint(Paint.ANTI_ALIAS_FLAG).apply { strokeCap = Paint.Cap.ROUND }
            override fun onDraw(canvas: Canvas) {
                val radius = minOf(width, height) * .5f
                canvas.translate(width * .5f, height * .5f)
                ink.color = if (isActivated || isSelected) accent else subdued
                ink.alpha = 24
                canvas.drawCircle(0f, 0f, radius, ink)
                ink.alpha = 255
                ink.strokeWidth = radius * .09f
                val x = radius * .41f
                if (isSelected) {
                    canvas.drawCircle(0f, 0f, radius * .18f, ink)
                    ink.style = Paint.Style.STROKE
                    canvas.drawCircle(0f, 0f, x, ink)
                    ink.style = Paint.Style.FILL
                    return
                }
                if (isActivated) canvas.drawLine(-x, 0f, x, 0f, ink)
                else {
                    canvas.drawLine(-x, 0f, -x * .45f, 0f, ink)
                    canvas.drawLine(x, 0f, x * .45f, 0f, ink)
                }
                canvas.drawCircle(-x, 0f, radius * .15f, ink)
                canvas.drawCircle(x, 0f, radius * .15f, ink)
            }
        }
        overview.addView(mark, LinearLayout.LayoutParams(dp(96), dp(96)).apply {
            gravity = Gravity.CENTER_HORIZONTAL
            bottomMargin = dp(24)
        })
        status = label(words("Reading VPN status…", "Определение состояния VPN…"), overview).apply {
            typeface = Typeface.create("sans-serif-medium", Typeface.NORMAL)
            setTextColor(primaryText)
            accessibilityLiveRegion = View.ACCESSIBILITY_LIVE_REGION_POLITE
        }
        scope = label("", overview).apply {
            setTextColor(subdued)
            setLineSpacing(dp(2).toFloat(), 1f)
        }
        clockWarning = label("", overview).apply {
            visibility = View.GONE
            accessibilityLiveRegion = View.ACCESSIBILITY_LIVE_REGION_POLITE
        }
        sessionMode = Button(this).apply {
            visibility = View.GONE
            isAllCaps = false
            setOnClickListener { chooseSessionMode() }
        }
        overview.addView(sessionMode)
        protection = Button(this).apply {
            visibility = View.GONE
            isAllCaps = false
            setOnClickListener { protectionHelp() }
        }
        overview.addView(protection)
        overview.addView(column)
        retryExit = Button(this).apply {
            visibility = View.GONE
            isAllCaps = false
            text = words("Reconnect to exit", "Переподключиться к выходу")
            setOnClickListener { confirmRetry() }
        }
        overview.addView(retryExit)
        forgetVpnPeer = Button(this).apply {
            visibility = View.GONE
            setOnClickListener {
                if (local.active || currentStatus() != "Stopped") return@setOnClickListener
                val discovery = vpnChoice.discoveryOnly
                val saved = rememberedVpnPeers.orEmpty()
                val contact = if (saved.isEmpty()) "" else vpnPeerList(saved) + "\n\n"
                AlertDialog.Builder(this@MainActivity)
                    .setTitle(if (discovery) words("Allow local discovery?", "Разрешить поиск в локальной сети?")
                        else if (saved.size > 1) words("Forget VPN peers?", "Забыть VPN-контакты?")
                        else words("Forget VPN peer?", "Забыть VPN-контакт?"))
                    .setMessage(if (discovery) words(
                        "The next time you connect without a VPN, nearby devices can see your local IP and session ID. Nothing connects now.",
                        "При следующем подключении без VPN устройства в локальной сети увидят ваш IP и ID сеанса. Сейчас подключения не будет.")
                        else contact + words(
                        "This restores your previous mode without connecting. Your device ID and other profiles stay the same.",
                        "Вернётся прежний режим без подключения. ID устройства и другие профили сохранятся."))
                    .setPositiveButton(if (discovery) words("Allow", "Разрешить") else words("Forget", "Забыть")) { _, _ ->
                        if (!local.active && currentStatus() == "Stopped" && discovery == vpnChoice.discoveryOnly) {
                            if (vpnChoice.forget()) {
                                vpnPeers = null
                                vpnDraft = null
                                rememberedVpnPeers = null
                                local.clearVpnNotice()
                                render()
                                showSettings(false)
                            } else message(words("Could not update VPN settings.", "Не удалось изменить настройки VPN."))
                        }
                    }.setNegativeButton(android.R.string.cancel, null).showProtected()
            }
        }
        column.addView(forgetVpnPeer)
        editable.add(forgetVpnPeer)
        if (packageName == "org.keystone.net.preview") {
            label(words(
                "Preview uses a separate device key and profiles. Use the ID below for test connections. Keep the original app and its data.",
                "У Preview отдельный ключ устройства и свои профили. Для тестового подключения используйте ID ниже. Сохраните основное приложение и его данные."))
        }
        label(words("This device's NodeId", "NodeId этого устройства"))
        hasKey = own != null
        setupDevice = own
        rememberedVpnPeers = own?.let(vpnChoice::read)
        label(own ?: words(
            "Device key unavailable. Keep app data and restore the original identity before connecting.",
            "Ключ устройства недоступен. Сохраните данные приложения и восстановите исходный ключ перед подключением."
        )).setTextIsSelectable(true)
        fun copyIdentity() {
            if (own == null) return
            getSystemService(ClipboardManager::class.java).setPrimaryClip(ClipData.newPlainText("Keystone NodeId", own))
            if (Build.VERSION.SDK_INT < 33) Toast.makeText(this, words("Public NodeId copied", "Публичный NodeId скопирован"),
                Toast.LENGTH_SHORT).show()
        }
        enterCode = Button(this)
        profileControls = LinearLayout(this).apply { orientation = LinearLayout.VERTICAL }
        if (own != null) {
            column.addView(Button(this).apply {
                text = words("Copy public NodeId", "Скопировать публичный NodeId")
                setOnClickListener { copyIdentity() }
            })
            profileControls.addView(enterCode)
            editable.add(enterCode)
        }
        reviewProfile = Button(this).apply {
            isAllCaps = false
            text = words("VPN session profile", "Профиль сеанса VPN")
            visibility = View.GONE
            setOnClickListener { showSessionProfile() }
        }
        column.addView(reviewProfile)
        column.addView(profileControls)
        revokeExit = Button(this).apply {
            isAllCaps = false
            text = words("Revoke exit approval", "Отозвать разрешение на выход")
            visibility = View.GONE
            setOnClickListener { confirmRevocation() }
        }
        column.addView(revokeExit)
        nearby = CheckBox(this).apply { text = words("Nearby participants", "Участники рядом") }
        profileControls.addView(nearby)
        editable.add(nearby)
        val form = LinearLayout(this).apply { orientation = LinearLayout.VERTICAL }
        profileControls.addView(form)
        val mode = CheckBox(this).apply {
            text = words("Internet through a chosen exit", "Интернет через выбранный выход")
            isChecked = prefs.getBoolean("internet", false)
        }
        form.addView(mode)
        editable.add(mode)
        val pairing = LinearLayout(this).apply { orientation = LinearLayout.VERTICAL }
        form.addView(pairing)
        if (own != null) {
            label(words(
                "No account needed. Share your public NodeId privately with the peer operator so they can allow this device.",
                "Аккаунт не нужен. Передайте публичный NodeId владельцу узла по личному каналу, чтобы он разрешил подключение."), pairing)
            val invitation = Button(this).apply {
                text = words("Import peer invitation", "Импорт приглашения узла")
                setOnClickListener { chooseInvitation() }
            }
            pairing.addView(invitation)
            editable.add(invitation)
        }
        val peer = input(words("Peer or exit NodeId", "NodeId участника или выхода"),
            words("64 hexadecimal digits", "64 шестнадцатеричные цифры"), "id", form)
        val endpoint = input(words("Contact TLS endpoint", "TLS-адрес контакта"),
            words("Numeric IP and port", "IP-адрес и порт"), "endpoint", form)
        val settings = LinearLayout(this).apply { orientation = LinearLayout.VERTICAL }
        form.addView(settings)
        val firstHop = input(words("Relay NodeId (optional)", "NodeId ретранслятора (необязательно)"),
            words("Leave empty for direct exit", "Оставьте пустым для прямого выхода"), "first_hop", settings)
        selectedTarget = peer
        primaryEndpoint = endpoint
        primaryRelay = firstHop
        internetMode = mode
        val local4 = input(words("Assigned tunnel IPv4", "Назначенный IPv4"),
            words("IPv4 from exit operator", "IPv4 от оператора выхода"), "local4", settings)
        val local6 = input(words("Assigned tunnel IPv6", "Назначенный IPv6"),
            words("IPv6 from exit operator", "IPv6 от оператора выхода"), "local6", settings)
        val dns = input(words("Tunnel DNS addresses", "DNS-адреса туннеля"),
            words("One or two numeric IPs, comma-separated", "Один или два IP-адреса через запятую"), "dns", settings)
        val modes = VpnProfile.MODES
        val modePrompt = label(words("Resource mode", "Режим расхода ресурсов"), form)
        resourceMode = Spinner(this).apply {
            id = View.generateViewId()
            modePrompt.labelFor = id
            adapter = ArrayAdapter(this@MainActivity, android.R.layout.simple_spinner_dropdown_item, modes.map { modeLabel(it) })
            setSelection(modes.indexOf(prefs.getString("resource_mode", "Normal")).coerceAtLeast(0))
        }
        form.addView(resourceMode)
        editable.add(resourceMode)
        val manage = Button(this).apply {
            text = words("Manage backup contacts", "Резервные контакты")
            setOnClickListener { manageContacts(VpnProfile.fieldValue(peer.text).orEmpty()) }
        }
        form.addView(manage)
        editable.add(manage)
        val named = getSharedPreferences("named-profiles", MODE_PRIVATE)
        val fields = listOf(peer, endpoint, firstHop, local4, local6, dns)
        fun formValues(): List<String>? {
            return fields.map { field ->
                VpnProfile.fieldValue(field.text) ?: run {
                    message(words("A connection field is too long. Check the complete value before continuing.",
                        "Слишком длинное поле подключения. Проверьте значение целиком."))
                    return null
                }
            }
        }
        draftFields = fields
        val draft = screen?.fields
        if (draft != null && draft.size == fields.size && currentStatus() == "Stopped") {
            fields.zip(draft).forEach { (field, value) -> field.setText(value) }
            mode.isChecked = screen.internet
            nearby.isChecked = screen.nearby
            resourceMode.setSelection(screen.mode.coerceIn(modes.indices))
        } else if (!lostDraft && screen == null && own != null && !prefs.contains("id") && !prefs.contains("endpoint") &&
                !mode.isChecked && fields.all { it.text.isEmpty() } && named.all.isEmpty()) {
            // Populate this new draft once. A later blank, edited or invalid
            // field must never fall back to a contact from the APK.
            if (assets.list("")?.contains("keystone-peer.txt") == true) {
                val packaged = runCatching {
                    val data = assets.open("keystone-peer.txt").use { it.readBytes() }
                    VpnProfile.packagedPeer(String(data, Charsets.US_ASCII), own)
                }.getOrNull()
                if (packaged != null) {
                    bundledPeer = packaged
                    peer.setText(packaged.target)
                    endpoint.setText(packaged.endpoint)
                } else message(words("Invalid peer in this APK. Check with the operator.",
                    "В APK неверно указан узел. Свяжитесь с оператором."))
            } else nearby.isChecked = true
        }
        val profiles = Button(this).apply {
            text = words("Saved profiles", "Сохранённые профили")
            setOnClickListener {
                val names = named.all.keys.sorted()
                val actions = names + if (names.size < 8) listOf(words("Save current settings…", "Сохранить текущие настройки…")) else emptyList()
                AlertDialog.Builder(this@MainActivity).setTitle(text)
                    .setItems(actions.toTypedArray()) { _, index ->
                        if (index == names.size) {
                            val values = formValues() ?: return@setItems
                            val error = runCatching { VpnProfile.parseForm(mode.isChecked, values) }.exceptionOrNull()
                            if (error != null) {
                                profileError(error, words("Complete the connection fields first.", "Заполните данные подключения."))
                            } else {
                                val name = EditText(this@MainActivity).apply { setSingleLine(); hint = words("Profile name", "Имя профиля") }
                                AlertDialog.Builder(this@MainActivity).setView(name).setPositiveButton(words("Save", "Сохранить")) { _, _ ->
                                    val key = VpnProfile.fieldValue(name.text).orEmpty()
                                    val record = org.json.JSONObject().put("fields", org.json.JSONArray(values))
                                        .put("internet", mode.isChecked).put("mode", modes[resourceMode.selectedItemPosition])
                                    if (key.isEmpty() || key.length > 40 || named.contains(key) ||
                                        !named.edit().putString(key, record.toString()).commit())
                                        message(words("Choose a new name (1–40 characters).", "Выберите новое имя (1–40 символов)."))
                                }.setNegativeButton(android.R.string.cancel, null).showProtected()
                            }
                        } else {
                            val key = names[index]
                            AlertDialog.Builder(this@MainActivity).setTitle(key)
                                .setMessage(words(
                                    "Removing a saved profile keeps the current exit approval.",
                                    "Удаление профиля сохранит действующее разрешение на выход."))
                                .setPositiveButton(words("Load profile", "Выбрать профиль")) { _, _ ->
                                    val result = runCatching {
                                        val r = org.json.JSONObject(named.getString(key, "")!!)
                                        val values = r.getJSONArray("fields")
                                        require(values.length() == fields.size)
                                        val strings = List(fields.size) { values.getString(it) }
                                        VpnProfile.restoreForm(r.getBoolean("internet"), strings)
                                        fields.zip(strings).forEach { (field, value) -> field.setText(value) }
                                        mode.isChecked = r.getBoolean("internet")
                                        nearby.isChecked = false
                                        resourceMode.setSelection(modes.indexOf(r.getString("mode")).coerceAtLeast(0))
                                    }
                                    if (result.isFailure) message(words("Profile unavailable.", "Профиль недоступен."))
                                }.setNeutralButton(words("Remove", "Удалить")) { _, _ -> named.edit().remove(key).commit() }
                                .setNegativeButton(android.R.string.cancel, null).showProtected()
                        }
                    }.setNegativeButton(android.R.string.cancel, null).showProtected()
            }
        }
        profileControls.addView(profiles)
        editable.add(profiles)
        fun updateMode() {
            form.visibility = if (nearby.isChecked) View.GONE else View.VISIBLE
            settings.visibility = if (mode.isChecked) View.VISIBLE else View.GONE
            pairing.visibility = if (mode.isChecked) View.GONE else View.VISIBLE
            if (currentStatus() == "Stopped") updateScope(true, null, false)
        }
        mode.setOnCheckedChangeListener { _, _ -> updateMode() }
        nearby.setOnCheckedChangeListener { _, _ -> updateMode() }
        updateMode()

        showSettings = { open ->
            expanded = open
            showRevokeExit(!local.active && currentStatus() == "Stopped")
            if (open) protection.visibility = View.GONE
            toggle.text = if (open) words("Done", "Готово") else words("Settings", "Настройки")
            column.visibility = if (open) View.VISIBLE else View.GONE
            mark.visibility = if (open) View.GONE else View.VISIBLE
            overview.gravity = if (open) Gravity.TOP else Gravity.CENTER
            status.gravity = if (open) Gravity.START else Gravity.CENTER
            status.textSize = if (open) 19f else 27f
            scope.gravity = status.gravity
            scope.textSize = if (open) 14f else 16f
            scope.setPadding(0, dp(8), 0, dp(16))
            if (!open) getSystemService(InputMethodManager::class.java).hideSoftInputFromWindow(page.windowToken, 0)
            overview.requestFocus()
            scroll.scrollTo(0, 0)
            if (currentStatus() == "Stopped") updateScope(true, null, false)
        }
        showSettings(screen?.expanded == true || lostDraft)

        fun submit(selected: VpnProfile, fromCode: Boolean) {
            val route = runCatching { selected.withTunnelContacts(prefs) }.getOrNull()
            if (own == null || route == null || !route.hasRemoteContacts(own)) {
                message(words(
                    "Check the destination and backup contacts. Use another device's NodeId and contact addresses different from the tunnel addresses.",
                    "Проверьте назначение и резервные контакты. Укажите NodeId другого устройства. Адреса контактов не должны совпадать с адресами туннеля."))
                return
            }
            val approval = selected.approvalRecord()
            fun save() {
                if (currentStatus() != "Stopped" || local.active || !hasKey) return
                if (vpnChoice.selected || cm.activeVpn() != null) return vpnChanged()
                if (!route.contactsUnchanged(prefs)) {
                    message(words("Backup contacts changed. Review the connection again.",
                        "Резервные контакты изменились. Проверьте подключение ещё раз."))
                    return
                }
                if (fromCode) {
                    peer.setText(selected.target)
                    endpoint.setText(selected.endpoint)
                    firstHop.setText("")
                    local4.setText(selected.assigned[0].hostAddress)
                    local6.setText(selected.assigned[1].hostAddress)
                    dns.setText(selected.resolvers.single().hostAddress)
                    mode.isChecked = true
                    nearby.isChecked = false
                }
                val values = formValues() ?: return
                val current = runCatching { VpnProfile.parseForm(mode.isChecked, values) }.getOrNull()
                if (current != selected) {
                    message(words("The connection changed. Review it again.",
                        "Параметры подключения изменились. Проверьте их ещё раз."))
                    return
                }
                if (!prefs.edit().putString("id", selected.target).putString("endpoint", values[1])
                        .putString("first_hop", values[2])
                        .putString("local4", values[3]).putString("local6", values[4])
                        .putString("dns", values[5]).putBoolean("internet", selected.internet)
                        .putString("resource_mode", modes[resourceMode.selectedItemPosition])
                        .putString("approved_profile", approval).putBoolean("resume", false).commit()) {
                    message(words("Could not save this profile", "Не удалось сохранить профиль"))
                    return
                }
                if (cm.activeVpn() != null) return vpnChanged()
                val intent = try { VpnService.prepare(this) } catch (_: RuntimeException) {
                    message(words("Android could not request VPN permission. Check the VPN settings.",
                        "Не удалось запросить разрешение. Проверьте настройки VPN в Android."))
                    return
                }
                val expected = route.copy(mode = modes[resourceMode.selectedItemPosition]).startDigest()
                if (intent != null) {
                    requests.vpn = expected
                    if (!openSystemScreen(intent, 31)) requests.vpn = null
                } else startTunnel(expected)
            }
            if (selected.internet && (fromCode || prefs.getString("approved_profile", "") != approval)) {
                val relay = if (selected.firstHop == selected.target) "" else
                    "\n\n" + words("First relay", "Первый ретранслятор") + "\n" + selected.firstHop
                val backups = if (route.backups.isEmpty()) "" else
                    "\n\n" + words("Keystone can switch to these saved contacts automatically. Check each NodeId and TLS address.",
                        "Keystone может автоматически перейти на сохранённые резервные контакты. Проверьте каждый NodeId и адрес TLS.") +
                    route.backupDetails(words("Backup contact", "Резервный контакт"))
                val review = stoppedDnsNotice() + "\n\n" + words("Check the exit NodeId independently with its operator.",
                    "Сверьте NodeId выхода с оператором по другому каналу.") +
                    "\n" + selected.target + relay + "\n\nTLS  " + selected.endpoint + backups +
                    "\nIP  " + selected.assigned.joinToString(", ") { it.hostAddress.orEmpty() } +
                    "\nDNS  " + selected.resolvers.joinToString(", ") { it.hostAddress.orEmpty() } +
                    "\n\n" + words("While connected, internet traffic and system DNS use this exit. Its operator can read unencrypted traffic.",
                        "При подключении интернет и системный DNS пойдут через этот выход. Оператор сможет читать незашифрованный трафик.")
                AlertDialog.Builder(this).setTitle(words("Use the selected exit?", "Использовать выбранный выход?"))
                    .setMessage(review)
                    .setPositiveButton(words("Use internet exit", "Разрешить интернет-выход")) { _, _ -> save() }
                    .setNegativeButton(android.R.string.cancel, null).showProtected()
            } else save()
        }
        reviewSetup = { selected ->
            when {
                selected == null -> message(words("Invalid setup code or wrong device. Check with the operator.",
                    "Код неверный или выдан другому устройству. Свяжитесь с оператором."))
                vpnChoice.selected || cm.activeVpn() != null -> vpnChanged()
                local.active || currentStatus() != "Stopped" || !hasKey ->
                    message(words("Disconnect before changing the exit.", "Отключитесь перед сменой выхода."))
                else -> submit(selected, true)
            }
        }
        fun promptCode() {
            if (own == null || local.active || currentStatus() != "Stopped") return
            val code = connectionField().apply {
                hint = words("Setup code", "Код подключения")
            }
            val choose = Button(this).apply {
                text = words("Open local .txt file…", "Открыть локальный файл .txt…")
                isAllCaps = false
            }
            val dialog = AlertDialog.Builder(this).setTitle(words("Set up connection", "Настройка подключения"))
                .setMessage(words("Send your public NodeId to a trusted operator. Paste their code or open a file with one code for this device.",
                    "Передайте публичный NodeId доверенному оператору. Вставьте код или откройте файл с одним кодом для этого устройства."))
                .setView(LinearLayout(this).apply {
                    orientation = LinearLayout.VERTICAL
                    addView(code)
                    addView(choose)
                })
                .setNeutralButton(words("Copy ID", "Копировать ID")) { _, _ -> copyIdentity() }
                .setNegativeButton(android.R.string.cancel, null)
                .setPositiveButton(words("Review", "Проверить")) { _, _ ->
                    reviewSetup(runCatching { VpnProfile.setupCode(code.text.toString(), own) }.getOrNull())
                }.showProtected()
            choose.setOnClickListener {
                requests.choosingSetup = openSystemScreen(Intent(Intent.ACTION_OPEN_DOCUMENT).apply {
                    addCategory(Intent.CATEGORY_OPENABLE)
                    type = "text/plain"
                    putExtra(Intent.EXTRA_LOCAL_ONLY, true)
                }, 35)
                if (requests.choosingSetup) dialog.dismiss()
            }
        }
        // Temporary consent follows this Activity, VPN and draft. Remembering
        // the approved list requires one successful pinned handshake.
        fun verifyVpnPeers(network: Network, selected: List<VpnProfile>) {
            if (own == null || selected.size !in 1..VpnPeerChoice.MAX_PEERS ||
                selected.any { it.internet || it.target == own }) {
                message(words("Choose a different personal peer.", "Укажите другой личный контакт."))
                return
            }
            val many = selected.size > 1
            fun start(remember: Boolean) {
                if (local.active || currentStatus() != "Stopped" || isFinishing || isDestroyed) return
                if (network != cm.activeVpn()) return vpnChanged()
                val started = local.start(network, selected) {
                    if (currentStatus() == "Stopped" && cm.activeVpn() == network) {
                        vpnPeers = selected
                        vpnDraft = peerDraft()
                        if (remember) {
                            if (vpnChoice.remember(own, selected)) rememberedVpnPeers = selected
                            else message(words("Connected, but the selection could not be saved.",
                                "Связь установлена, но сохранить выбор не удалось."))
                        }
                    }
                }
                if (!started) {
                    message(if (many) words("Your VPN has no usable route to these peers. Check their addresses and VPN settings.",
                        "Через ваш VPN нет маршрута к этим контактам. Проверьте адреса и настройки VPN.")
                        else words("Your VPN has no usable route to this peer. Check the contact and VPN settings.",
                            "Через ваш VPN нет маршрута к контакту. Проверьте адрес и настройки VPN."))
                    return
                }
                showSettings(false)
            }
            if (network == displayedVpn && (selected == rememberedVpnPeers || selected.singleOrNull() == bundledPeer && selected.size == 1 ||
                    (selected == vpnPeers && vpnDraft == peerDraft()))) return start(false)
            val check = if (many) words(
                "Check every NodeId and address over a separate channel. Keystone tries these peers in order until one is verified.",
                "Сверьте каждый NodeId и адрес по другому каналу. Keystone проверит контакты по порядку до первого подтверждённого.")
                else words("Verify this NodeId with the peer over a separate channel.",
                    "Сверьте NodeId с владельцем контакта по другому каналу.")
            val consent = if (many) words(
                "Peers you contact can see your public ID. App traffic stays unchanged. Connect and remember saves the entire list after one peer is verified. Next time, tap Connect with any active VPN.",
                "Участники, с которыми вы свяжетесь, увидят ваш публичный ID. Трафик приложений не изменится. «Подключиться и запомнить» сохранит весь список после подтверждения одного контакта. В следующий раз нажмите «Подключиться» с любым активным VPN.")
                else words("The peer sees your public ID. App traffic stays unchanged. Remember this peer to reconnect through any active VPN when you tap Connect.",
                    "Контакт увидит ваш публичный ID. Трафик приложений не изменится. Запомните контакт для связи через любой активный VPN по кнопке «Подключиться».")
            AlertDialog.Builder(this)
                .setTitle(if (many) words("Verify VPN peers", "Проверка контактов для VPN")
                    else words("Verify VPN peer", "Проверка контакта для VPN"))
                .setMessage(check + "\n\n" + vpnPeerList(selected) + "\n\n" + consent)
                .setPositiveButton(words("Connect and remember", "Подключиться и запомнить")) { _, _ -> start(true) }
                .setNeutralButton(words("Connect once", "На один раз")) { _, _ -> start(false) }
                .setNegativeButton(android.R.string.cancel, null).showProtected()
        }
        fun serverSettings(network: Network) {
            if (own == null || local.active || currentStatus() != "Stopped") return
            val servers = connectionField(multiline = true).apply {
                hint = words("Server addresses", "Адреса серверов")
                minLines = 2
                maxLines = 4
            }
            AlertDialog.Builder(this).setTitle(words("VPN servers", "Серверы VPN"))
                .setMessage(words("Administrator settings · NodeId@IP:port, one per line.",
                    "Для администратора · NodeId@IP:порт, по одному в строке."))
                .setView(servers)
                .setNegativeButton(android.R.string.cancel, null)
                .setPositiveButton(words("Review", "Проверить")) { _, _ ->
                    val selected = runCatching {
                        val input = servers.text.toString()
                        require('|' !in input)
                        VpnPeerChoice.parse(input, own)
                    }.getOrNull()
                    if (selected == null) message(words("Check server addresses.", "Проверьте адреса серверов."))
                    else verifyVpnPeers(network, selected)
                }.showProtected()
        }
        enterCode.setOnClickListener {
            val vpn = cm.activeVpn()
            if (vpn != displayedVpn) vpnChanged()
            else if (vpn != null) serverSettings(vpn)
            else promptCode()
        }
        action = Button(this).apply {
            isAllCaps = false
            isEnabled = false
            textSize = 18f
            minimumHeight = dp(58)
            setTextColor(Color.parseColor(if (dark) "#00382D" else "#FFFFFF"))
            val shape = GradientDrawable().apply { setColor(accent); cornerRadius = dp(18).toFloat() }
            background = RippleDrawable(ColorStateList.valueOf(0x33FFFFFF), shape, null)
            setOnClickListener {
                val state = currentStatus()
                if (state == VpnShutdown.STATUS || showConnect != (state == "Stopped" && !local.active))
                    return@setOnClickListener
                val vpn = cm.activeVpn()
                if (local.active) {
                    local.stop()
                } else if (!showConnect) {
                    requestDisconnect()
                } else if (vpn != displayedVpn) {
                    vpnChanged()
                } else if (vpnChoice.selected && !vpnChoice.discoveryOnly) {
                    val saved = rememberedVpnPeers
                    if (vpn != null && saved != null) verifyVpnPeers(vpn, saved) else render()
                } else if (vpn != null) {
                    val approved = vpnPeers?.takeIf { vpnDraft == peerDraft() }
                    if (!vpnChoice.discoveryOnly && approved != null) verifyVpnPeers(vpn, approved)
                    else if (vpnChoice.discoveryOnly || nearby.isChecked || mode.isChecked ||
                        (peer.text.isBlank() && endpoint.text.isBlank())) {
                        // Persist the restriction before starting even an unsuccessful first attempt.
                        if (!vpnChoice.requireVpnForDiscovery()) {
                            render()
                            message(words("Could not save VPN-only mode. Connection stopped.",
                                "Не удалось сохранить режим «Только VPN». Подключение остановлено."))
                        } else if (local.start(vpn)) showSettings(false)
                        else message(words("VPN discovery unavailable. No LAN fallback.",
                            "Поиск через VPN недоступен. Поиск вне VPN выключен."))
                    } else {
                        val selected = runCatching {
                            VpnProfile.parse(false, requireNotNull(VpnProfile.fieldValue(peer.text)), "",
                                requireNotNull(VpnProfile.fieldValue(endpoint.text)), "", "", "")
                        }.getOrElse {
                            profileError(it, words("Check the personal peer ID and address.",
                                "Проверьте ID и адрес личного контакта."))
                            return@setOnClickListener
                        }
                        verifyVpnPeers(vpn, listOf(selected))
                    }
                } else if (vpnChoice.selected) {
                    render()
                } else if (nearby.isChecked) {
                    if (local.start()) showSettings(false)
                    else message(words("Connect to a private Wi-Fi or Ethernet network without a VPN. Then try again.",
                        "Подключитесь к частной сети Wi-Fi или Ethernet без VPN и повторите попытку."))
                } else if (!expanded && fields.all { it.text.isBlank() }) {
                    promptCode()
                } else {
                    val values = formValues() ?: return@setOnClickListener
                    val selected = runCatching { VpnProfile.parseForm(mode.isChecked, values) }.getOrElse {
                        profileError(it, words(it.message ?: "Check the tunnel profile", "Проверьте данные подключения в настройках."))
                        return@setOnClickListener
                    }
                    submit(selected, false)
                }
            }
        }
        systemPolicy = label("")
        column.addView(Button(this).apply { text = words("Android VPN settings", "Настройки VPN Android"); setOnClickListener {
            openSystemScreen(Intent(Settings.ACTION_VPN_SETTINGS))
        } })
        details = label("")
        export = Button(this).apply {
            text = words("Export diagnostics", "Экспорт диагностики")
            isEnabled = false
            setOnClickListener {
                val snapshot = KeystoneVpnService.currentDetails(currentStatus())
                if (snapshot?.optJSONObject("metrics") == null) {
                    render()
                    message(words("Waiting for fresh diagnostics", "Ожидаем обновления диагностики"))
                } else saveDiagnostics(snapshot)
            }
        }
        column.addView(export)
        notificationSettings = Button(this).apply {
            isAllCaps = false
            setOnClickListener { configureNotifications() }
        }
        column.addView(notificationSettings)
        page.addView(action, LinearLayout.LayoutParams(-1, -2).apply {
            setMargins(pad, dp(8), pad, pad)
        })
        setContentView(page)
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.R) {
            // The page draws behind the status bar. Match its icons to the page
            // after attachment, without overriding system navigation controls.
            if (Build.VERSION.SDK_INT < 35) {
                @Suppress("DEPRECATION")
                window.statusBarColor = Color.TRANSPARENT
            }
            page.post {
                val light = WindowInsetsController.APPEARANCE_LIGHT_STATUS_BARS
                window.insetsController?.setSystemBarsAppearance(if (dark) 0 else light, light)
            }
        }
        page.requestApplyInsets()
        if (foreground) resumeScreen()
    }
    private fun vpnChanged() {
        render()
        message(words("The VPN changed. Check the connection and tap Connect again.",
            "VPN изменился. Проверьте подключение и снова нажмите «Подключиться»."))
    }

    private fun startTunnel(expected: ByteArray?) {
        if (local.active || currentStatus() != "Stopped") return
        if (vpnChoice.selected || cm.activeVpn() != null) return vpnChanged()
        val prefs = getSharedPreferences("peer", MODE_PRIVATE)
        val device = setupDevice
        val saved = runCatching { VpnProfile.saved(prefs) }.getOrNull()
        if (device == null || saved == null || !saved.hasRemoteContacts(device) || !saved.matchesStart(expected)) {
            message(words("Check the saved profile and review the exit again.",
                "Проверьте сохранённый профиль и заново подтвердите выход."))
            return
        }
        if (!prefs.edit().putBoolean("resume", true).commit()) {
            prefs.edit().putBoolean("resume", false).commit()
            message(words("Could not save the connection. Check available storage.",
                "Не удалось сохранить подключение. Проверьте свободное место."))
            return
        }
        action.isEnabled = false
        showSettings(false)
        val started = runCatching {
            startForegroundService(Intent(this, KeystoneVpnService::class.java)
                .setAction(KeystoneVpnService.CONNECT).putExtra(KeystoneVpnService.START_DIGEST, expected))
        }.getOrNull()
        if (started == null) {
            prefs.edit().putBoolean("resume", false).commit()
            render()
            message(words("Android could not start the VPN. Check the VPN settings.",
                "Android не удалось запустить VPN. Проверьте настройки VPN."))
        }
    }
    override fun onActivityResult(requestCode: Int, resultCode: Int, data: Intent?) {
        super.onActivityResult(requestCode, resultCode, data)
        if (requestCode !in 31..35 || isFinishing || isDestroyed) return
        // Android can return a picker or permission result before a recreated
        // screen has read its key. Retain only the result needed by this task.
        requests.result = SystemResult(requestCode, resultCode, data?.data)
        deliverResult()
    }
    private fun deliverResult() {
        if (!foreground || !::action.isInitialized || isFinishing || isDestroyed) return
        val (requestCode, resultCode, resultUri) = requests.result ?: return
        requests.result = null
        if (requestCode == 35) {
            val expected = requests.choosingSetup
            requests.choosingSetup = false
            if (expected && resultCode == RESULT_OK) {
                val device = setupDevice ?: return
                readSetupFile(resultUri ?: return, device)
            }
            return
        }
        if (requestCode == 33) {
            val contents = requests.pendingExport
            requests.pendingExport = null
            if (resultCode == RESULT_OK && contents != null) {
                val uri = resultUri ?: return
                transferDocument(uri, "wt", { file ->
                    file.write(contents.toByteArray(Charsets.UTF_8))
                    true
                }) { saved ->
                    message(if (saved == true) words("Diagnostics saved", "Диагностика сохранена")
                        else words("Could not save diagnostics", "Ошибка сохранения диагностики"))
                }
            }
            return
        }
        if (requestCode == 31) {
            val expected = requests.vpn
            requests.vpn = null
            if (resultCode == RESULT_OK) startTunnel(expected)
            else message(words("VPN permission was declined. Tap Connect to request it again.",
                               "Разрешение VPN отклонено. Нажмите «Подключиться», чтобы запросить его снова."))
        }
        if (requestCode == 32 || requestCode == 34) {
            val pin = requests.importPin
            val target = requests.importTarget
            requests.importPin = ""
            requests.importTarget = ""
            if (resultCode != RESULT_OK || pin.isBlank()) return
            val uri = resultUri ?: return
            if (requestCode == 34 && target.isEmpty()) importContact(uri, null, pin)
            if (requestCode == 32 && target.isNotBlank()) importContact(uri, target, pin)
        }
    }
    // No draft, contact, export or pending permission is sent to the system
    // saved-state Bundle. A second rotation during key opening keeps the
    // original in-memory draft until the replacement screen consumes it.
    override fun onRetainNonConfigurationInstance(): Any {
        if (::action.isInitialized) {
            requests.screen = ScreenDraft(draftFields.map { it.text }, expanded, internetMode.isChecked,
                nearby.isChecked, resourceMode.selectedItemPosition)
        }
        return requests
    }
    private fun resumeScreen() {
        if (!::action.isInitialized) return
        updateNotificationButton()
        refresh.run()
        if (requests.interrupted) {
            requests.interrupted = false
            if (currentStatus() == "Stopped" && requests.result?.request != 31) {
                message(words("Only saved settings are available. Review them before connecting.",
                    "Доступны только сохранённые настройки. Проверьте их перед подключением."))
            }
        }
        deliverResult()
    }
    override fun onResume() {
        super.onResume()
        foreground = true
        resumeScreen()
    }
    override fun onPause() {
        foreground = false
        disconnectDialog?.dismiss()
        profileReview?.let { it.update(profileHeading(it.session.profile, null)) }
        handler.removeCallbacks(refresh)
        super.onPause()
    }
    override fun onDestroy() {
        waiting.removeAll { it.get() == null || it.get() === this }
        super.onDestroy()
    }
    override fun onStop() {
        profileReview?.dialog?.dismiss()
        profileReview = null
        documentRequest?.cancel()
        documentRequest = null
        if (::action.isInitialized) local.stop()
        super.onStop()
    }
}
