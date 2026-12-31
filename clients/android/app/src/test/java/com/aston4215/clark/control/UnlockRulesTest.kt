package com.aston4215.clark.control

import com.aston4215.clark.ControlEnd
import com.aston4215.clark.ControlEnded
import com.aston4215.clark.ControlReady
import com.aston4215.clark.ControlStart
import java.io.File
import java.nio.file.Files
import java.util.Collections
import java.util.concurrent.LinkedBlockingQueue
import java.util.concurrent.TimeUnit
import javax.crypto.KeyGenerator
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

private fun key(name: String, h: String) =
    Raw("button", name, null, false, listOf(), listOf(0, 0, 10, 10), null, listOf("click"), handle = h)

/** A PIN pad as the keyguard shows it: the ten keys and OK, the handles named after them. */
internal fun pinPad(ok: Boolean = true) =
    listOf(
        Raw(
            "group",
            "",
            null,
            false,
            listOf(),
            listOf(0, 0, 1080, 2340),
            null,
            listOf(),
            ('0'..'9').map { key("$it", "key$it") } + listOfNotNull(if (ok) key("OK", "ok") else null),
        )
    )

/** A pattern view with no children: its cells are a 3x3 grid on its square. */
internal fun patternPad() =
    listOf(
        Raw(
            "lockpatternview",
            "",
            null,
            false,
            listOf(),
            listOf(0, 900, 900, 1800),
            "com.android.systemui:id/lockPatternView",
            listOf(),
        )
    )

/** The lock screen: `bouncer` is what each read gives; `opens` unlocks it when the entry is done. */
internal class FakeLock(var bouncer: List<Raw> = pinPad(), var opens: Boolean = true) : LockScreen {
    val log: MutableList<String> = Collections.synchronizedList(mutableListOf())
    @Volatile var locked = true
    var onPress: (() -> Unit)? = null

    override fun locked() = locked

    override fun dismiss() {
        log += "dismiss"
    }

    override fun close() {
        log += "close"
    }

    override fun bouncer(): List<Raw> {
        log += "read"
        return bouncer
    }

    override fun press(handle: Any?): Boolean {
        log += "press $handle"
        onPress?.invoke()
        if (handle == "ok" && opens) locked = false
        return true
    }

    override fun draw(points: List<Pair<Int, Int>>, ms: Long): Boolean {
        log += "draw $points $ms"
        if (opens) locked = false
        return true
    }

    override fun relock() =
        true.also {
            log += "relock"
            locked = true
        }

    /** The session's end cutting the wait short: thrown by the sleep after this many presses. */
    var interruptAfter: Int? = null

    override fun sleep(ms: Long) {
        log += "sleep $ms"
        if (interruptAfter == log.count { it.startsWith("press") }) throw InterruptedException()
    }

    fun touched() = log.any { it.startsWith("press") || it.startsWith("draw") }
}

class UnlockRulesTest {
    private val dirs = mutableListOf<File>()

    /** A store in a folder of its own, removed after the test; a plain AES key in place of the Keystore's. */
    private fun store(): UnlockStore {
        val key = KeyGenerator.getInstance("AES").apply { init(256) }.generateKey()
        return UnlockStore(Files.createTempDirectory("unlock").toFile().also(dirs::add)) { key }
    }

    @After fun removeStores() = dirs.forEach { it.deleteRecursively() }

    @Test
    fun pinFormatValidated() {
        assertNotNull(Secret.of("pin", "1234"))
        assertNotNull(Secret.of("pin", "0".repeat(16)))
        assertNull(Secret.of("pin", "123"))
        assertNull(Secret.of("pin", "1".repeat(17)))
        assertNull(Secret.of("pin", "12a4"))
        assertNull(Secret.of("pin", "12 34"))
        assertNull(Secret.of("password", "1234"))
        assertEquals("Secret(pin)", Secret.of("pin", "1234").toString()) // never the digits
    }

