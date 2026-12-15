// SPDX-License-Identifier: Apache-2.0 OR MIT
package org.keystone.net

import android.content.Context
import android.security.keystore.KeyGenParameterSpec
import android.security.keystore.KeyProperties
import android.util.AtomicFile
import java.io.DataInputStream
import java.io.FileNotFoundException
import java.security.KeyStore
import java.security.SecureRandom
import javax.crypto.Cipher
import javax.crypto.KeyGenerator
import javax.crypto.SecretKey
import javax.crypto.spec.GCMParameterSpec

object DeviceKey {
    private const val ALIAS = "knp-identity"
    private const val FILE = "identity.gcm"

    // A background VPN start must never enroll a device.
    @Synchronized fun load(ctx: Context): ByteArray = open(ctx, false)

    @Synchronized fun loadOrCreate(ctx: Context): ByteArray = open(ctx, true)

    private fun open(ctx: Context, enroll: Boolean): ByteArray {
        val dir = ctx.noBackupFilesDir
        val file = AtomicFile(dir.resolve(FILE))
        val store = KeyStore.getInstance("AndroidKeyStore").apply { load(null) }
        val key = store.getKey(ALIAS, null) as SecretKey?
        val input = try { file.openRead() } catch (_: FileNotFoundException) { null }
        if (input != null) {
            val blob = ByteArray(60)
            DataInputStream(input).use {
                it.readFully(blob)
                check(it.read() == -1)
            }
            checkNotNull(key)
            val cipher = Cipher.getInstance("AES/GCM/NoPadding")
            cipher.init(Cipher.DECRYPT_MODE, key, GCMParameterSpec(128, blob.copyOfRange(0, 12)))
            return cipher.doFinal(blob, 12, 48)
        }

        // A missing file by itself is not evidence of a fresh installation.
        // Leave interrupted writes, previous enrollment and profiles intact.
        check(enroll && key == null && !store.containsAlias(ALIAS))
        check(checkNotNull(dir.list()).none { it.startsWith(FILE) || it.startsWith("bytes.json") })
        for (name in listOf("peer", "named-profiles", "vpn-peer")) {
            check(ctx.getSharedPreferences(name, Context.MODE_PRIVATE).all.isEmpty())
        }
        val generator = KeyGenerator.getInstance(KeyProperties.KEY_ALGORITHM_AES, "AndroidKeyStore")
        generator.init(KeyGenParameterSpec.Builder(ALIAS,
            KeyProperties.PURPOSE_ENCRYPT or KeyProperties.PURPOSE_DECRYPT)
            .setBlockModes(KeyProperties.BLOCK_MODE_GCM)
            .setEncryptionPaddings(KeyProperties.ENCRYPTION_PADDING_NONE).build())
        val wrappingKey = generator.generateKey()
        val cipher = Cipher.getInstance("AES/GCM/NoPadding")
        cipher.init(Cipher.ENCRYPT_MODE, wrappingKey)
        val seed = ByteArray(32).also { SecureRandom().nextBytes(it) }
        try {
            val encrypted = cipher.doFinal(seed)
            val output = file.startWrite()
            try {
                output.write(cipher.iv)
                output.write(encrypted)
                file.finishWrite(output)
            } catch (e: Exception) {
                file.failWrite(output)
                throw e
            }
        } finally {
            seed.fill(0)
        }
        // Expose an ID only after reading back the committed identity.
        return open(ctx, false)
    }
}
