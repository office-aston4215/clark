package com.aston4215.clark.control

import com.aston4215.clark.ControlEnd
import com.aston4215.clark.ControlEnded
import com.aston4215.clark.ControlReady
import com.aston4215.clark.ControlStart
import com.aston4215.clark.Observation
import com.aston4215.clark.Observe
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

private val PIP = listOf(600, 1500, 1000, 1725) // center 800, 1612; the right edge (1080 px screen) is nearer
private val STASHED = listOf(1000, 1500, 1400, 1725) // 80 of its 400 px left on screen
private const val RESTORED = "swipe 1040 1612 800 1612" // from its visible part back to where it was

class PipTest {
    @Test
    fun aPipIsDraggedToTheNearestEdgeAndBack() {
        val screen = FakeScreen(false, PIP, STASHED)
        val back = stash(screen)
        assertEquals(listOf("swipe 800 1612 1079 1612", "sleep $PIP_SETTLE_MS"), screen.log)
        restore(screen, back!!)
        assertEquals(RESTORED, screen.log.last())
        val left = FakeScreen(false, listOf(10, 100, 410, 325), null) // gone after the drag: nothing to restore
        assertNull(stash(left))
        assertEquals(listOf("swipe 210 212 0 212", "sleep $PIP_SETTLE_MS"), left.log)
    }

    @Test
    fun aPipStillOnScreenIsClosed() {
        val screen = FakeScreen(false, PIP, PIP)
        assertNull(stash(screen))
        assertEquals("close pip", screen.log.last())
        assertNull(stash(FakeScreen(false, null)))
    }

    @Test
    fun pipRestoredOnEveryExit() {
        // the phone in use: the PIP comes back at every end but a take-back or a phone locked meanwhile
        fun session(phone: Phone = FakePhone()) =
            Held(FakeScreen(true, PIP, STASHED), phone).also {
                it.control.handle(ControlStart("s1", unlock = false))
                assertEquals(ControlReady("s1", "ok"), it.next())
            }
        for (reason in listOf("done", "stopped")) { // the controller's end, the emergency stop
            session().apply {
                control.handle(ControlEnd("s1", reason))
                screen.await(RESTORED)
            }
        }
        session().apply { // the side key: the owner holds the phone, no drag into their hands or onto the lock screen
            screen.off!!()
            assertEquals(ControlEnded("s1", "taken_back"), next()) // sent after the release
            assertTrue("border false" in screen.log && RESTORED !in screen.log)
        }
        session().apply { // locked (or the screen off) by the time the session ends
            screen.inUse = false
            control.handle(ControlEnd("s1", "done"))
            screen.await("border false")
            assertTrue(RESTORED !in screen.log)
        }
        session().apply {
            control.linkLost()
            screen.await(RESTORED)
        }
        val failing =
            object : Phone by FakePhone() {
                override fun read(): Observation = error("binder died")
            }
        session(failing).apply {
            control.handle(Observe(1, screenshot = false))
            assertEquals(ControlEnded("s1", "error"), next())
            screen.await(RESTORED)
        }
        session().apply { // the service unbound mid-session
            phone = null
            control.handle(Observe(1, screenshot = false))
            assertEquals(ControlEnded("s1", "error"), next())
            screen.await(RESTORED)
            assertTrue("hold false" in screen.log && "border false" in screen.log)
        }
    }
}