    @Test
    fun patternFormatValidated() {
        assertNotNull(Secret.of("pattern", "1235"))
        assertNotNull(Secret.of("pattern", "123456789"))
        assertNull(Secret.of("pattern", "123"))
        assertNull(Secret.of("pattern", "1023")) // cells are 1-9
        assertNull(Secret.of("pattern", "1123")) // a cell once
        assertEquals("Secret(pattern)", Secret.of("pattern", "1235").toString())
    }

    @Test
    fun bouncerReadGivesTheKind() {
        assertTrue(bouncer(pinPad()) is PinPad)
        assertEquals("ok", (bouncer(pinPad()) as PinPad).ok)
        assertNull((bouncer(pinPad(ok = false)) as PinPad).ok)
        val cells = (bouncer(patternPad()) as PatternPad).cells
        assertEquals(listOf(150 to 1050, 450 to 1050, 750 to 1050, 150 to 1350), cells.take(4))
        assertEquals(750 to 1650, cells[8])
        // a pad missing a digit, or with one twice, is no pad
        val partial =
            listOf(
                Raw("group", "", null, false, listOf(), listOf(), null, listOf(), ('1'..'9').map { key("$it", "k") })
            )
        assertNull(bouncer(partial))
        assertNull(bouncer(pinPad() + pinPad()))
        assertNull(bouncer(listOf()))
    }

    @Test
    fun pinEnteredByNodeActionsThenOk() {
        val lock = FakeLock()
        val s = store().apply { save(Secret.of("pin", "2580")!!) }
        val u = Unlock(s)
        assertEquals("entered", u.unlock(lock))
        assertTrue(u.entered) // our entry opened it: relocked at the end
        assertEquals(
            listOf(
                "press key2",
                "sleep $PIN_DIGIT_MS",
                "press key5",
                "sleep $PIN_DIGIT_MS",
                "press key8",
                "sleep $PIN_DIGIT_MS",
                "press key0",
                "sleep $PIN_DIGIT_MS",
                "press ok",
            ),
            lock.log
                .dropWhile { !it.startsWith("press") }
                .filter { it.startsWith("press") || it == "sleep $PIN_DIGIT_MS" },
        )
        assertEquals("dismiss", lock.log.first())
        assertEquals("close", lock.log.last())
        assertFalse(s.paused)
    }

    @Test
    fun patternDrawnThroughTheCells() {
        val lock = FakeLock(patternPad())
        val s = store().apply { save(Secret.of("pattern", "1478")!!) }
        assertEquals("entered", Unlock(s).unlock(lock))
        assertTrue("draw [(150, 1050), (150, 1350), (150, 1650), (450, 1650)] ${4 * PATTERN_CELL_MS}" in lock.log)
    }

    @Test
    fun wrongKindTouchesNothing() {
        for ((secret, pad) in
            listOf(Secret.of("pin", "1234")!! to patternPad(), Secret.of("pattern", "1235")!! to pinPad())) {
            val lock = FakeLock(pad)
            val s = store().apply { save(secret) }
            assertEquals("locked", Unlock(s).unlock(lock))
            assertFalse(lock.touched())
            assertFalse(s.paused) // no try used
        }
        // an unreadable bouncer: looked for every BOUNCER_POLL_MS for BOUNCER_WAIT_MS, then nothing touched
        val lock = FakeLock(listOf())
        val s = store().apply { save(Secret.of("pin", "1234")!!) }
        assertEquals("locked", Unlock(s).unlock(lock))
        assertFalse(lock.touched())
        assertEquals((BOUNCER_WAIT_MS / BOUNCER_POLL_MS).toInt(), lock.log.count { it == "read" })
        assertEquals("close", lock.log.last())
    }

    @Test
    fun noSecretOrUnlockedWithoutEntry() {
        val lock = FakeLock()
        assertEquals("locked", Unlock(store()).unlock(lock))
        assertTrue(lock.log.isEmpty()) // no secret: not even woken
        // a lock with nothing to enter (swipe only, a trusted state, a face) goes at the dismissal
        val open =
            object : LockScreen by FakeLock() {
                var reads = 0

                override fun locked() = reads == 0

                override fun bouncer() = listOf<Raw>().also { reads++ }
            }
        val u = Unlock(store().apply { save(Secret.of("pin", "1234")!!) })
        assertEquals("already", u.unlock(open))
        assertFalse(u.entered)
    }

