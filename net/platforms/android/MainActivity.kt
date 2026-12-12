package org.keystone.net

import android.app.Activity
import android.app.AlertDialog
import android.content.ClipData
import android.content.ClipboardManager
import android.content.Context
import android.content.Intent
import android.net.VpnService
import android.os.Build
import android.os.Bundle
import android.os.Handler
import android.os.Looper
import android.provider.Settings
import android.security.keystore.KeyGenParameterSpec
import android.security.keystore.KeyProperties
import android.util.AtomicFile
import android.view.View
import android.view.WindowInsets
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
import java.security.KeyStore
import java.security.SecureRandom
import javax.crypto.Cipher
import javax.crypto.KeyGenerator
import javax.crypto.SecretKey
import javax.crypto.spec.GCMParameterSpec

object DeviceKey {
    @Synchronized fun load(ctx: Context): ByteArray {
        val file = AtomicFile(ctx.noBackupFilesDir.resolve("identity.gcm"))
        val store = KeyStore.getInstance("AndroidKeyStore").apply { load(null) }
        var key = store.getKey("knp-identity", null) as SecretKey?
        val cipher = Cipher.getInstance("AES/GCM/NoPadding")
        val blob = try { file.readFully() } catch (_: java.io.FileNotFoundException) { null }
        if (blob != null) {
            require(key != null) { "Device key unavailable" }
            require(blob.size == 60)
            cipher.init(Cipher.DECRYPT_MODE, key, GCMParameterSpec(128, blob.copyOfRange(0, 12)))
            return cipher.doFinal(blob, 12, 48)
        }
        if (key == null) {
            val generator = KeyGenerator.getInstance(KeyProperties.KEY_ALGORITHM_AES, "AndroidKeyStore")
            generator.init(KeyGenParameterSpec.Builder("knp-identity",
                KeyProperties.PURPOSE_ENCRYPT or KeyProperties.PURPOSE_DECRYPT)
                .setBlockModes(KeyProperties.BLOCK_MODE_GCM)
                .setEncryptionPaddings(KeyProperties.ENCRYPTION_PADDING_NONE).build())
            key = generator.generateKey()
        }
        val seed = ByteArray(32).also { SecureRandom().nextBytes(it) }
        cipher.init(Cipher.ENCRYPT_MODE, key)
        val encrypted = cipher.doFinal(seed)
        val output = file.startWrite()
        try {
            output.write(cipher.iv)
            output.write(encrypted)
            file.finishWrite(output)
        } catch (e: Exception) {
            file.failWrite(output)
            seed.fill(0)
            throw e
        }
        return seed
    }
}

class MainActivity : Activity() {
    private lateinit var status: TextView
    private lateinit var details: TextView
    private lateinit var clockWarning: TextView
    private lateinit var export: Button
    private var pendingExport: String? = null
    private var diagnostics: JSONObject? = null
    private lateinit var connect: Button
    private lateinit var disconnect: Button
    private lateinit var systemPolicy: TextView
    private val editable = mutableListOf<View>()
    private var hasKey = false
    private val handler = Handler(Looper.getMainLooper())
    private val refresh = object : Runnable {
        override fun run() {
            val raw = KeystoneVpnService.serviceStatus ?: Bridge.status()
            val stopped = raw == "Stopped"
            val displayed = when (raw) {
                "Stopped" -> words("Stopped", "VPN остановлен")
                "Authenticated internet exit" -> words(raw, "Выбранный интернет-выход подтверждён")
                "Authenticated peer route" -> words(raw, "Защищённый путь к устройству подтверждён")
                "Recovering" -> words(raw, "Восстановление связи")
                "Recovering · internet traffic blocked" -> words(raw, "Восстановление связи · интернет-трафик остановлен")
                "Tunnel unavailable · internet traffic blocked" -> words(raw, "Туннель недоступен · интернет-трафик остановлен")
                else -> raw
            }
            if (status.text != displayed) status.text = displayed
            connect.isEnabled = hasKey && stopped
            disconnect.isEnabled = !stopped && !KeystoneVpnService.alwaysOn
            editable.forEach { it.isEnabled = stopped }
            systemPolicy.text = KeystoneVpnService.systemPolicy
            val result = Bridge.details().takeIf { it.isNotEmpty() }?.let { JSONObject(it) }
            val metrics = result?.getJSONObject("metrics")
            diagnostics = metrics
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
            details.text = if (metrics == null) "" else describe(result, metrics)
            handler.postDelayed(this, 1500)
        }
    }
    private lateinit var primaryEndpoint: EditText
    private lateinit var primaryRelay: EditText
    private lateinit var selectedTarget: EditText
    private lateinit var internetMode: CheckBox
    private var importTarget = ""
    private var importPin = ""
    private fun words(en: String, ru: String): String =
        if (resources.configuration.locales[0].language == "ru") ru else en

