package com.aston4215.clark.health

import android.content.Context
import com.aston4215.clark.Health
import com.aston4215.clark.HealthSample
import com.aston4215.clark.link.Outbox
import com.aston4215.clark.link.signOuts
import com.aston4215.clark.link.signedIn
import java.time.Instant
import java.time.LocalDate
import java.time.ZoneId
import java.time.temporal.ChronoUnit

private const val BUCKET = 300L
private val LATEST = Instant.parse("9999-01-01T00:00:00Z") // a later year is no date for the server

/**
 * One value as the contract takes it, or null: the server closes the whole link for a message that breaks it, and the
 * outbox would send that message again at every connect.
 */
fun sample(
    kind: String,
    start: Instant,
    end: Instant,
    value: Double,
    low: Double? = null,
    high: Double? = null,
    id: String,
): HealthSample? {
    if (start < Instant.EPOCH || end < start || end > LATEST || id.length > 200) return null
    if (listOfNotNull(value, low, high).any { it !in 0.0..1_000_000.0 }) return null // NaN is in no range
    fun at(t: Instant) = t.truncatedTo(ChronoUnit.MILLIS).toString()
    return HealthSample(kind, at(start), at(end), value, low, high, id)
}

/** The start of the 5 minutes [at] is in, in seconds. */
fun bucket(at: Instant): Long = at.epochSecond.floorDiv(BUCKET) * BUCKET

/** Heart rate as 5-minute buckets, the same on both devices, so that one minute never counts twice on the server. */
fun buckets(points: List<Pair<Instant, Double>>): List<HealthSample> =
    points
        .filter { it.second.isFinite() && it.second > 0 } // 0: the sensor had no contact
        .groupBy { bucket(it.first) }
        .toSortedMap()
        .mapNotNull { (start, all) ->
            val values = all.map { it.second }
            sample(
                "heart_rate",
                Instant.ofEpochSecond(start),
                all.maxOf { it.first },
                values.average(),
                values.min(),
                values.max(),
                "hr:$start",
            )
        }

/**
 * Heart rate from [from] on. [read] gives the readings of the records that BEGIN at or after a moment, as Health
 * Connect finds them: one that began before [from] and reaches past it would be missed, and its buckets look deleted.
 * ponytail: a day earlier; a record longer than a day would still be missed.
 */
inline fun heartRate(from: Instant, read: (since: Instant) -> List<Pair<Instant, Double>>): List<HealthSample> =
    buckets(read(from.minus(1, ChronoUnit.DAYS)).filter { it.first >= from })

/**
 * A day's count up to [until]. Named by the date, not by the moment it begins at: a day keeps its id when the time zone
 * changes, and one of 23 or 25 hours ends at its own midnight. Null for a day that has not begun. ponytail: the server
 * joins the two devices' rows by their start; after a change of zone a day that only one of them has moved is listed
 * twice there. Join steps by their date if that matters.
 */
fun steps(day: LocalDate, zone: ZoneId, until: Instant, count: Double): HealthSample? =
    sample(
        "steps",
        day.atStartOfDay(zone).toInstant(),
        minOf(until, day.plusDays(1).atStartOfDay(zone).toInstant()),
        count,
        id = "steps:$day",
    )

/**
 * What the server does not have yet of a window that is read again and again. In memory: after a restart the window
 * goes once more, and the server only replaces its rows. ponytail: a record deleted while the app was not running stays
 * on the server until "Delete all health data".
 */
class Unsent {
    private var sent = emptyMap<String, HealthSample>()

    /**
     * What changed in [now], and the ids that are gone. Only the kinds in [read] (null: all) were read this time: of
     * the others nothing is known, so nothing is gone. Nor is what began before [from]: the window moved on past it.
     */
    fun diff(
        now: List<HealthSample>,
        read: Set<String>? = null,
        from: Instant = Instant.EPOCH,
    ): Pair<List<HealthSample>, List<String>> {
        // The end of a day's steps moves with every read: the same count is not new.
        val next = now.associate { s ->
            s.id to (sent[s.id]?.takeIf { s.kind == "steps" && it.copy(end = s.end) == s } ?: s)
        }
        val (known, unread) = sent.values.partition { read == null || it.kind in read }
        val gone = known.filter { it.id !in next && Instant.parse(it.start) >= from }.map { it.id }
        val changed = next.values.filter { sent[it.id] != it }
        sent = unread.associateBy { it.id } + next
        return changed to gone
    }

    /** These kinds count as never sent: what waited of them was dropped. */
    fun forget(kinds: Set<String>) {
        sent = sent.filterValues { it.kind !in kinds }
    }
}

/**
 * Queues for the session there is now, or not at all. A sign-out at the same moment counts first and drops what waits
 * after that: either it sees these samples, or this sees its count.
 */
fun Outbox.healthIfSignedIn(
    context: Context,
    samples: List<HealthSample>,
    removed: List<String> = emptyList(),
    most: Int = Int.MAX_VALUE,
) {
    val before = signOuts
    if (!context.signedIn()) return
    health(samples, removed, most)
    if (signOuts != before) dropHealth()
}

/**
 * The messages [old] and what came after them as the fewest that say the same: each id once, with its newest value, and
 * only the [most] newest samples. The server deletes a message's `removed` before it stores its samples, so the ids
 * gone go first. The numbers are the outbox's to give.
 */
internal fun merged(
    old: List<Health>,
    samples: List<HealthSample>,
    removed: List<String>,
    most: Int,
): List<Pair<List<HealthSample>, List<String>>> {
    val kept = LinkedHashMap<String, HealthSample>()
    val gone = LinkedHashSet<String>()
    for (h in old + Health(0, samples, removed)) {
        h.removed.forEach {
            kept -= it
            gone += it
        }
        h.samples.forEach { kept[it.id] = it }
    }
    val newest =
        if (kept.size <= most) kept.values.toList() else kept.values.sortedBy { Instant.parse(it.end) }.takeLast(most)
    return gone.chunked(500) { emptyList<HealthSample>() to it.toList() } +
        newest.chunked(200) { it.toList() to emptyList() }
}
