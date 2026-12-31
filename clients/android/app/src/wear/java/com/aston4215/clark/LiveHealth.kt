package com.aston4215.clark

import android.content.Context
import android.content.pm.PackageManager
import android.os.Handler
import android.os.Looper
import android.os.PowerManager
import android.os.SystemClock
import android.util.Log
import androidx.health.services.client.HealthServices
import androidx.health.services.client.MeasureCallback
import androidx.health.services.client.PassiveListenerService
import androidx.health.services.client.data.Availability
import androidx.health.services.client.data.DataPointContainer
import androidx.health.services.client.data.DataType
import androidx.health.services.client.data.DeltaDataType
import androidx.health.services.client.data.PassiveListenerConfig
import androidx.health.services.client.data.UserActivityInfo
import androidx.health.services.client.data.UserActivityState
import com.aston4215.clark.health.Unsent
import com.aston4215.clark.health.bucket
import com.aston4215.clark.health.buckets
import com.aston4215.clark.health.healthIfSignedIn
import com.aston4215.clark.health.sample
import com.aston4215.clark.health.steps
import com.aston4215.clark.link.Outbox
import com.aston4215.clark.link.signOuts
import com.aston4215.clark.link.signedIn
import java.time.Duration
import java.time.Instant
import java.time.ZoneId
import java.time.temporal.ChronoUnit
import java.util.TreeMap
import java.util.concurrent.CompletableFuture
import java.util.concurrent.Executors
import java.util.concurrent.TimeUnit
import java.util.concurrent.TimeoutException
import kotlin.concurrent.thread

/** What the watch's batches say that the server does not have yet. One thread. */
internal class Live {
    private val recent = TreeMap<Instant, Double>()
    private val counted = Unsent()
    private var last: Boolean? = null

    /**
     * The buckets these readings touched, whole: a bucket often comes in two batches. ponytail: a restart between the
     * two leaves the second part only; Health Connect's bucket replaces it later.
     */
    fun rate(points: List<Pair<Instant, Double>>): List<HealthSample> {
        val newest = points.maxOfOrNull { it.first } ?: return emptyList()
        recent.putAll(points)
        val touched = points.map { bucket(it.first) }.toSet()
        val out = buckets(recent.toList().filter { bucket(it.first) in touched })
        recent.keys.removeAll { Duration.between(it, newest).abs() > KEPT } // either side: the clock may have been set
        return out
    }

    /** Each day's largest count. A point's day is the one it was counted in, not the one it is handed over in. */
    fun steps(points: List<Pair<Instant, Long>>, zone: ZoneId): List<HealthSample> {
        val days =
            points
                .filter { it.second > 0 }
                .groupBy { (end, _) -> end.minusMillis(1).atZone(zone).toLocalDate() } // midnight itself ends a day
                .toSortedMap()
                .mapNotNull { (day, all) ->
                    all.maxBy { it.second }.let { (end, count) -> steps(day, zone, end, count.toDouble()) }
                }
        return if (days.isEmpty()) days else counted.diff(days).first
    }

    /** Null while nothing changed: from quiet to exercise is no waking. */
    fun asleep(asleep: Boolean, at: Instant): HealthSample? {
        if (last == asleep) return null
        last = asleep
        return sample("asleep", at, at, if (asleep) 1.0 else 0.0, id = "asleep:$at")
    }

    private companion object {
        val KEPT: Duration = Duration.ofHours(1)
    }
}

/** Why nothing is measured, for the asker; null when it may be. */
internal fun refusal(signed: Boolean, wanted: Boolean, allowed: Boolean): String? =
    when {
        !signed -> "The watch is signed out."
        !wanted -> "Health is turned off on the watch."
        !allowed -> "Clark may not read the heart rate on the watch."
        else -> null
    }