    @Test
    fun failureKeepsSecretAndPauses() {
        val lock = FakeLock(opens = false)
        val s = store().apply { save(Secret.of("pin", "1234")!!) }
        val unlock = Unlock(s)
        assertEquals("unlock_paused", unlock.unlock(lock))
        assertEquals("pin", s.load()?.kind) // kept
        assertTrue(s.paused)
        assertEquals("paused", s.state())
        // one try per lock: paused, nothing is woken or touched again
        val again = FakeLock()
        assertEquals("unlock_paused", unlock.unlock(again))
        assertTrue(again.log.isEmpty())
    }

    @Test
    fun ownerUnlockClearsPause() {
        val lock = FakeLock(opens = false)
        val s = store().apply { save(Secret.of("pin", "1234")!!) }
        var t = 0L
        val unlock = Unlock(s, now = { t })
        lock.onPress = unlock::userPresent // a USER_PRESENT during Clark's own try is Clark's, not the owner's
        assertEquals("unlock_paused", unlock.unlock(lock))
        assertTrue(s.paused)
        t += UNLOCK_WAIT_MS + 1 // past the window of Clark's late success
        unlock.userPresent()
        assertFalse(s.paused) // the owner's own unlock afterwards clears it
        assertEquals("ready", s.state())
    }

    @Test
    fun pauseWrittenBeforeFirstTouch() {
        val s = store().apply { save(Secret.of("pin", "1234")!!) }
        val lock = FakeLock()
        var pausedAtFirstPress: Boolean? = null
        lock.onPress = { if (pausedAtFirstPress == null) pausedAtFirstPress = s.paused }
        assertEquals("entered", Unlock(s).unlock(lock))
        assertEquals(true, pausedAtFirstPress) // a process dying mid-entry leaves it paused
        assertFalse(s.paused) // this try reached ok: cleared
        // the pause cannot be written: nothing is touched
        val broken = store().apply { save(Secret.of("pin", "1234")!!) }
        File(dirs.last(), "unlock.failures").mkdir() // its write now fails
        val untouched = FakeLock()
        assertEquals("locked", Unlock(broken).unlock(untouched))
        assertFalse(untouched.touched())
    }

    @Test
    fun interruptMidEntryPausesWithoutOk() {
        val s = store().apply { save(Secret.of("pin", "1234")!!) }
        val lock = FakeLock().apply { interruptAfter = 2 }
        val u = Unlock(s)
        assertEquals("unlock_paused", u.unlock(lock))
        assertTrue(u.entered) // it touched the bouncer: relocked if it opens
        assertTrue(Thread.interrupted()) // kept for the session's end, cleared here
        assertFalse("press ok" in lock.log)
        assertEquals(listOf("press key1", "press key2"), lock.log.filter { it.startsWith("press") })
        assertTrue(s.paused)
        assertEquals("close", lock.log.last())
    }

