package com.aston4215.clark.link

import org.junit.Assert.assertEquals
import org.junit.Test

class OutageTest {
    private var now = 0L
    private var online = true
    private val seen = mutableListOf<String>()
    private val outage =
        Outage(
            { now },
            { online },
            onSilent = { seen += "silent" },
            onOutage = { seen += "outage ${it / 1000}" },
            onAnswered = { seen += "answered" },
        )

    /** Attempts every 30 s, as the link's longest backoff, over `seconds`. */
    private fun failing(seconds: Int) =
        repeat(seconds / 30) {
            now += 30_000
            outage.attempt(false)
        }

    @Test
    fun oneAlertAfterFiveSilentMinutesAndItGoesWithTheNextAnswer() {
        outage.attempt(false)
        failing(270)
        assertEquals(listOf("silent"), seen)
        failing(30)
        assertEquals(listOf("silent", "outage 300"), seen)
        failing(3600) // the owner may have dismissed it: never again for the same outage
        assertEquals(2, seen.size)
        outage.attempt(true)
        outage.attempt(false)
        failing(300)
        assertEquals(listOf("silent", "outage 300", "answered", "silent", "outage 300"), seen)
    }

    @Test
    fun aPhoneWithoutInternetSaysNothingOfTheComputer() {
        outage.attempt(false)
        online = false
        failing(3600)
        online = true
        failing(300) // counted from the first failure online
        assertEquals(listOf("silent", "silent"), seen)
        outage.offline()
        now += 3_600_000
        outage.attempt(false)
        failing(270)
        assertEquals(listOf("silent", "silent", "silent"), seen)
    }

    @Test
    fun oneFailureAfterASleepIsNotAnOutage() { // the phone's radio is only waking up
        outage.attempt(false)
        now += 3_600_000
        outage.attempt(false)
        assertEquals(listOf("silent"), seen)
        now += 30_000
        outage.attempt(false)
        assertEquals(listOf("silent", "outage 3630"), seen)
    }
}
