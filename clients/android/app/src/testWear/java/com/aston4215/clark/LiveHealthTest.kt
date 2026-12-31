package com.aston4215.clark

import java.time.Instant
import java.time.ZoneId
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test

class LiveHealthTest {
    private val seoul = ZoneId.of("Asia/Seoul")
    private val t0 = Instant.parse("2026-12-24T08:31:00Z")

    @Test
    fun aBucketGrowsOverBatchesAndOnlyTheTouchedOnesAreSent() {
        val live = Live()
        live.rate(listOf(t0 to 60.0, t0.plusSeconds(300) to 70.0))
        val b = live.rate(listOf(t0.plusSeconds(330) to 90.0)).single()
        assertEquals(listOf("2026-12-24T08:35:00Z", 80.0, 70.0, 90.0), listOf(b.start, b.value, b.low, b.high))
        assertEquals("a batch delivered twice counts once", listOf(b), live.rate(listOf(t0.plusSeconds(330) to 90.0)))
    }

    @Test
    fun aBatchThatCoversHoursIsSentWhole() {
        val all = Live().rate((0 until 36).map { t0.plusSeconds(it * 300L) to 60.0 })
        assertEquals(36, all.size)
    }

    @Test
    fun stepsBelongToTheDayTheyWereCountedIn() {
        val live = Live()
        val beforeMidnight = Instant.parse("2026-12-24T14:58:00Z") // 23:58 in Seoul, handed over after midnight
        val s = live.steps(listOf(beforeMidnight to 9000L), seoul).single()
        assertEquals(
            listOf("steps:2026-12-24", "2026-12-23T15:00:00Z", "2026-12-24T14:58:00Z"),
            listOf(s.id, s.start, s.end),
        )
        // the interval's end is midnight itself: still that day's count
        assertEquals(
            "steps:2026-12-24",
            live.steps(listOf(Instant.parse("2026-12-24T15:00:00Z") to 9001L), seoul).single().id,
        )
        // one batch over midnight: each day its own
        val two =
            live.steps(
                listOf(
                    beforeMidnight to 9002L,
                    Instant.parse("2026-12-24T15:00:00Z") to 0L,
                    Instant.parse("2026-12-24T15:10:00Z") to 12L,
                ),
                seoul,
            )
        assertEquals(listOf("steps:2026-12-24" to 9002.0, "steps:2026-12-25" to 12.0), two.map { it.id to it.value })
    }

    @Test
    fun theSameStepsLaterAreNotSentAgain() {
        val live = Live()
        live.steps(listOf(t0 to 100L), seoul)
        assertEquals(emptyList<HealthSample>(), live.steps(listOf(t0.plusSeconds(600) to 100L), seoul))
        assertEquals(emptyList<HealthSample>(), live.steps(emptyList(), seoul))
        assertEquals(emptyList<HealthSample>(), live.steps(listOf(t0.plusSeconds(900) to 100L), seoul))
        assertEquals(101.0, live.steps(listOf(t0.plusSeconds(1200) to 101L), seoul).single().value, 0.0)
    }

    @Test
    fun aMeasurementIsRefusedWithItsReason() {
        assertNull(refusal(signed = true, wanted = true, allowed = true))
        assertEquals("The watch is signed out.", refusal(signed = false, wanted = false, allowed = false))
        assertEquals("Health is turned off on the watch.", refusal(signed = true, wanted = false, allowed = false))
        assertEquals(
            "Clark may not read the heart rate on the watch.",
            refusal(signed = true, wanted = true, allowed = false),
        )
    }

    @Test
    fun aRefusalNeverCarriesTheReading() {
        val got = Result.success(t0 to 61.0)
        assertEquals(HealthResult(3, "r", 61.0, "2026-12-24T08:31:00Z", null), measured(3, "r", null, got))
        assertEquals(
            HealthResult(3, "r", null, null, "The watch is signed out."),
            measured(3, "r", "The watch is signed out.", got),
        )
        assertEquals(
            HealthResult(3, "r", null, null, "No reading. Is the watch snug on the wrist?"),
            measured(3, "r", null, Result.success(null)),
        )
        assertEquals(
            HealthResult(3, "r", null, null, "The watch could not start measuring."),
            measured(3, "r", null, Result.failure(Exception())),
        )
    }

    @Test
    fun onlyAChangeBetweenAsleepAndAwakeIsSent() {
        val live = Live()
        assertEquals(1.0, live.asleep(true, t0)!!.value, 0.0)
        assertNull(live.asleep(true, t0.plusSeconds(60)))
        assertEquals(
            "asleep:2026-12-24T09:31:00Z" to 0.0,
            live.asleep(false, t0.plusSeconds(3600))!!.let { it.id to it.value },
        )
        assertNull(live.asleep(false, t0.plusSeconds(7200))) // passive to exercise
    }
}