    @Test
    fun threeFailuresInARowStayPausedUntilSavedAgain() {
        val s = store().apply { save(Secret.of("pin", "1234")!!) }
        var t = 0L
        val unlock = Unlock(s, now = { t })
        fun fail() {
            assertEquals("unlock_paused", unlock.unlock(FakeLock(opens = false)))
            t += UNLOCK_WAIT_MS + 1
        }
        fail()
        unlock.userPresent() // the owner's unlock, maybe by a fingerprint: the system's count may not be reset
        assertFalse(s.paused)
        fail()
        unlock.userPresent() // two in a row: still cleared, Clark tries again
        assertFalse(s.paused)
        assertEquals("entered", unlock.unlock(FakeLock())) // a success resets the count
        fail()
        unlock.userPresent()
        fail()
        unlock.userPresent()
        // a lock that goes at the dismissal with nothing entered (a trusted state, a face) proves nothing about the
        // secret: the count stays
        val open =
            object : LockScreen by FakeLock() {
                var reads = 0

                override fun locked() = reads == 0

                override fun bouncer() = listOf<Raw>().also { reads++ }
            }
        assertEquals("already", unlock.unlock(open))
        assertEquals(2, s.failures)
        fail()
        unlock.userPresent() // three in a row: the owner's unlock no longer clears it
        assertTrue(s.paused)
        assertEquals("unlock_paused", unlock.unlock(FakeLock()))
        s.save(Secret.of("pin", "1234")!!) // the owner saves the secret again
        assertEquals("ready", s.state())
        assertEquals("entered", unlock.unlock(FakeLock()))
    }

    @Test
    fun lateUserPresentIsClarksSuccess() {
        val s = store().apply { save(Secret.of("pin", "1234")!!) }
        var t = 0L
        val relocks = mutableListOf<Long>()
        val unlock = Unlock(s, relock = { relocks += t }, now = { t })
        assertEquals("unlock_paused", unlock.unlock(FakeLock(opens = false)))
        t += UNLOCK_WAIT_MS // the keyguard took the entry late
        unlock.userPresent()
        assertEquals(listOf(UNLOCK_WAIT_MS), relocks) // not left unlocked
        assertFalse(s.paused) // the pause goes...
        assertEquals(1, s.failures) // ...but not the count: it may have been the owner's fingerprint
        assertEquals("entered", unlock.unlock(FakeLock()))
        // a second USER_PRESENT is the owner's: no relock
        unlock.userPresent()
        assertEquals(1, relocks.size)
        // after the third failure in a row a late USER_PRESENT (maybe the owner's fingerprint) relocks but keeps the
        // pause
        repeat(3) {
            assertEquals("unlock_paused", unlock.unlock(FakeLock(opens = false)))
            t += UNLOCK_WAIT_MS + 1
            if (it < 2) unlock.userPresent() // the owner's own unlocks between them
        }
        assertEquals(3, s.failures)
        t -= 1 // inside the window after the third
        unlock.userPresent()
        assertEquals(2, relocks.size)
        assertTrue(s.paused)
    }

    /**
     * A Control with a scripted lock: `unlock` answers `result` and unlocks it on entered or already; `throw` throws
     * after an entry that unlocked it; `during` runs inside the unlock.
     */
    private class Run(
        @Volatile var locked: Boolean = true,
        val result: String = "entered",
        val lockedAfterTake: Boolean = false,
    ) {
        val sent = LinkedBlockingQueue<Any>()
        val log: MutableList<String> = Collections.synchronizedList(mutableListOf())
        var during: (Control) -> Unit = {}
        @Volatile var entered = false
        val control: Control =
            Control(
                {
                    sent.put(it)
                    true
                },
                {
                    sent.put(it)
                    true
                },
                { FakePhone() },
                { locked },
                watch = { log += "watch" },
                take = { notice, _ ->
                    log += "take $notice"
                    if (lockedAfterTake) locked = true
                },
                unlock = {
                    log += "unlock"
                    during(control)
                    entered = result == "entered" || result == "throw"
                    if (result in setOf("entered", "already", "throw")) locked = false
                    if (result == "throw") error("keystore") else result
                },
                entered = { entered },
                relock = {
                    log += "relock"
                    locked = true
                },
            )

        fun next(): Any = sent.poll(5, TimeUnit.SECONDS) ?: error("nothing sent")

        fun none() = assertNull(sent.poll(300, TimeUnit.MILLISECONDS))
    }

