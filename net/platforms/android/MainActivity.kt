package org.keystone.net

import android.app.Activity
import android.app.AlertDialog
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
import android.widget.Button
import android.widget.CheckBox
import android.widget.EditText
import android.widget.LinearLayout
import android.widget.TextView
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
    private lateinit var connect: Button
    private lateinit var disconnect: Button
    private lateinit var systemPolicy: TextView
    private val editable = mutableListOf<View>()
    private var hasKey = false
    private val handler = Handler(Looper.getMainLooper())
    private val refresh = object : Runnable {
        override fun run() {
            status.text = KeystoneVpnService.serviceStatus ?: Bridge.status()
            val stopped = status.text == "Stopped"
            connect.isEnabled = hasKey && stopped
            disconnect.isEnabled = !stopped && !KeystoneVpnService.alwaysOn
            editable.forEach { it.isEnabled = stopped }
            systemPolicy.text = KeystoneVpnService.systemPolicy
            details.text = Bridge.details()
            handler.postDelayed(this, 1500)
        }
    }
    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        val prefs = getSharedPreferences("peer", MODE_PRIVATE)
        val scroll = ScrollView(this).apply { isFillViewport = true }
        val pad = (16 * resources.displayMetrics.density + 0.5f).toInt()
        val column = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setPadding(pad, pad, pad, pad)
            isFocusableInTouchMode = true
        }
        scroll.addView(column)
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.R) {
            window.setDecorFitsSystemWindows(false)
            scroll.setOnApplyWindowInsetsListener { view, insets ->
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
        val scope = label("")
        label("This device's NodeId")
        val own = runCatching { val seed = DeviceKey.load(this); try { Bridge.identity(seed) } finally { seed.fill(0) } }.getOrNull()
        hasKey = own != null
        label(own ?: "Device key unavailable").setTextIsSelectable(true)
        val mode = CheckBox(this).apply {
            text = "Internet through a chosen exit"
            isChecked = prefs.getBoolean("internet", false)
        }
        column.addView(mode)
        editable.add(mode)
        val peer = input("Peer or exit NodeId", "64 hexadecimal digits", "id")
        val endpoint = input("Contact TLS endpoint", "Numeric IP and port", "endpoint")
        val settings = LinearLayout(this).apply { orientation = LinearLayout.VERTICAL }
        column.addView(settings)
        val firstHop = input("Relay NodeId (optional)", "Leave empty for direct exit", "first_hop", settings)
        val local4 = input("Assigned tunnel IPv4", "IPv4 from exit operator", "local4", settings)
        val local6 = input("Assigned tunnel IPv6", "IPv6 from exit operator", "local6", settings)
        val dns = input("Tunnel DNS addresses", "One or two numeric IPs, comma-separated", "dns", settings)
        fun updateMode() {
            settings.visibility = if (mode.isChecked) View.VISIBLE else View.GONE
            scope.text = if (mode.isChecked) {
                "IPv4, IPv6 and system DNS use the pinned exit. Enable Android VPN blocking to protect traffic after process loss."
            } else {
                "Keystone carries TCP and UDP to 192.0.2.2 and 2001:db8:1::2. Other addresses and DNS use system routes."
            }
        }
        mode.setOnCheckedChangeListener { _, _ -> updateMode() }
        updateMode()
        status = label("Stopped")
        fun consent() {
            val intent = VpnService.prepare(this)
            if (intent != null) startActivityForResult(intent, 31) else startTunnel()
        }
        connect = Button(this).apply {
            text = "Connect"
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
                fun save() {
                    if (prefs.edit().putString("id", pin).putString("endpoint", contact)
                            .putString("first_hop", relay).putString("local4", ipv4).putString("local6", ipv6)
                            .putString("dns", resolvers).putBoolean("internet", selected.internet)
                            .putBoolean("resume", false).commit()) consent()
                }
                if (selected.internet) {
                    AlertDialog.Builder(this@MainActivity).setTitle("Use the selected exit?")
                        .setMessage("The exit handles your device's internet traffic and DNS. It can read traffic that apps leave unencrypted. App TLS certificate verification still applies.")
                        .setPositiveButton("Use internet exit") { _, _ -> save() }.setNegativeButton("Cancel", null).show()
                } else save()
            }
        }
        column.addView(connect)
        disconnect = Button(this).apply { text = "Disconnect"; setOnClickListener {
            startService(Intent(this@MainActivity, KeystoneVpnService::class.java).setAction(KeystoneVpnService.DISCONNECT))
        } }
        column.addView(disconnect)
        systemPolicy = label("")
        column.addView(Button(this).apply { text = "Android VPN settings"; setOnClickListener {
            startActivity(Intent(Settings.ACTION_VPN_SETTINGS))
        } })
        details = label("")
        setContentView(scroll)
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.R) {
            window.insetsController?.setSystemBarsAppearance(
                android.view.WindowInsetsController.APPEARANCE_LIGHT_STATUS_BARS,
                android.view.WindowInsetsController.APPEARANCE_LIGHT_STATUS_BARS)
        }
        scroll.requestApplyInsets()
    }
    private fun startTunnel() {
        getSharedPreferences("peer", MODE_PRIVATE).edit().putBoolean("resume", true).commit()
        startForegroundService(Intent(this, KeystoneVpnService::class.java).setAction(KeystoneVpnService.CONNECT))
    }
    override fun onActivityResult(requestCode: Int, resultCode: Int, data: Intent?) {
        super.onActivityResult(requestCode, resultCode, data)
        if (requestCode == 31 && resultCode == RESULT_OK) startTunnel()
    }
    override fun onResume() { super.onResume(); refresh.run() }
    override fun onPause() { handler.removeCallbacks(refresh); super.onPause() }
}
