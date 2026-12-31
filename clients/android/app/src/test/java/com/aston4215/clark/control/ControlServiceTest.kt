package com.aston4215.clark.control

import com.aston4215.clark.ControlEnded
import com.aston4215.clark.ControlReady
import com.aston4215.clark.ControlStart
import com.aston4215.clark.Look
import com.aston4215.clark.Looked
import com.aston4215.clark.Observation
import java.util.concurrent.LinkedBlockingQueue
import java.util.concurrent.TimeUnit
import org.junit.Assert.assertArrayEquals
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

/** `device_look`: a read-only look outside any session (no take, release, border, hold or input). */
class ControlServiceTest {
    private class Rig(phone: Phone?, locked: Boolean = false, silentMs: Long = 60_000) {
        val sent = LinkedBlockingQueue<Any>()
        val steps = java.util.Collections.synchronizedList(mutableListOf<String>())
        val control =
            Control(
                {
                    sent.put(it)
                    true
                },
                {
                    sent.put(it)
                    true
                },
                { phone },
                { locked },
                take = { _, _ -> steps += "take" },
                release = { steps += "release" },
                watch = { steps += "watch" },
                silentMs = silentMs,
            )

        fun next(): Any = sent.poll(5, TimeUnit.SECONDS) ?: error("nothing sent")
    }

    @Test
    fun lookAnswersWithoutSession() {
        val phone = FakePhone().apply { shot = Shot(byteArrayOf(1, 2, 3), 0.5) }
        val rig = Rig(phone)
        rig.control.handle(Look(5, screenshot = true))
        val looked = rig.next() as Looked
        assertEquals(listOf(5, "ok", true, 3), listOf(looked.seq, looked.outcome, looked.screenshot, looked.nodes.size))
        assertNull(looked.note)
        assertArrayEquals(byteArrayOf(3, 5, 0, 0, 0, 1, 2, 3), rig.next() as ByteArray) // kind 3, seq 5, the JPEG
        assertEquals(listOf<String>(), phone.calls) // no input of any kind
        assertEquals(listOf<String>(), rig.steps) // no border, hold, notice or PIP
    }

    @Test
    fun lookWithoutAScreenshotSendsNoFrame() {
        val rig = Rig(FakePhone().apply { shot = Shot(byteArrayOf(1), 1.0) })
        rig.control.handle(Look(1, screenshot = false))
        assertEquals(false, (rig.next() as Looked).screenshot)
        assertNull(rig.sent.poll(200, TimeUnit.MILLISECONDS))
    }

    @Test
    fun lookReadsLockedScreen() {
        val phone = FakePhone(app = "com.android.systemui")
        val rig = Rig(phone, locked = true)
        rig.control.handle(Look(2, screenshot = false))
        val looked = rig.next() as Looked
        assertEquals("ok", looked.outcome) // the keyguard is read like any screen; no unlock, no input
        assertEquals("com.android.systemui", looked.app)
        assertEquals(3, looked.nodes.size)
        assertEquals(listOf<String>(), rig.steps)
        assertEquals(listOf<String>(), phone.calls)
    }

    @Test
    fun lookThatCannotReadStillAnswersFailed() {
        val phone =
            object : Phone by FakePhone() {
                override fun read(): Observation = throw IllegalStateException("tree gone")
            }
        val rig = Rig(phone)
        rig.control.handle(Look(6, screenshot = true))
        val looked = rig.next() as Looked
        assertEquals(listOf(6, "failed", 0), listOf(looked.seq, looked.outcome, looked.nodes.size))
        assertEquals("The screen could not be read (IllegalStateException).", looked.note)
    }

    private fun failedOnce(rig: Rig, seq: Int): Looked {
        val looked = rig.next() as Looked
        assertEquals(
            listOf(seq, "failed", 0, false),
            listOf(looked.seq, looked.outcome, looked.nodes.size, looked.screenshot),
        )
        assertNull(rig.sent.poll(200, TimeUnit.MILLISECONDS)) // exactly one answer, no frame
        return looked
    }

    @Test
    fun lookWhoseScreenshotThrowsAnErrorStillAnswersFailed() {
        val phone =
            object : Phone by FakePhone() {
                override fun screenshot(): Shot = throw OutOfMemoryError("encode")
            }
        val rig = Rig(phone)
        rig.control.handle(Look(7, screenshot = true))
        assertEquals("The screen could not be read (OutOfMemoryError).", failedOnce(rig, 7).note)
    }

    @Test
    fun lookWhoseServiceLookupThrowsStillAnswersFailed() {
        val sent = LinkedBlockingQueue<Any>()
        val control =
            Control(
                {
                    sent.put(it)
                    true
                },
                {
                    sent.put(it)
                    true
                },
                { throw StackOverflowError() },
                { false },
            )
        control.handle(Look(8, screenshot = false))
        val looked = sent.poll(5, TimeUnit.SECONDS) as Looked
        assertEquals(listOf(8, "failed"), listOf(looked.seq, looked.outcome))
        assertEquals("The screen could not be read (StackOverflowError).", looked.note)
        assertNull(sent.poll(200, TimeUnit.MILLISECONDS))
    }

    @Test
    fun lookFailureOfAnAnonymousClassNamesTheJavaClass() {
        val phone =
            object : Phone by FakePhone() {
                override fun read(): Observation = throw object : RuntimeException() {}
            }
        val rig = Rig(phone)
        rig.control.handle(Look(9, screenshot = false))
        val note = failedOnce(rig, 9).note!!
        assertTrue(
            note,
            note.startsWith("The screen could not be read (com.aston4215.clark.control.") && !note.contains("null"),
        )
    }

    @Test
    fun lookWithoutTheServiceIsControlOff() {
        val rig = Rig(null)
        rig.control.handle(Look(3, screenshot = true))
        val looked = rig.next() as Looked
        assertEquals(listOf(3, "control_off", 0), listOf(looked.seq, looked.outcome, looked.nodes.size))
    }

    @Test
    fun lookDuringASessionIsBusy() {
        val rig = Rig(FakePhone())
        rig.control.handle(ControlStart("s1", unlock = false))
        assertEquals(ControlReady("s1", "ok"), rig.next())
        rig.control.handle(Look(4, screenshot = false))
        val looked = rig.next() as Looked
        assertEquals(listOf(4, "busy"), listOf(looked.seq, looked.outcome))
        assertTrue(rig.sent.isEmpty())
        rig.control.linkLost()
    }

    /** A controller that hangs with its socket open: the phone releases itself, with nobody's help. */
    @Test
    fun aSilentControllerLosesThePhone() {
        val rig = Rig(FakePhone(), silentMs = 200)
        rig.control.handle(ControlStart("s1", unlock = false))
        assertEquals(ControlReady("s1", "ok"), rig.next())
        assertTrue(rig.control.active())
        assertEquals(ControlEnded("s1", "error"), rig.next())
        val until = System.nanoTime() + 5_000_000_000
        while ("release" !in rig.steps && System.nanoTime() < until) Thread.sleep(10)
        assertEquals("release", rig.steps.last())
        assertEquals(false, rig.control.active())
    }
}
