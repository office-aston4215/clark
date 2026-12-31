package com.aston4215.clark.link

import android.content.Context
import android.security.keystore.KeyGenParameterSpec
import android.security.keystore.KeyPermanentlyInvalidatedException
import android.security.keystore.KeyProperties
import android.util.Log
import com.aston4215.clark.Fcm
import com.aston4215.clark.notify.Notifications
import com.aston4215.clark.state.HomeFence
import com.aston4215.clark.wire
import com.google.firebase.messaging.FirebaseMessaging
import java.io.File
import java.io.FileOutputStream
import java.nio.file.Files
import java.nio.file.StandardCopyOption
import java.security.KeyStore
import java.security.UnrecoverableKeyException
import javax.crypto.AEADBadTagException
import javax.crypto.Cipher
import javax.crypto.IllegalBlockSizeException
import javax.crypto.KeyGenerator
import javax.crypto.SecretKey
import javax.crypto.spec.GCMParameterSpec
import kotlinx.serialization.Serializable

/** Signed in on this phone. A store error (I/O, Keystore busy) is not signed out: it may pass. */
fun Context.signedIn(): Boolean = runCatching {
    SessionStore(this).load()
}
    .fold(
        { it != null },
        {
            Log.w("clark.link", "the session could not be read: ${it::class.simpleName}")
            true
        },
    )

/**
 * How often a session was forgotten in this process. What was begun before a sign-out compares it: a new sign-in in
 * between is the same owner with another session. It counts before anything of the session is removed.
 */
@Volatile
internal var signOuts = 0
    private set

/**
 * The hosted session in noBackupFilesDir, encrypted with an AES-GCM key that never leaves the Android Keystore (D-AY).
 * Like the Windows app it keeps only what resumes the session: `expiresAt` 0 makes the link refresh first. [key] is the
 * Keystore's `clark.session` (null: none, and not to `create` one), a plain key in tests; [cleared] runs after the
 * stored session was forgotten.
 */
class SessionStore(dir: File, private val key: (create: Boolean) -> SecretKey?, private val cleared: () -> Unit) :
    Sessions {
    constructor(context: Context) : this(context.noBackupFilesDir, { keystoreKey(ALIAS, it) }, { forgotten(context) })

    private val file = File(dir, "session.bin")

    @Serializable private class Stored(val refreshToken: String, val userId: String)

    /**
     * Null when none is stored or it can never be read (a key lost with a restore, a damaged file; logged once per file
     * content). Any other failure (I/O, Keystore busy) is thrown: it may pass, and is not signed out.
     */
    override fun load(): Session? =
        synchronized(LOCK) {
            if (!file.exists()) return null
            val bytes = file.readBytes()
            return try {
                val key = key(false) ?: throw UnrecoverableKeyException("no key")
                val stored = wire.decodeFromString(Stored.serializer(), String(unseal(key, bytes)))
                Session("", stored.refreshToken, 0, stored.userId).takeIf { it.refreshToken != dead }
            } catch (e: Exception) {
                // A truncated file: IllegalArgumentException (shorter than the IV; SerializationException is one too)
                // or
                // IllegalBlockSizeException (shorter than the tag).
                if (
                    e !is AEADBadTagException &&
                        e !is UnrecoverableKeyException &&
                        e !is KeyPermanentlyInvalidatedException &&
                        e !is IllegalArgumentException &&
                        e !is IllegalBlockSizeException
                )
                    throw e
                if (bytes.contentHashCode() != logged) {
                    logged = bytes.contentHashCode()
                    Log.w("clark.session", "the stored session is unreadable: ${e::class.simpleName}")
                }
                null
            }
        }

    fun save(session: Session) =
        synchronized(LOCK) {
            writeSynced(
                file,
                seal(
                    key(true)!!,
                    wire
                        .encodeToString(
                            Stored.serializer(),
                            Stored(session.refreshToken, session.userId),
                        )
                        .toByteArray(),
                ),
            )
        }

    /**
     * A sign-in for the Main PC that [keep] writes down (told whether [moved], which gets the old session's user, says
     * it is another one). Then nothing of the old session is left when the new one appears: the link and a refresh
     * under way wait for [LOCK] or find the old token dead. Returns whether it moved.
     */
    fun signIn(session: Session, moved: (String?) -> Boolean, keep: (Boolean) -> Unit): Boolean {
        val other =
            synchronized(LOCK) {
                val old = load()
                val other = moved(old?.userId)
                if (other) {
                    old?.let { dead = it.refreshToken }
                    signOuts++
                    file.delete()
                }
                keep(other)
                save(session)
                other
            }
        if (other) cleared() // outside LOCK, as in clearIf
        return other
    }

    override fun saveIf(expected: String, session: Session): Boolean =
        synchronized(LOCK) {
            if (expected == dead)
                return false // signed out while the refresh was under way: its answer brings nothing back
            // A damaged or missing file is not a newer sign-in (load gives null): the refreshed session replaces it.
            // A passing read error is thrown: whether a newer sign-in exists is unknown.
            val stored = load()
            if (stored != null && stored.refreshToken != expected) return false
            save(session)
            true
        }

    override fun clearIf(refreshToken: String) {
        val forgot =
            synchronized(LOCK) {
                val stored = load()
                // before the delete: if it fails, this process still never sends the refused token again
                dead = refreshToken
                (stored?.refreshToken == refreshToken).also {
                    if (it) {
                        signOuts++
                        file.delete()
                    }
                }
            }
        // Outside LOCK: Notifications reads the session under its own lock. A newer sign-in keeps its drawing.
        if (forgot) cleared()
    }

    private companion object {
        @Volatile var logged: Int? = null // hash of the last unreadable file content logged
        @Volatile
        var dead: String? =
            null // a refresh token the hosted project refused, or the owner signed out of, for this process's life
        val LOCK = Any() // the activity and the service each hold a store over the same file
        const val ALIAS = "clark.session"

        fun forgotten(context: Context) {
            Notifications.forget(context)
            Outbox.open(context).dropHealth()
            runCatching { HomeFence.clear(context) }
                .onFailure { Log.w("clark.session", "the home geofence was not removed: ${it::class.simpleName}") }
            // The default token registration, as in ClarkMessagingService; the next push gets UNREGISTERED and the
            // server drops the token.
            @Suppress("DEPRECATION")
            runCatching {
                val messaging = FirebaseMessaging.getInstance()
                messaging.deleteToken().addOnCompleteListener {
                    // signed in to another Main PC: a new token for it, which the one before does not know
                    if (context.signedIn()) messaging.token.addOnSuccessListener { Outbox.open(context).send(Fcm(it)) }
                }
            }
                .onFailure { Log.w("clark.session", "the FCM token was not deleted: ${it::class.simpleName}") }
        }
    }
}