/** The answer to `health_measure`; with a [refusal] no reading is told. */
internal fun measured(seq: Int, request: String, refusal: String?, got: Result<Pair<Instant, Double>?>): HealthResult {
    val point = got.getOrNull().takeIf { refusal == null }
    val error =
        when {
            point != null -> null
            refusal != null -> refusal
            got.isFailure -> "The watch could not start measuring."
            else -> "No reading. Is the watch snug on the wrist?"
        }
    return HealthResult(seq, request, point?.second, point?.first?.truncatedTo(ChronoUnit.MILLIS)?.toString(), error)
}

/**
 * Heart rate in batches, the day's steps, and asleep or awake. The watch's sensor hub collects them, so the app sleeps
 * until Health Services hands a batch over. No value or count of values is ever logged.
 */
class LiveHealth : PassiveListenerService() {
    override fun onNewDataPointsReceived(dataPoints: DataPointContainer) {
        val boot = boot()
        val rate = dataPoints.getData(DataType.HEART_RATE_BPM).map { it.getTimeInstant(boot) to it.value }
        val steps = dataPoints.getData(DataType.STEPS_DAILY).map { it.getEndInstant(boot) to it.value }
        queue(applicationContext) { it.rate(rate) + it.steps(steps, ZoneId.systemDefault()) }
    }

    override fun onUserActivityInfoReceived(info: UserActivityInfo) {
        val asleep =
            when (info.userActivityState) {
                UserActivityState.USER_ACTIVITY_ASLEEP -> true
                UserActivityState.USER_ACTIVITY_PASSIVE,
                UserActivityState.USER_ACTIVITY_EXERCISE -> false
                else -> return
            }
        val at = info.stateChangeTime
        queue(applicationContext) { listOfNotNull(it.asleep(asleep, at)) }
    }

    override fun onPermissionLost() {
        val app = applicationContext
        work { applied = null }
        apply(app)
    }

