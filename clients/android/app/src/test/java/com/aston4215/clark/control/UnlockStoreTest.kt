package com.aston4215.clark.control

import java.io.File
import java.nio.file.Files
import javax.crypto.KeyGenerator
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class UnlockStoreTest {
    @Test
    fun storeRoundTripEncrypted() {
        val dir = Files.createTempDirectory("unlock").toFile()
        try {
            val key = KeyGenerator.getInstance("AES").apply { init(256) }.generateKey()
            val store = UnlockStore(dir) { key }
            assertEquals("none", store.state())
            assertNull(store.load())
            store.save(Secret.of("pin", "13572468")!!)
            val sealed = dir.listFiles()!!.single().readBytes()
            assertFalse("13572468" in String(sealed, Charsets.ISO_8859_1)) // never in the clear
            assertEquals("13572468", store.load()!!.digits)
            assertEquals("ready", store.state())
            // a store over the same folder (the service's, the activity's) reads it too
            assertEquals("pin", UnlockStore(dir) { key }.load()!!.kind)

            store.paused = true
            assertEquals("paused", store.state())
            store.paused = false
            assertEquals("ready", store.state())
            // the failed tries in a row, kept across restarts; saving the secret again clears them and the pause
            store.failures = 2
            store.paused = true
            assertEquals(2, UnlockStore(dir) { key }.failures)
            store.save(Secret.of("pin", "13572468")!!)
            assertEquals(0, store.failures)
            assertEquals("ready", store.state())

            // another key (a restore) or a damaged file: nothing stored, never an error
            assertNull(UnlockStore(dir) { KeyGenerator.getInstance("AES").apply { init(256) }.generateKey() }.load())
            File(dir, dir.listFiles()!!.single().name).writeBytes(byteArrayOf(1, 2, 3))
            assertNull(store.load())

            store.save(Secret.of("pattern", "1235")!!)
            store.paused = true
            store.remove()
            assertNull(store.load())
            assertFalse(store.paused)
            assertEquals("none", store.state())
            assertTrue(dir.listFiles()!!.isEmpty())
        } finally {
            dir.deleteRecursively()
        }
    }
}