private const val KEYSTORE = "AndroidKeyStore"
private const val TRANSFORMATION = "AES/GCM/NoPadding"
private const val IV_BYTES = 12 // the Keystore's GCM nonce length

/**
 * The AES-GCM key `alias`, kept in the Android Keystore and never exportable; made when missing unless not `create`.
 */
fun keystoreKey(alias: String, create: Boolean = true): SecretKey? {
    val keyStore = KeyStore.getInstance(KEYSTORE).apply { load(null) }
    (keyStore.getKey(alias, null) as SecretKey?)?.let {
        return it
    }
    if (!create) return null
    return KeyGenerator.getInstance(KeyProperties.KEY_ALGORITHM_AES, KEYSTORE)
        .apply {
            init(
                KeyGenParameterSpec.Builder(alias, KeyProperties.PURPOSE_ENCRYPT or KeyProperties.PURPOSE_DECRYPT)
                    .setBlockModes(KeyProperties.BLOCK_MODE_GCM)
                    .setEncryptionPaddings(KeyProperties.ENCRYPTION_PADDING_NONE)
                    .setKeySize(256)
                    .build()
            )
        }
        .generateKey()
}

/** The IV, then the AES-GCM ciphertext of `plain`; the key's provider picks the IV. */
fun seal(key: SecretKey, plain: ByteArray): ByteArray {
    val cipher = Cipher.getInstance(TRANSFORMATION)
    cipher.init(Cipher.ENCRYPT_MODE, key)
    return cipher.iv + cipher.doFinal(plain)
}

/**
 * `seal`'s inverse: AEADBadTagException for another key or a changed file; IllegalArgumentException or
 * IllegalBlockSizeException for a truncated one.
 */
fun unseal(key: SecretKey, sealed: ByteArray): ByteArray {
    val cipher = Cipher.getInstance(TRANSFORMATION)
    cipher.init(Cipher.DECRYPT_MODE, key, GCMParameterSpec(128, sealed, 0, IV_BYTES))
    return cipher.doFinal(sealed, IV_BYTES, sealed.size - IV_BYTES)
}

/** `bytes` into `file`, on disk before the rename replaces the old one. */
fun writeSynced(file: File, bytes: ByteArray) {
    val temp = File(file.path + ".tmp")
    FileOutputStream(temp).use {
        it.write(bytes)
        it.fd.sync()
    }
    Files.move(temp.toPath(), file.toPath(), StandardCopyOption.REPLACE_EXISTING, StandardCopyOption.ATOMIC_MOVE)
}
