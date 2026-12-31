package com.aston4215.clark

import com.aston4215.clark.control.UnlockStore
import java.io.File
import java.nio.file.Files
import javax.crypto.KeyGenerator
import org.junit.Assert.assertEquals
import org.junit.Test

class UnlockTextTest {
    @Test
    fun theStatusIsWhatTheStoreHoldsNow() {
        val dir = Files.createTempDirectory("unlock").toFile()
        try {
            val key = KeyGenerator.getInstance("AES").apply { init(256) }.generateKey()
            val store = UnlockStore(dir) { key }
            assertEquals(R.string.unlock_none, unlockStatus(store))
            assertEquals(R.string.unlock_bad_pin, saveUnlock(store, "pin", "12"))
            assertEquals(R.string.unlock_none, unlockStatus(store)) // nothing was stored
            assertEquals(R.string.unlock_saved, saveUnlock(store, "pin", "135724"))
            assertEquals(R.string.unlock_ready_pin, unlockStatus(store))
            assertEquals(R.string.unlock_saved, saveUnlock(store, "pattern", "1235"))
            assertEquals(R.string.unlock_ready_pattern, unlockStatus(store))
            store.paused = true
            assertEquals(R.string.unlock_paused, unlockStatus(store))
            store.failures = 3
            assertEquals(R.string.unlock_failed, unlockStatus(store)) // the owner's own unlock no longer helps
            File(dir, "unlock.bin").writeBytes(byteArrayOf(1, 2, 3))
            assertEquals(R.string.unlock_unreadable, unlockStatus(store)) // not "none saved"
        } finally {
            dir.deleteRecursively()
        }
    }
}