    private fun message(text: String) {
        AlertDialog.Builder(this).setMessage(text).setPositiveButton(android.R.string.ok, null).show()
    }

    private fun describe(snapshot: JSONObject, metrics: JSONObject): String {
        val profile = when (metrics.getString("profile")) {
            "Economy" -> words("Economy", "Экономный")
            "Normal" -> words("Normal", "Обычный")
            else -> metrics.getString("profile")
        }
        val network = when (metrics.getString("underlay")) {
            "Cellular" -> words("Cellular", "Мобильная сеть")
            "Wifi" -> words("Wifi", "Wi-Fi")
            "Unknown" -> words("Unknown", "Сеть неизвестна")
            else -> metrics.getString("underlay")
        }
        val cost = if (metrics.getBoolean("metered")) words("metered", "тарифицируемая")
                   else words("unmetered", "безлимитная")
        val rows = mutableListOf("$profile · $network · $cost")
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

    private fun saveDiagnostics(metrics: JSONObject) {
        val report = JSONObject(metrics.toString())
        report.put("client", packageManager.getPackageInfo(packageName, 0).versionName)
        val contents = report.toString(2)
        AlertDialog.Builder(this)
            .setTitle(words("Review diagnostics", "Проверка диагностики"))
            .setMessage(contents)
            .setNegativeButton(android.R.string.cancel, null)
            .setPositiveButton(words("Save", "Сохранить")) { _, _ ->
                pendingExport = contents
                startActivityForResult(Intent(Intent.ACTION_CREATE_DOCUMENT).apply {
                    addCategory(Intent.CATEGORY_OPENABLE)
                    type = "application/json"
                    putExtra(Intent.EXTRA_TITLE, "keystone-diagnostics.json")
                }, 33)
            }.show()
    }

    // A personal invitation supplies the first contact. Backup invitations
    // still require an independently selected destination.
    private fun chooseInvitation(target: String? = null) {
        val pin = EditText(this).apply {
            hint = words("Full NodeId from the operator", "Полный NodeId от владельца")
            setSingleLine()
        }
        val dialog = AlertDialog.Builder(this)
            .setTitle(words("Verify the contact identity", "Проверка идентификатора контакта"))
        if (target == null) {
            dialog.setMessage(words(
                "Ask the peer operator for their full NodeId separately from the signed file. Enter it here, then choose the file on this device.",
                "Получите у владельца узла полный NodeId отдельно от подписанного файла. Введите его здесь и выберите файл на устройстве."))
        }
        dialog.setView(pin).setPositiveButton(words("Choose file", "Выбрать файл")) { _, _ ->
            val expected = pin.text.toString().trim().lowercase(java.util.Locale.ROOT)
            if (!expected.matches(Regex("[0-9a-f]{64}"))) {
                message(words("A full 64-digit NodeId is required.", "Нужны все 64 цифры NodeId."))
            } else {
                importTarget = target.orEmpty()
                importPin = expected
                startActivityForResult(Intent(Intent.ACTION_OPEN_DOCUMENT).apply {
                    addCategory(Intent.CATEGORY_OPENABLE)
                    type = "*/*"
                    if (target == null) putExtra(Intent.EXTRA_LOCAL_ONLY, true)
                }, if (target == null) 34 else 32)
            }
        }.setNegativeButton(android.R.string.cancel, null).show()
    }

    private fun manageContacts(target: String) {
        val prefs = getSharedPreferences("peer", MODE_PRIVATE)
        val rows = runCatching { VpnProfile.contacts(prefs, target) }.getOrElse {
            message(words("Enter the full destination identity first.", "Сначала укажите полный идентификатор назначения."))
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
                            if (!VpnProfile.saveContacts(prefs, target, rows.filterIndexed { i, _ -> i != index }))
                                message(words("Could not save contacts", "Не удалось сохранить контакты"))
                        }.setNegativeButton(android.R.string.cancel, null).show()
                } else {
                    chooseInvitation(target)
                }
            }.setNegativeButton(android.R.string.cancel, null).show()
    }

    private fun importContact(uri: android.net.Uri, target: String?, pin: String) {
        Thread {
            val endpoint = runCatching {
                val bytes = ByteArray(32769)
                val count = contentResolver.openInputStream(uri)!!.use { stream ->
                    var n = 0
                    while (n < bytes.size) {
                        val read = stream.read(bytes, n, bytes.size - n)
                        if (read < 0) break
                        require(read > 0)
                        n += read
                    }
                    n
                }
                require(count in 1..32768)
                Bridge.invitation(bytes.copyOf(count), pin)
            }.getOrNull()
            runOnUiThread {
                if (isFinishing || isDestroyed) return@runOnUiThread
                if (endpoint == null) {
                    message(words("Check the invitation signature, expiry, NodeId and TLS address.",
                        "Проверьте подпись, срок действия, NodeId и TLS-адрес приглашения."))
                } else if (target == null) {
                    AlertDialog.Builder(this).setTitle(words("Use this personal peer?", "Выбрать этот личный узел?"))
                        .setMessage("$pin\n$endpoint\n\n" + words(
                            "This fills the peer and contact fields. Tap Connect to request the personal route. Internet and DNS keep using Android's routes.",
                            "Будут заполнены поля узла и адреса. Для связи с узлом нажмите «Подключиться». Интернет и DNS сохранят маршруты Android."))
                        .setPositiveButton(words("Use peer", "Выбрать узел")) { _, _ ->
                            if (connect.isEnabled && !internetMode.isChecked) {
                                selectedTarget.setText(pin)
                                primaryEndpoint.setText(endpoint)
                            } else {
                                message(words("Disconnect and select personal peer mode first.",
                                    "Сначала отключитесь и выберите режим личного узла."))
                            }
                        }.setNegativeButton(android.R.string.cancel, null).show()
                } else {
                    AlertDialog.Builder(this).setTitle(words("Allow this neighbor?", "Разрешить этого соседа?"))
                        .setMessage("$pin\n$endpoint\n\n" + words("Destination", "Назначение") + "\n$target")
                        .setNeutralButton(words("Use as primary", "Сделать основным")) { _, _ ->
                            if (selectedTarget.text.toString().trim() == target && (pin == target.lowercase() || internetMode.isChecked)) {
                                primaryEndpoint.setText(endpoint)
                                primaryRelay.setText(if (pin == target.lowercase()) "" else pin)
                            } else message(words("Check the selected destination and exit mode.", "Проверьте выбранное назначение и режим выхода."))
                        }
                        .setPositiveButton(words("Allow contact", "Разрешить")) { _, _ ->
                            val prefs = getSharedPreferences("peer", MODE_PRIVATE)
                            val rows = VpnProfile.contacts(prefs, target)
                            if (rows.size >= 3 || !VpnProfile.saveContacts(prefs, target, (rows + (pin to endpoint)).distinct()))
                                message(words("Could not add this contact.", "Не удалось добавить контакт."))
                        }.setNegativeButton(android.R.string.cancel, null).show()
                }
            }
        }.start()
    }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        requestWindowFeature(android.view.Window.FEATURE_NO_TITLE)
        importTarget = savedInstanceState?.getString("import_target").orEmpty()
        importPin = savedInstanceState?.getString("import_pin").orEmpty()
        val prefs = getSharedPreferences("peer", MODE_PRIVATE)
        val page = LinearLayout(this).apply { orientation = LinearLayout.VERTICAL }
        val scroll = ScrollView(this).apply { isFillViewport = true }
        page.addView(scroll, LinearLayout.LayoutParams(LinearLayout.LayoutParams.MATCH_PARENT, 0, 1f))
        val pad = (16 * resources.displayMetrics.density + 0.5f).toInt()
        val column = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setPadding(pad, pad, pad, pad)
            isFocusableInTouchMode = true
        }
        scroll.addView(column)
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.R) {
            window.setDecorFitsSystemWindows(false)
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
            return EditText(this).also {
                it.id = View.generateViewId()
                name.labelFor = it.id
                it.hint = hint
                it.setSingleLine()
                it.setText(prefs.getString(key, ""))
                container.addView(it)
                editable.add(it)
            }
        }
        label("Keystone").textSize = 24f
        status = label(words("Reading VPN status…", "Определение состояния VPN…")).apply {
            textSize = 19f
            accessibilityLiveRegion = View.ACCESSIBILITY_LIVE_REGION_POLITE
        }
        clockWarning = label("").apply {
            visibility = View.GONE
            accessibilityLiveRegion = View.ACCESSIBILITY_LIVE_REGION_POLITE
        }
        val scope = label("")
        label(words("This device's NodeId", "NodeId этого устройства"))
        val own = runCatching { val seed = DeviceKey.load(this); try { Bridge.identity(seed) } finally { seed.fill(0) } }.getOrNull()
        hasKey = own != null
        label(own ?: words("Device key unavailable", "Ключ устройства недоступен")).setTextIsSelectable(true)
        if (own != null) {
            column.addView(Button(this).apply {
                text = words("Copy public NodeId", "Скопировать публичный NodeId")
                setOnClickListener {
                    getSystemService(ClipboardManager::class.java)
                        .setPrimaryClip(ClipData.newPlainText("Keystone NodeId", own))
                    if (Build.VERSION.SDK_INT < 33) {
                        Toast.makeText(this@MainActivity, words("Public NodeId copied", "Публичный NodeId скопирован"),
                            Toast.LENGTH_SHORT).show()
                    }
                }
            })
        }
        val mode = CheckBox(this).apply {
            text = words("Internet through a chosen exit", "Интернет через выбранный выход")
            isChecked = prefs.getBoolean("internet", false)
        }
        column.addView(mode)
        editable.add(mode)
        val pairing = LinearLayout(this).apply { orientation = LinearLayout.VERTICAL }
        column.addView(pairing)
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
        val peer = input(words("Peer or exit NodeId", "NodeId участника или выхода"), "64 hexadecimal digits", "id")
        val endpoint = input(words("Contact TLS endpoint", "TLS-адрес контакта"), "Numeric IP and port", "endpoint")
        val settings = LinearLayout(this).apply { orientation = LinearLayout.VERTICAL }
        column.addView(settings)
        val firstHop = input(words("Relay NodeId (optional)", "NodeId ретранслятора (необязательно)"), "Leave empty for direct exit", "first_hop", settings)
        selectedTarget = peer
        primaryEndpoint = endpoint
        primaryRelay = firstHop
        internetMode = mode
        val local4 = input(words("Assigned tunnel IPv4", "Назначенный IPv4"), "IPv4 from exit operator", "local4", settings)
        val local6 = input(words("Assigned tunnel IPv6", "Назначенный IPv6"), "IPv6 from exit operator", "local6", settings)
        val dns = input(words("Tunnel DNS addresses", "DNS-адреса туннеля"), "One or two numeric IPs, comma-separated", "dns", settings)
        val modes = listOf("Normal", "Economy", "Low Latency")
        val modeLabel = label(words("Resource mode", "Режим расхода ресурсов"))
        val resourceMode = Spinner(this).apply {
            id = View.generateViewId()
            modeLabel.labelFor = id
            adapter = ArrayAdapter(this@MainActivity, android.R.layout.simple_spinner_dropdown_item, modes)
            setSelection(modes.indexOf(prefs.getString("resource_mode", "Normal")).coerceAtLeast(0))
        }
        column.addView(resourceMode)
        editable.add(resourceMode)
        val manage = Button(this).apply {
            text = words("Manage backup contacts", "Резервные контакты")
            setOnClickListener { manageContacts(peer.text.toString().trim()) }
        }
        column.addView(manage)
        editable.add(manage)
        val named = getSharedPreferences("named-profiles", MODE_PRIVATE)
        val fields = listOf(peer, endpoint, firstHop, local4, local6, dns)
        val profiles = Button(this).apply {
            text = words("Saved profiles", "Сохранённые профили")
            setOnClickListener {
                val names = named.all.keys.sorted()
                val actions = names + if (names.size < 8) listOf(words("Save current settings…", "Сохранить текущие настройки…")) else emptyList()
                AlertDialog.Builder(this@MainActivity).setTitle(text)
                    .setItems(actions.toTypedArray()) { _, index ->
                        if (index == names.size) {
                            val values = fields.map { it.text.toString().trim() }
                            if (runCatching { VpnProfile.parse(mode.isChecked, values[0], values[2], values[1], values[3], values[4], values[5]) }.isFailure) {
                                message(words("Complete the connection fields first.", "Заполните данные подключения."))
                            } else {
                                val name = EditText(this@MainActivity).apply { setSingleLine(); hint = words("Profile name", "Имя профиля") }
                                AlertDialog.Builder(this@MainActivity).setView(name).setPositiveButton(words("Save", "Сохранить")) { _, _ ->
                                    val key = name.text.toString().trim()
                                    val record = org.json.JSONObject().put("fields", org.json.JSONArray(values))
                                        .put("internet", mode.isChecked).put("mode", modes[resourceMode.selectedItemPosition])
                                    if (key.isEmpty() || key.length > 40 || named.contains(key) ||
                                        !named.edit().putString(key, record.toString()).commit())
                                        message(words("Choose a new name (1–40 characters).", "Выберите новое имя (1–40 символов)."))
                                }.setNegativeButton(android.R.string.cancel, null).show()
                            }
                        } else {
                            val key = names[index]
                            AlertDialog.Builder(this@MainActivity).setTitle(key)
                                .setPositiveButton(words("Load profile", "Выбрать профиль")) { _, _ ->
                                    val result = runCatching {
                                        val r = org.json.JSONObject(named.getString(key, "")!!)
                                        val values = r.getJSONArray("fields")
                                        require(values.length() == fields.size)
                                        val strings = List(fields.size) { values.getString(it) }
                                        VpnProfile.parse(r.getBoolean("internet"), strings[0], strings[2], strings[1], strings[3], strings[4], strings[5])
                                        fields.zip(strings).forEach { (field, value) -> field.setText(value) }
                                        mode.isChecked = r.getBoolean("internet")
                                        resourceMode.setSelection(modes.indexOf(r.getString("mode")).coerceAtLeast(0))
                                    }
                                    if (result.isFailure) message(words("Profile unavailable.", "Профиль недоступен."))
                                }.setNeutralButton(words("Remove", "Удалить")) { _, _ -> named.edit().remove(key).commit() }
                                .setNegativeButton(android.R.string.cancel, null).show()
                        }
                    }.setNegativeButton(android.R.string.cancel, null).show()
            }
        }
        column.addView(profiles)
        editable.add(profiles)
        fun updateMode() {
            settings.visibility = if (mode.isChecked) View.VISIBLE else View.GONE
            pairing.visibility = if (mode.isChecked) View.GONE else View.VISIBLE
            scope.text = if (mode.isChecked) {
                words("Profile scope when connected: IPv4, IPv6 and system DNS through the selected exit.", "Область профиля при подключении: IPv4, IPv6 и системный DNS через выбранный выход.")
            } else {
                words("Profile scope when connected: TCP and UDP to the paired device at 192.0.2.2 and 2001:db8:1::2. DNS uses system routes.", "Область профиля при подключении: TCP и UDP к связанному устройству по адресам 192.0.2.2 и 2001:db8:1::2. DNS использует системные маршруты.")
            }
        }
        mode.setOnCheckedChangeListener { _, _ -> updateMode() }
        updateMode()
        fun consent() {
            val intent = VpnService.prepare(this)
            if (intent != null) startActivityForResult(intent, 31) else startTunnel()
        }
        connect = Button(this).apply {
            text = words("Connect", "Подключиться")
            isEnabled = own != null
            setOnClickListener {
                val pin = peer.text.toString().trim()
                val contact = endpoint.text.toString().trim()
                val relay = firstHop.text.toString().trim()
                val ipv4 = local4.text.toString().trim()
                val ipv6 = local6.text.toString().trim()
                val resolvers = dns.text.toString().trim()
                val selected = runCatching {
                    VpnProfile.parse(mode.isChecked, pin, relay, contact, ipv4, ipv6, resolvers)
                }.getOrElse {
                    status.text = it.message ?: "Check the tunnel profile"
                    AlertDialog.Builder(this@MainActivity).setMessage(status.text)
                        .setPositiveButton("OK", null).show()
                    return@setOnClickListener
                }
                val approval = selected.wire() + org.json.JSONArray(selected.resolvers.map { it.hostAddress }).toString()
                fun save() {
                    if (prefs.edit().putString("id", pin).putString("endpoint", contact)
                            .putString("first_hop", relay).putString("local4", ipv4).putString("local6", ipv6)
                            .putString("dns", resolvers).putBoolean("internet", selected.internet)
                            .putString("resource_mode", modes[resourceMode.selectedItemPosition])
                            .putString("approved_profile", approval).putBoolean("resume", false).commit()) consent()
                    else message(words("Could not save this profile", "Не удалось сохранить профиль"))
                }
                if (selected.internet && prefs.getString("approved_profile", "") != approval) {
                    AlertDialog.Builder(this@MainActivity).setTitle(words("Use the selected exit?", "Использовать выбранный выход?"))
                        .setMessage("$pin\n\n" + words("The exit handles your device's internet traffic and DNS. It can read traffic that apps leave unencrypted. App TLS certificate verification still applies.", "Выход обрабатывает интернет-трафик и DNS устройства. Открытый трафик виден оператору выхода. Приложения по-прежнему проверяют сертификаты TLS."))
                        .setPositiveButton(words("Use internet exit", "Разрешить интернет-выход")) { _, _ -> save() }.setNegativeButton("Cancel", null).show()
                } else save()
            }
        }
        disconnect = Button(this).apply { text = words("Disconnect", "Отключиться"); setOnClickListener {
            startService(Intent(this@MainActivity, KeystoneVpnService::class.java).setAction(KeystoneVpnService.DISCONNECT))
        } }
        systemPolicy = label("")
        column.addView(Button(this).apply { text = words("Android VPN settings", "Настройки VPN Android"); setOnClickListener {
            startActivity(Intent(Settings.ACTION_VPN_SETTINGS))
        } })
        details = label("")
        export = Button(this).apply {
            text = words("Export diagnostics", "Экспорт диагностики")
            isEnabled = false
            setOnClickListener { diagnostics?.let(::saveDiagnostics) }
        }
        pendingExport = savedInstanceState?.getString("pending_export")
        column.addView(export)
        val actions = LinearLayout(this).apply {
            orientation = LinearLayout.HORIZONTAL
            setPadding(pad, pad / 4, pad, pad / 4)
        }
        for (button in listOf(connect, disconnect)) {
            button.isAllCaps = false
            button.minimumHeight = (48 * resources.displayMetrics.density + 0.5f).toInt()
            actions.addView(button, LinearLayout.LayoutParams(0, LinearLayout.LayoutParams.WRAP_CONTENT, 1f))
        }
        page.addView(actions)
        setContentView(page)
        page.requestApplyInsets()
    }
    private fun startTunnel() {
        getSharedPreferences("peer", MODE_PRIVATE).edit().putBoolean("resume", true).commit()
        startForegroundService(Intent(this, KeystoneVpnService::class.java).setAction(KeystoneVpnService.CONNECT))
    }
    override fun onActivityResult(requestCode: Int, resultCode: Int, data: Intent?) {
        super.onActivityResult(requestCode, resultCode, data)
        if (requestCode == 33) {
            val contents = pendingExport
            pendingExport = null
            if (resultCode == RESULT_OK && contents != null) {
                val uri = data?.data ?: return
                Thread {
                    val saved = runCatching {
                        requireNotNull(contentResolver.openOutputStream(uri, "wt")).use {
                            it.write(contents.toByteArray(Charsets.UTF_8))
                        }
                    }.isSuccess
                    runOnUiThread {
                        if (!isDestroyed) message(if (saved) words("Diagnostics saved", "Диагностика сохранена")
                                                   else words("Could not save diagnostics", "Ошибка сохранения диагностики"))
                    }
                }.start()
            }
            return
        }
        if (requestCode == 31) {
            if (resultCode == RESULT_OK) startTunnel()
            else message(words("VPN permission was declined. Tap Connect to request it again.",
                               "Разрешение VPN отклонено. Нажмите «Подключиться», чтобы запросить его снова."))
        }
        if (requestCode == 32 || requestCode == 34) {
            val pin = importPin
            val target = importTarget
            importPin = ""
            importTarget = ""
            if (resultCode != RESULT_OK || pin.isBlank()) return
            val uri = data?.data ?: return
            if (requestCode == 34 && target.isEmpty()) importContact(uri, null, pin)
            if (requestCode == 32 && target.isNotBlank()) importContact(uri, target, pin)
        }
    }
    override fun onSaveInstanceState(out: Bundle) {
        out.putString("pending_export", pendingExport)
        out.putString("import_target", importTarget)
        out.putString("import_pin", importPin)
        super.onSaveInstanceState(out)
    }
    override fun onResume() { super.onResume(); refresh.run() }
    override fun onPause() { handler.removeCallbacks(refresh); super.onPause() }
}
