package com.aston4215.clark.control

import android.content.Context
import com.aston4215.clark.link.keystoreKey
import com.aston4215.clark.link.seal
import com.aston4215.clark.link.unseal
import com.aston4215.clark.link.writeSynced
import java.io.File
import javax.crypto.SecretKey

/**
 * The phone unlock's secret (D-CP), only here: `unlock.bin` in `dir`, AES-GCM sealed with `key` (the Keystore's
 * non-exportable `clark.unlock` on the phone, a plain key in tests). The pause (`unlock.paused`) is a file of its own,
 * kept across restarts. `changed` hears every change of `state` (the `unlock` state field).
 */
class UnlockStore(private val dir: File, private val key: () -> SecretKey) {
    private val file = File(dir, "unlock.bin")
    private val pause = File(dir, "unlock.paused")
    private val failed = File(dir, "unlock.failures")

    /**
     * The secret; null when none is stored or it cannot be read (a key lost with a restore, a damaged file, the
     * Keystore failing): the phone is then not unlocked, nothing worse.
     */
    fun load(): Secret? =
        synchronized(LOCK) {
            if (!file.exists()) return null
            runCatching {
                val (kind, digits) = String(unseal(key(), file.readBytes())).split(':', limit = 2)
                Secret.of(kind, digits)
            }
                .getOrNull()
        }

    /** Something is stored, readable or not ([load] is null for both none and unreadable). */
    fun stored(): Boolean = file.exists()

    /** The owner saves the secret: a new start, unpaused, no failed tries. */
    fun save(secret: Secret) {
        synchronized(LOCK) {
            writeSynced(file, seal(key(), "${secret.kind}:${secret.digits}".toByteArray()))
            pause.delete()
            failed.delete()
        }
        changed()
    }

    fun remove() {
        synchronized(LOCK) {
            file.delete()
            pause.delete()
            failed.delete()
        }
        changed()
    }

    /**
     * Clark's failed tries in a row (`unlock.failures`); an unreadable count throws, and the unlock touches nothing.
     */
    var failures: Int
        get() = synchronized(LOCK) { if (failed.exists()) failed.readText().trim().toInt() else 0 }
        set(n) =
            synchronized(LOCK) {
                if (n == 0) {
                    if (failed.exists() && !failed.delete()) error("not cleared")
                } else writeSynced(failed, "$n".toByteArray())
            }

    /**
     * Set before each try touches the bouncer; cleared by that try's success or the owner's own unlock
     * (`Unlock.userPresent`).
     */
    var paused: Boolean
        get() = pause.exists()
        set(on) {
            if (on == pause.exists()) return
            synchronized(LOCK) {
                if (on) pause.createNewFile() else pause.delete()
                if (pause.exists() != on) error("the pause was not written")
            }
            changed()
        }

    /** none, ready or paused (the `unlock` state field). */
    fun state() =
        when {
            load() == null -> "none"
            paused -> "paused"
            else -> "ready"
        }

    companion object {
        private val LOCK = Any() // the activity and the service each hold a store over the same files
        /** The link's state report; set while it runs. */
        @Volatile var changed: () -> Unit = {}

        fun of(context: Context) = UnlockStore(context.noBackupFilesDir) { keystoreKey("clark.unlock")!! }
    }
}