    companion object {
        private const val TAG = "clark.health"
        private const val HEART_RATE = "android.permission.health.READ_HEART_RATE"
        private const val MEASURE_MS = 25_000L // under the server's 30 s
        private const val AGAIN_MS = 15 * 60_000L
        private const val MOST = 900 // samples kept without a link: three days of heart rate

        // One thread for all of it: after `apply` has stopped the listening, no batch before it is still to be queued.
        private val worker = Executors.newSingleThreadExecutor { r ->
            Thread(r, "clark-health").apply { isDaemon = true }
        }
        private var live = Live() // `worker` only, as `applied`
        private var applied: Set<DataType<*, *>>? = null // what Health Services was asked for; null: not known

        private fun work(block: () -> Unit) = worker.execute {
            runCatching(block).onFailure { Log.w(TAG, "health data was not handled: ${it::class.simpleName}") }
        }

        private fun boot(): Instant = Instant.ofEpochMilli(System.currentTimeMillis() - SystemClock.elapsedRealtime())

        private fun Context.has(right: String) = checkSelfPermission(right) == PackageManager.PERMISSION_GRANTED

        private fun wanted(context: Context) = Watch.prefs(context).getBoolean(Watch.HEALTH, true)

        /** The owner's switch is on and the heart rate may be read. */
        fun on(context: Context) = wanted(context) && context.has(HEART_RATE)

        private fun queue(app: Context, samples: (Live) -> List<HealthSample>) = work {
            if (on(app)) Outbox.open(app).healthIfSignedIn(app, samples(live), most = MOST)
        }

        /** Only what may be read: Health Services refuses the whole request for one right that is missing. */
        private fun types(app: Context): Set<DataType<*, *>> =
            setOfNotNull(
                DataType.HEART_RATE_BPM.takeIf { app.has("android.permission.health.READ_HEALTH_DATA_IN_BACKGROUND") },
                DataType.STEPS_DAILY.takeIf { app.has(android.Manifest.permission.ACTIVITY_RECOGNITION) },
            )

        /**
         * Listens, or stops, as the switch, the rights and the session say now: at the link's start and end, when the
         * switch changes, and when the app is opened. Stopped, no value waits in the outbox either.
         */
        fun apply(context: Context) {
            val app = context.applicationContext
            work {
                val listen = on(app) && app.signedIn()
                if (!listen) {
                    live = Live()
                    Outbox.open(app).dropHealth()
                }
                val want = if (listen) types(app) else emptySet()
                if (want == applied) return@work
                val client = HealthServices.getClient(app).passiveMonitoringClient
                val done =
                    if (want.isEmpty()) client.clearPassiveListenerServiceAsync()
                    else
                        client.setPassiveListenerServiceAsync(
                            LiveHealth::class.java,
                            PassiveListenerConfig.builder()
                                .setDataTypes(want)
                                .setShouldUserActivityInfoBeRequested(DataType.STEPS_DAILY in want)
                                .build(),
                        ) // the same right as the steps
                applied = want // only now: a call that threw is made again at the next `apply`
                done.addListener(
                    {
                        runCatching { done.get() }
                            .onFailure { // busy after a boot, or a right that went meanwhile
                                Log.w(
                                    TAG,
                                    "Health Services did not take the request: ${(it.cause ?: it)::class.simpleName}",
                                )
                                applied = null
                                Handler(Looper.getMainLooper()).postDelayed({ apply(app) }, AGAIN_MS)
                            }
                    },
                    worker,
                )
            }
        }

        private fun refusal(app: Context, since: Int) = refusal(signOuts == since, wanted(app), app.has(HEART_RATE))

        /**
         * One reading now, for `health_measure`; always answered. A reading that ends after a sign-out is not told, not
         * even once somebody has signed in again: the last look and the queueing are one step under the outbox's lock,
         * and a sign-out counts before it drops what waits.
         */
        fun measure(context: Context, request: String, outbox: Outbox) =
            thread(name = "clark-measure") {
                val app = context.applicationContext
                val since = signOuts
                val got =
                    if (app.signedIn() && refusal(app, since) == null) runCatching { reading(app, since) }
                    else Result.success(null)
                got.onFailure { Log.w(TAG, "the heart rate was not measured: ${it::class.simpleName}") }
                work { // where the switch and the sign-out stop the listening and drop what waits
                    val signed = app.signedIn()
                    outbox.send { seq ->
                        measured(seq, request, if (signed) refusal(app, since) else refusal(false, true, true), got)
                    }
                }
            }

        /** The first reading taken from now on; null when none comes in MEASURE_MS, or once it is refused. */
        private fun reading(context: Context, since: Int): Pair<Instant, Double>? {
            val client = HealthServices.getClient(context).measureClient
            val asked = Instant.now()
            val got = CompletableFuture<Pair<Instant, Double>>()
            val callback =
                object : MeasureCallback {
                    override fun onRegistrationFailed(throwable: Throwable) {
                        got.completeExceptionally(throwable)
                    }

                    override fun onAvailabilityChanged(dataType: DeltaDataType<*, *>, availability: Availability) {}

                    override fun onDataReceived(data: DataPointContainer) {
                        val boot = boot()
                        data
                            .getData(DataType.HEART_RATE_BPM)
                            .map { it.getTimeInstant(boot) to it.value }
                            .lastOrNull { (at, bpm) ->
                                at >= asked && sample("heart_rate", at, at, bpm, id = "") != null && bpm > 0
                            }
                            ?.let(got::complete)
                    }
                }
            // The screen is dark as a rule: without this the watch sleeps before the sensor has settled.
            val awake =
                context
                    .getSystemService(PowerManager::class.java)
                    .newWakeLock(PowerManager.PARTIAL_WAKE_LOCK, "clark:measure")
            awake.acquire(MEASURE_MS + 5_000)
            try {
                client.registerMeasureCallback(DataType.HEART_RATE_BPM, callback)
                val end = SystemClock.elapsedRealtime() + MEASURE_MS
                while (SystemClock.elapsedRealtime() < end && refusal(context, since) == null) {
                    try {
                        return got.get(500, TimeUnit.MILLISECONDS)
                    } catch (_: TimeoutException) {} // looks at the switch and the session again
                }
                return null
            } finally {
                runCatching { client.unregisterMeasureCallbackAsync(DataType.HEART_RATE_BPM, callback) }
                if (awake.isHeld) awake.release()
            }
        }
    }
}
