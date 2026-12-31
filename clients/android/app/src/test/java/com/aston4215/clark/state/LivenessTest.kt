package com.aston4215.clark.state

import com.aston4215.clark.IN_USE_INPUT_SECONDS
import com.aston4215.clark.control.OWN_SETTLE_MS
import com.aston4215.clark.control.SystemUse
import com.aston4215.clark.control.inUse
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class LivenessTest {
    private val now = 1_000_000L

    private val recent = now - (IN_USE_INPUT_SECONDS - 1) * 1000L
    private val old = now - (IN_USE_INPUT_SECONDS + 1) * 1000L

    @Test
    fun anOpenPhoneIsInUseHoweverOldTheLastTouch() {
        for (last in listOf(recent, old, null)) {
            assertTrue(inUse(screenOn = true, locked = false, clarksUnlock = false, lastInputMs = last, nowMs = now))
            assertFalse(inUse(screenOn = false, locked = false, clarksUnlock = false, lastInputMs = last, nowMs = now))
            assertFalse(inUse(screenOn = true, locked = true, clarksUnlock = false, lastInputMs = last, nowMs = now))
        }
    }

    @Test
    fun afterClarksOwnUnlockOnlyRecentInputCounts() {
        assertTrue(inUse(screenOn = true, locked = false, clarksUnlock = true, lastInputMs = recent, nowMs = now))
        for (last in listOf(old, null)) assertFalse(
            inUse(screenOn = true, locked = false, clarksUnlock = true, lastInputMs = last, nowMs = now)
        )
    }

    @Test
    fun inputReportedOnceAMinute() {
        var t = 0L
        val sent = mutableListOf<String>()
        val clock = InputClock({ t }) { sent += it }
        assertNull(clock.lastMs)
        clock.input()
        t = 59_000
        clock.input()
        assertEquals(1, sent.size)
        assertEquals(59_000L, clock.lastMs) // kept at once, only the report waits
        t = 60_000
        clock.input()
        assertEquals(listOf("1970-01-01T00:00:00Z", "1970-01-01T00:01:00Z"), sent)
    }

    @Test
    fun clarksOwnActionsAreNotTheOwnersInput() {
        var t = 0L
        val system = SystemUse({ t })
        assertTrue(system.owner())
        system.own { assertFalse(system.owner()) } // while Clark acts
        t = OWN_SETTLE_MS - 1
        assertFalse(system.owner()) // events that trail the action
        t = OWN_SETTLE_MS
        assertTrue(system.owner())
    }
}
