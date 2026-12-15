// SPDX-License-Identifier: Apache-2.0 OR MIT
package org.keystone.identitytest

import android.app.Activity
import android.app.Instrumentation
import android.content.Context
import android.os.Bundle
import org.keystone.net.DeviceKey
import java.io.EOFException
import java.security.KeyStore
import java.security.MessageDigest
import javax.crypto.AEADBadTagException

class IdentityCheck : Instrumentation() {
    private var stage = "sandbox"

    override fun onCreate(arguments: Bundle?) {
        super.onCreate(arguments)
        start()
    }

    override fun onStart() {
        try {
            runChecks(targetContext)
            finish(Activity.RESULT_OK, Bundle().apply { putString("identity", "passed") })
        } catch (_: Exception) {
            // Return a fixed stage name only. Never include a key, ID, blob or exception text.
            finish(Activity.RESULT_CANCELED, Bundle().apply { putString("failed", stage) })
        }
    }

    private inline fun <reified E : Exception> refused(open: () -> ByteArray) {
        val unexpected = try {
            open()
        } catch (failure: Exception) {
            check(failure is E)
            return
        }
        unexpected.fill(0)
        error("Unexpected success")
    }

    private fun runChecks(ctx: Context) {
        check(ctx.packageName == "org.keystone.identitytest")
        val dir = ctx.noBackupFilesDir
        val file = dir.resolve("identity.gcm")
        val held = dir.resolve("held-test-copy")
        val store = KeyStore.getInstance("AndroidKeyStore").apply { load(null) }
        fun fresh() {
            check(!store.aliases().hasMoreElements() && checkNotNull(dir.list()).isEmpty())
        }

        stage = "read-before-enrollment"
        fresh()
        refused<IllegalStateException> { DeviceKey.load(ctx) }
        fresh()
        for (name in listOf("identity.gcm.new", "bytes.json")) {
            stage = name
            val marker = dir.resolve(name)
            check(marker.createNewFile())
            refused<IllegalStateException> { DeviceKey.loadOrCreate(ctx) }
            check(marker.length() == 0L && marker.delete())
            fresh()
        }
        for (name in listOf("peer", "named-profiles", "vpn-peer")) {
            stage = name
            val prefs = ctx.getSharedPreferences(name, Context.MODE_PRIVATE)
            check(prefs.all.isEmpty() && prefs.edit().putBoolean("test-entry", true).commit())
            refused<IllegalStateException> { DeviceKey.loadOrCreate(ctx) }
            check(prefs.getBoolean("test-entry", false) && prefs.edit().remove("test-entry").commit())
            fresh()
        }

        stage = "enroll"
        val original = DeviceKey.loadOrCreate(ctx)
        try {
            check(original.size == 32 && store.containsAlias("knp-identity"))
            val sealed = file.readBytes()
            check(sealed.size == 60)
            fun same(actual: ByteArray) {
                try {
                    check(MessageDigest.isEqual(original, actual))
                } finally {
                    actual.fill(0)
                }
            }
            fun reopen() {
                same(DeviceKey.load(ctx))
                same(DeviceKey.loadOrCreate(ctx))
                check(file.readBytes().contentEquals(sealed))
            }
            stage = "reopen"
            reopen()
            for (fault in listOf("missing", "truncated", "damaged")) {
                stage = fault
                check(!held.exists() && file.renameTo(held))
                val fixture = when (fault) {
                    "missing" -> null
                    "truncated" -> sealed.copyOf(20)
                    else -> sealed.copyOf().apply { this[59] = (this[59].toInt() xor 1).toByte() }
                }
                if (fixture != null) file.writeBytes(fixture)
                for (open in listOf(DeviceKey::load, DeviceKey::loadOrCreate)) {
                    when (fault) {
                        "missing" -> refused<IllegalStateException> { open(ctx) }
                        "truncated" -> refused<EOFException> { open(ctx) }
                        else -> refused<AEADBadTagException> { open(ctx) }
                    }
                    check(if (fixture == null) !file.exists() else file.readBytes().contentEquals(fixture))
                    check(held.readBytes().contentEquals(sealed) && store.containsAlias("knp-identity"))
                    check(checkNotNull(dir.list()).all { it == file.name || it == held.name })
                }
                stage = "restore-$fault"
                if (fixture != null) check(file.delete())
                check(held.renameTo(file))
                reopen()
            }
        } finally {
            original.fill(0)
        }
    }
}
