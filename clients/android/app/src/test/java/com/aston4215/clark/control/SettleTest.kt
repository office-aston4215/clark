package com.aston4215.clark.control

import com.aston4215.clark.Action
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

/** A clock the test moves: `sleep` advances it, then fires what is scheduled. */
private class FakeClock {
    var now = 0L
    var slept = 0L
    val at = sortedMapOf<Long, () -> Unit>()

    fun sleep(ms: Long) {
        slept += ms
        now += ms
        while (at.isNotEmpty() && at.firstKey() <= now) at.remove(at.firstKey())!!.invoke()
    }
}

class SettleTest {
    private fun settle(c: FakeClock) = Settle({ c.now }, c::sleep)

    @Test
    fun settlesAfterTap() {
        val c = FakeClock()
        val s = settle(c)
        val phone = FakePhone()
        c.at[60L] = { s.event() } // the tap's own screen change
        runBatch(phone, 1, listOf(Action("click_at", x = 1, y = 2)), phone.read(), s)
        // quiet 150 ms after the event at 60 ends at 210; the final settle then needs 300 ms of quiet: 510
        assertEquals(510L, c.now)
    }

    @Test
    fun finalSettleBeforeObservation() {
        val c = FakeClock()
        val reads = mutableListOf<Long>()
        val base = FakePhone()
        val phone =
            object : Phone by base {
                override fun read() = base.read().also { reads += c.now }
            }
        runBatch(phone, 1, listOf(Action("click_at", x = 1, y = 2)), base.read(), settle(c))
        assertTrue(reads.last() >= 450L) // 150 ms after the tap, then 300 ms, then the observation
    }

    @Test
    fun noSettleAfterLookOrWait() {
        val c = FakeClock()
        val phone = FakePhone()
        val r =
            runBatch(
                phone,
                1,
                listOf(Action("look"), Action("wait", ms = 0), Action("wait_text", text = "x", seconds = 1.0)),
                phone.read(),
                settle(c),
            )
        assertEquals(3, r.done)
        assertEquals(0L, c.slept)
    }

    @Test
    fun givesUpAtTheMax() {
        val c = FakeClock()
        val s = settle(c)
        fun chatter() {
            s.event()
            c.at[c.now + 100] = ::chatter
        }
        c.at[50L] = ::chatter
        assertFalse(s.wait(SETTLE_QUIET_MS, SETTLE_MAX_MS))
        assertTrue(c.now in 1000L..1050L)
    }
}
