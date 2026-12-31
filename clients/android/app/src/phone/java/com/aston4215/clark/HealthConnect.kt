package com.aston4215.clark

import android.content.Context
import android.content.pm.PackageManager
import android.util.Log
import androidx.health.connect.client.HealthConnectClient
import androidx.health.connect.client.permission.HealthPermission
import androidx.health.connect.client.records.BloodPressureRecord
import androidx.health.connect.client.records.HeartRateRecord
import androidx.health.connect.client.records.OxygenSaturationRecord
import androidx.health.connect.client.records.Record
import androidx.health.connect.client.records.SleepSessionRecord
import androidx.health.connect.client.records.StepsRecord
import androidx.health.connect.client.request.AggregateGroupByPeriodRequest
import androidx.health.connect.client.request.ReadRecordsRequest
import androidx.health.connect.client.time.TimeRangeFilter
import com.aston4215.clark.health.Unsent
import com.aston4215.clark.health.healthIfSignedIn
import com.aston4215.clark.health.heartRate
import com.aston4215.clark.health.sample
import com.aston4215.clark.health.steps
import com.aston4215.clark.link.Outbox
import java.time.Duration
import java.time.Instant
import java.time.LocalDate
import java.time.Period
import java.time.ZoneId
import kotlin.reflect.KClass
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch

/**
 * Samsung Health's numbers from Health Connect: the last DAYS are read every EVERY_MS while the link service runs and
 * the link is up, and only what changed is sent. Without a link nothing is read and nothing waits: the window is read
 * again after it. No value, id or count of values is ever logged.
 */
object HealthConnect {
    private val kinds =
        mapOf(
            "heart_rate" to HeartRateRecord::class,
            "blood_oxygen" to OxygenSaturationRecord::class,
            "blood_pressure" to BloodPressureRecord::class,
            "steps" to StepsRecord::class,
            "sleep" to SleepSessionRecord::class,
        )
    private const val DAYS = 7L // a sync later than this is missed
    private const val EVERY_MS = 15 * 60_000L
    private const val LOOK_MS = 30_000L // for the link or the rights to come
    private const val PAGE = 5000 // the most Health Connect gives at once: fewer calls of its quota
    private var job: Job? = null

    private fun Context.has(right: String) = checkSelfPermission(right) == PackageManager.PERMISSION_GRANTED

    /**
     * This kind can be read whatever is on the screen. Without the background right Health Connect may refuse, or
     * answer with only what Clark itself wrote: nothing, which would look as if all were deleted.
     */
    private fun Context.may(kind: String) =
        has(HealthPermission.PERMISSION_READ_HEALTH_DATA_IN_BACKGROUND) &&
            has(HealthPermission.getReadPermission(kinds.getValue(kind)))

    fun granted(context: Context) = kinds.keys.any { context.may(it) }

    fun start(context: Context, outbox: Outbox) {
        job?.cancel()
        job =
            CoroutineScope(Dispatchers.IO).launch {
                val unsent = Unsent()
                while (true) {
                    val lost = kinds.keys.filterNot { context.may(it) }.toSet()
                    if (lost.isNotEmpty()) { // taken away: nothing read of them before goes out any more
                        outbox.dropHealth(lost)
                        unsent.forget(lost)
                    }
                    if (lost.size == kinds.size || !outbox.connected) {
                        delay(LOOK_MS)
                        continue
                    }
                    try {
                        sync(context, HealthConnectClient.getOrCreate(context), outbox, unsent)
                    } catch (e: CancellationException) {
                        throw e
                    } catch (e: Exception) {
                        failed("Health Connect", e)
                    }
                    delay(EVERY_MS)
                }
            }
    }

    fun stop() {
        job?.cancel()
        job = null
    }

    private fun failed(what: String, e: Exception) = Log.w("clark.health", "$what was not read: ${e::class.simpleName}")

    private suspend fun sync(context: Context, client: HealthConnectClient, outbox: Outbox, unsent: Unsent) {
        val zone = ZoneId.systemDefault()
        val now = Instant.now()
        val today = now.atZone(zone).toLocalDate()
        val first = today.minusDays(DAYS - 1)
        val from = first.atStartOfDay(zone).toInstant()
        val all = mutableListOf<HealthSample>()
        val read = mutableSetOf<String>()

        /** A kind counts as read only when every page came and its right stood to the end. */
        suspend fun kind(name: String, samples: suspend () -> List<HealthSample?>) {
            if (!context.may(name)) return
            try {
                val got = samples().filterNotNull()
                if (!context.may(name)) return
                all += got
                read += name
            } catch (e: CancellationException) {
                throw e
            } catch (
                e: Exception) { // the right went, the quota is spent (IllegalStateException), or the service is busy
                failed(name, e)
            }
        }
        kind("heart_rate") {
            heartRate(from) { since ->
                client.all(HeartRateRecord::class, since).flatMap { r ->
                    r.samples.map { it.time to it.beatsPerMinute.toDouble() }
                }
            }
        }
        kind("blood_oxygen") {
            client.all(OxygenSaturationRecord::class, from).map {
                sample("blood_oxygen", it.time, it.time, it.percentage.value, id = it.metadata.id)
            }
        }
        kind("blood_pressure") {
            client.all(BloodPressureRecord::class, from).map {
                sample(
                    "blood_pressure",
                    it.time,
                    it.time,
                    it.systolic.inMillimetersOfMercury,
                    it.diastolic.inMillimetersOfMercury,
                    id = it.metadata.id,
                )
            }
        }
        kind("sleep") {
            client.all(SleepSessionRecord::class, from).map {
                sample(
                    "sleep",
                    it.startTime,
                    it.endTime,
                    Duration.between(it.startTime, it.endTime).toMinutes().toDouble(),
                    id = it.metadata.id,
                )
            }
        }
        kind("steps") { client.days(first, today).map { (day, count) -> steps(day, zone, now, count.toDouble()) } }

        if (!outbox.connected || !granted(context)) return // the link went meanwhile: the next read says the same
        val (changed, gone) = unsent.diff(all, read, from)
        outbox.healthIfSignedIn(context, changed, gone)
    }

    /**
     * The records that begin at or after [from]. Every page, or an exception: a part would look as if the rest were
     * deleted.
     */
    private suspend fun <T : Record> HealthConnectClient.all(type: KClass<T>, from: Instant): List<T> = buildList {
        var page: String? = null
        do {
            val answer =
                readRecords(ReadRecordsRequest(type, TimeRangeFilter.after(from), pageSize = PAGE, pageToken = page))
            addAll(answer.records)
            page = answer.pageToken
        } while (!page.isNullOrEmpty()) // the last one can be "" as well as null
    }

    /**
     * Each day's total as Samsung Health shows it: what two sources counted together is counted once. By local days, of
     * 23 to 25 hours.
     */
    private suspend fun HealthConnectClient.days(first: LocalDate, last: LocalDate): List<Pair<LocalDate, Long>> =
        aggregateGroupByPeriod(
                AggregateGroupByPeriodRequest(
                    setOf(StepsRecord.COUNT_TOTAL),
                    TimeRangeFilter.between(first.atStartOfDay(), last.plusDays(1).atStartOfDay()),
                    Period.ofDays(1),
                )
            )
            .mapNotNull { day -> day.result[StepsRecord.COUNT_TOTAL]?.let { day.startTime.toLocalDate() to it } }
}
