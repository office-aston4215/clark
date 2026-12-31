package com.aston4215.clark.health

import com.aston4215.clark.EmergencyStop
import com.aston4215.clark.Health
import com.aston4215.clark.HealthResult
import com.aston4215.clark.HealthSample
import com.aston4215.clark.link.Outbox
import java.time.Instant
import java.time.LocalDate
import java.time.ZoneId
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNotEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class SamplesTest {
    private val t0 = Instant.parse("2026-12-24T08:31:00Z")
    private val none = emptyList<HealthSample>() to emptyList<String>()

    private fun oxygen(id: String, at: Instant = t0) = sample("blood_oxygen", at, at, 97.0, id = id)!!

    @Test
    fun heartRateIsKeptInFiveMinuteBuckets() {
        val (a, b) = buckets(listOf(t0 to 60.0, t0.plusSeconds(60) to 80.0, t0.plusSeconds(300) to 100.0))
        assertEquals(listOf("2026-12-24T08:30:00Z", "2026-12-24T08:32:00Z"), listOf(a.start, a.end))
        assertEquals(listOf(70.0, 60.0, 80.0), listOf(a.value, a.low, a.high))
        assertEquals("2026-12-24T08:35:00Z", b.start)
        assertNotEquals(a.id, b.id)
    }

    @Test
    fun aReadingThatIsNoneSpoilsNoBucket() {
        val bad = listOf(0.0, -1.0, Double.NaN, Double.POSITIVE_INFINITY).map { t0 to it }
        assertEquals(60.0, buckets(bad + (t0 to 60.0)).single().value, 0.0)
        assertEquals(emptyList<HealthSample>(), buckets(bad))
    }

    /** The contract closes the whole link for one bad sample, and the queue would send it again for ever. */
    @Test
    fun whatBreaksTheContractIsNoSample() {
        assertNull(sample("sleep", t0, t0.minusSeconds(1), 1.0, id = "x"))
        for (v in listOf(Double.NaN, Double.NEGATIVE_INFINITY, -1.0, 1_000_001.0)) {
            assertNull(sample("steps", t0, t0, v, id = "x"))
            assertNull(sample("blood_pressure", t0, t0, 120.0, low = v, id = "x"))
        }
        assertNull(sample("steps", t0, t0, 1.0, id = "x".repeat(201)))
        assertNull(sample("steps", t0, Instant.MAX, 1.0, id = "x"))
        assertNull(sample("steps", Instant.MIN, t0, 1.0, id = "x"))
        // UTC with an offset, and no more digits than Python and Postgres keep
        assertEquals("2026-12-24T08:31:00.123Z", oxygen("x", t0.plusNanos(123_456_789)).start)
    }

    @Test
    fun aDaysStepsKeepOneIdWhateverTheZoneAndTheClockChange() {
        val seoul = ZoneId.of("Asia/Seoul")
        val york = ZoneId.of("America/New_York")
        val day = LocalDate.of(2026, 11, 1) // 25 hours in New York
        val a = steps(day, seoul, Instant.parse("2026-11-01T12:00:00Z"), 10.0)!!
        val b = steps(day, york, Instant.parse("2026-11-02T04:59:00Z"), 20.0)!!
        assertEquals("steps:2026-11-01", a.id)
        assertEquals(a.id, b.id)
        assertEquals("2026-10-31T15:00:00Z", a.start)
        assertEquals("2026-11-01T04:00:00Z", b.start)
        // a day is over at its own end, 25 hours after its start
        assertEquals("2026-11-02T05:00:00Z", steps(day, york, Instant.parse("2026-11-05T00:00:00Z"), 20.0)!!.end)
        assertNull("not begun yet", steps(day, york, Instant.parse("2026-11-01T03:00:00Z"), 1.0))
    }

    @Test
    fun onlyWhatChangedIsSent() {
        val unsent = Unsent()
        val (a, b) = buckets(listOf(t0 to 60.0, t0.plusSeconds(300) to 100.0))
        assertEquals(listOf(a, b) to emptyList<String>(), unsent.diff(listOf(a, b)))
        val more = a.copy(value = 61.0)
        assertEquals(listOf(more) to listOf(b.id), unsent.diff(listOf(more)))
        assertEquals(none, unsent.diff(listOf(more)))
    }

    @Test
    fun aDaysStepsWithALaterEndOnlyAreNotSentAgain() {
        val unsent = Unsent()
        val zone = ZoneId.of("Asia/Seoul")
        val day = LocalDate.of(2026, 12, 24)
        fun at(minutes: Long, count: Double) = listOf(steps(day, zone, t0.plusSeconds(minutes * 60), count)!!)
        unsent.diff(at(0, 500.0))
        assertEquals(none, unsent.diff(at(15, 500.0)))
        assertEquals(none, unsent.diff(at(30, 500.0)))
        assertEquals(at(45, 501.0) to emptyList<String>(), unsent.diff(at(45, 501.0)))
        // the zone changed: the day begins at another moment, under the same id
        val moved = listOf(steps(day, ZoneId.of("Asia/Shanghai"), t0.plusSeconds(2700), 501.0)!!)
        assertEquals(moved to emptyList<String>(), unsent.diff(moved))
    }

    @Test
    fun aKindThatWasNotReadIsNeitherChangedNorGone() {
        val unsent = Unsent()
        val rate = buckets(listOf(t0 to 60.0))
        unsent.diff(rate + oxygen("a"))
        assertEquals(none, unsent.diff(rate, read = setOf("heart_rate"))) // the right for blood oxygen went
        assertEquals(none, unsent.diff(emptyList(), read = emptySet()))
        assertEquals(none, unsent.diff(rate + oxygen("a")))
        assertEquals(emptyList<HealthSample>() to listOf("a"), unsent.diff(rate))
    }

    @Test
    fun whatSlidOutOfTheWindowIsNotGone() {
        val unsent = Unsent()
        unsent.diff(listOf(oxygen("old"), oxygen("new", t0.plusSeconds(600))))
        assertEquals(emptyList<HealthSample>() to listOf("new"), unsent.diff(emptyList(), from = t0.plusSeconds(300)))
        assertEquals(none, unsent.diff(emptyList()))
    }

    /** Health Connect finds a record by its start alone: one over midnight is not found from midnight on. */
    @Test
    fun theWindowMovingPastMidnightTakesNoBucketOfARecordAcrossIt() {
        val midnight = Instant.parse("2026-12-18T15:00:00Z")
        val record = (-10L until 30).map { midnight.plusSeconds(it * 60) to 60.0 }
        val find = { since: Instant -> listOf(record).filter { it.first().first >= since }.flatten() }
        val unsent = Unsent()
        val before = midnight.minusSeconds(86_400)
        assertEquals(8, unsent.diff(heartRate(before, find), from = before).first.size)
        val now = heartRate(midnight, find)
        assertEquals(listOf("2026-12-18T15:00:00Z", 6), listOf(now.first().start, now.size))
        assertEquals(none, unsent.diff(now, from = midnight))
    }

    @Test
    fun aForgottenKindIsNewAgain() {
        val unsent = Unsent()
        val all = buckets(listOf(t0 to 60.0)) + oxygen("a")
        unsent.diff(all)
        unsent.forget(setOf("blood_oxygen"))
        assertEquals(listOf(oxygen("a")) to emptyList<String>(), unsent.diff(all))
    }

    private fun Outbox.sentAfterConnect(): List<Any> {
        connected {}
        return takeUnsent()
    }

    @Test
    fun offlineHealthDataIsOneSetOfNewestSamplesAndMovesNothingElse() {
        val outbox = Outbox()
        outbox.send { EmergencyStop(it, true, "2026-12-24T08:00:00Z") }
        outbox.health(listOf(oxygen("a"), oxygen("b")))
        outbox.health(listOf(oxygen("a").copy(value = 98.0)))
        outbox.health(listOf(oxygen("c")), removed = listOf("b"))
        val (stop, gone, kept) = outbox.sentAfterConnect()
        assertTrue(stop is EmergencyStop)
        assertEquals(listOf("b"), (gone as Health).removed)
        assertEquals(listOf("a" to 98.0, "c" to 97.0), (kept as Health).samples.map { it.id to it.value })
        assertTrue(1 < gone.seq && gone.seq < kept.seq)
    }

    @Test
    fun aWeekOfflineKeepsTheNewestOnly() {
        val outbox = Outbox()
        repeat(50) { outbox.health(listOf(oxygen("$it", t0.plusSeconds(it * 300L))), most = 10) }
        assertEquals((40..49).map { "$it" }, outbox.sentAfterConnect().flatMap { (it as Health).samples }.map { it.id })
    }

    @Test
    fun messagesStayUnderTheContractsLimits() {
        val outbox = Outbox()
        outbox.health((1..450).map { oxygen("s$it") }, (1..1100).map { "r$it" })
        val all = outbox.sentAfterConnect().map { it as Health }
        assertTrue(all.all { it.samples.size <= 500 && it.removed.size <= 500 })
        assertEquals(450, all.sumOf { it.samples.size })
        assertEquals(1100, all.sumOf { it.removed.size })
    }

    @Test
    fun whatIsOnItsWayIsNotSentTwiceAndNothingIsSentForNothing() {
        val outbox = Outbox()
        outbox.connected {}
        outbox.health(listOf(oxygen("a")))
        assertEquals(1, outbox.takeUnsent().size)
        outbox.health(emptyList())
        outbox.health(listOf(oxygen("b")))
        assertEquals(listOf("b"), outbox.takeUnsent().flatMap { (it as Health).samples }.map { it.id })
    }

    private fun List<Any>.ids() = flatMap { (it as Health).samples }.map { it.id }

    @Test
    fun whatWentOutWithoutAnAnswerGoesAgainInTheMergedSet() {
        val outbox = Outbox()
        outbox.health(listOf(oxygen("a"), oxygen("b")))
        val first = outbox.sentAfterConnect().single() as Health
        outbox.disconnected() // no ack came
        outbox.health(listOf(oxygen("b").copy(value = 98.0), oxygen("c")))
        val again = outbox.sentAfterConnect().single() as Health
        assertEquals(listOf("a" to 97.0, "b" to 98.0, "c" to 97.0), again.samples.map { it.id to it.value })
        assertTrue("a number the server has not seen", again.seq > first.seq)
        outbox.ack(first.seq) // late: it is not the merged set's
        outbox.disconnected()
        assertEquals(listOf("a", "b", "c"), outbox.sentAfterConnect().ids())
        outbox.ack(again.seq)
        outbox.disconnected()
        assertEquals(emptyList<Any>(), outbox.sentAfterConnect())
    }

    @Test
    fun theMergedSetSurvivesARestart() {
        val dir = java.nio.file.Files.createTempDirectory("outbox").toFile()
        try {
            val file = java.io.File(dir, "outbox.json")
            val sent =
                Outbox(file).run {
                    health(listOf(oxygen("a")))
                    sentAfterConnect().single() as Health
                }
            val restarted = Outbox(file)
            restarted.health(listOf(oxygen("b")))
            val last =
                Outbox(file).run {
                    val all = sentAfterConnect()
                    assertEquals(listOf("a", "b"), all.ids())
                    assertTrue((all.last() as Health).seq > sent.seq)
                    ack((all.last() as Health).seq)
                    this
                }
            assertEquals(last.queue, Outbox(file).queue)
            assertEquals(emptyList<Any>(), Outbox(file).sentAfterConnect())
        } finally {
            dir.deleteRecursively()
        }
    }

    @Test
    fun aKindWhoseRightWentWaitsNoMore() {
        val outbox = Outbox()
        outbox.send { EmergencyStop(it, true, "2026-12-24T08:00:00Z") }
        outbox.health(buckets(listOf(t0 to 60.0)) + oxygen("a"))
        outbox.dropHealth(setOf("blood_oxygen"))
        assertEquals(
            listOf("heart_rate"),
            outbox.sentAfterConnect().filterIsInstance<Health>().flatMap { it.samples }.map { it.kind },
        )
        outbox.dropHealth(setOf("heart_rate", "blood_oxygen"))
        outbox.disconnected()
        assertEquals("an empty message is none", 1, outbox.sentAfterConnect().size)
    }

    @Test
    fun turnedOffNoHealthValueWaits() {
        val outbox = Outbox()
        outbox.send { EmergencyStop(it, true, "2026-12-24T08:00:00Z") }
        outbox.health(listOf(oxygen("a")))
        outbox.send { HealthResult(it, "r", 61.0, "2026-12-24T08:00:00Z", null) }
        outbox.send { HealthResult(it, "r", null, null, "Health is off.") }
        outbox.dropHealth()
        assertEquals(listOf(EmergencyStop::class, HealthResult::class), outbox.sentAfterConnect().map { it::class })
    }
}