    @Test
    fun relockUnlessTakenBack() {
        // Clark unlocked it: no notice (a locked phone is not in use), locked again at the end
        Run().apply {
            control.handle(ControlStart("s1", unlock = true))
            assertEquals(ControlReady("s1", "ok"), next())
            control.handle(ControlEnd("s1", "done"))
            awaitLog(log, "relock")
            assertEquals(listOf("watch", "unlock", "take false", "relock"), log)
        }
        // taken back: the phone is the owner's
        Run().apply {
            control.handle(ControlStart("s2", unlock = true))
            assertEquals(ControlReady("s2", "ok"), next())
            control.takeBack()
            assertEquals(ControlEnded("s2", "taken_back"), next())
            assertFalse("relock" in log)
        }
        // not locked at the start: Clark did not unlock it, the notice rule applies
        Run(locked = false).apply {
            control.handle(ControlStart("s3", unlock = true))
            assertEquals(ControlReady("s3", "ok"), next())
            control.handle(ControlEnd("s3", "done"))
            control.handle(ControlStart("s4", unlock = false)) // waits for s3's release
            assertEquals(ControlReady("s4", "ok"), next())
            assertEquals(listOf("watch", "take true", "watch", "take true"), log)
        }
        // locked without unlock asked, or the unlock paused or failing: refused, nothing unlocked
        Run().apply {
            control.handle(ControlStart("s5", unlock = false))
            assertEquals(ControlReady("s5", "locked"), next())
            assertTrue(log.isEmpty())
        }
        Run(result = "unlock_paused").apply {
            control.handle(ControlStart("s6", unlock = true))
            assertEquals(ControlReady("s6", "unlock_paused"), next())
            assertFalse(log.any { it.startsWith("take") || it == "relock" })
        }
        // an unlock that threw after its entry opened the phone: refused, and locked again all the same
        Run(result = "throw").apply {
            control.handle(ControlStart("s7", unlock = true))
            assertEquals(ControlReady("s7", "locked"), next())
            awaitLog(log, "relock")
            assertFalse(log.any { it.startsWith("take") })
        }
    }

    @Test
    fun noticeUnlessClarksEntryOpenedIt() {
        // open before any entry (a trusted state, a face, a swipe): the owner may be there, so the notice; it was
        // locked at the start, so it is locked again at the end
        Run(result = "already").apply {
            control.handle(ControlStart("s1", unlock = true))
            assertEquals(ControlReady("s1", "ok"), next())
            control.handle(ControlEnd("s1", "done"))
            awaitLog(log, "relock")
            assertEquals(listOf("watch", "unlock", "take true", "relock"), log)
        }
        // ...unless the owner took it back
        Run(result = "already").apply {
            control.handle(ControlStart("s2", unlock = true))
            assertEquals(ControlReady("s2", "ok"), next())
            control.takeBack()
            assertEquals(ControlEnded("s2", "taken_back"), next())
            assertFalse("relock" in log)
        }
    }

    @Test
    fun sideKeyOrEndDuringUnlock() {
        // the side key during the unlock: taken back, no take, no relock, no ControlReady
        Run().apply {
            during = { it.takeBack() }
            control.handle(ControlStart("s1", unlock = true))
            assertEquals(ControlEnded("s1", "taken_back"), next())
            none()
            assertEquals(listOf("watch", "unlock"), log)
        }
        // the controller's end during the unlock: straight to the relock
        Run().apply {
            during = { it.handle(ControlEnd("s2", "done")) }
            control.handle(ControlStart("s2", unlock = true))
            awaitLog(log, "relock")
            none()
            assertEquals(listOf("watch", "unlock", "relock"), log)
        }
        // locked again by the time the hold is up: locked, never ok on a locked phone
        Run(lockedAfterTake = true).apply {
            control.handle(ControlStart("s3", unlock = true))
            assertEquals(ControlReady("s3", "locked"), next())
            awaitLog(log, "take false")
            none()
            assertFalse("relock" in log) // already locked
        }
    }

    private fun awaitLog(log: List<String>, entry: String) {
        val until = System.nanoTime() + TimeUnit.SECONDS.toNanos(5)
        while (entry !in log) {
            assertTrue("never: $entry in $log", System.nanoTime() < until)
            Thread.sleep(10)
        }
    }
}
