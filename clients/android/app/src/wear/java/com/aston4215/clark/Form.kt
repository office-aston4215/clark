package com.aston4215.clark

import android.app.Activity
import android.app.AppOpsManager
import android.app.KeyguardManager
import android.content.Context
import android.content.Intent
import android.hardware.Sensor
import android.hardware.SensorEvent
import android.hardware.SensorEventListener
import android.hardware.SensorManager
import android.os.SystemClock
import android.provider.Settings
import android.util.Log
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.produceState
import com.aston4215.clark.control.ControlService
import com.aston4215.clark.link.LinkService
import com.aston4215.clark.link.Outbox
import com.aston4215.clark.notify.clarkRings
import com.aston4215.clark.ui.callClock
import com.aston4215.clark.voice.CLARK_RINGS
import com.aston4215.clark.voice.CallService
import com.aston4215.clark.voice.CallShown
import com.aston4215.clark.voice.TalkNow
import com.aston4215.clark.voice.Talking
import com.google.android.gms.wearable.Wearable
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.MainScope
import kotlinx.coroutines.cancel
import kotlinx.coroutines.channels.awaitClose
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.callbackFlow
import kotlinx.coroutines.flow.combine
import kotlinx.coroutines.flow.distinctUntilChanged
import kotlinx.coroutines.launch

/** What the watch does its own way; `src/phone` has the phone's. The shared code asks here and nowhere else. */
object Form {
    const val PLATFORM = "wear"
    const val WATCH = true
    val app: Class<out Activity> = TalkActivity::class.java

    /** The watch rings by itself: it has no headset, car or second watch to ring on. */
    val telecomRings: Boolean
        get() = false

    /** Health data may be read: the hello's `health`. */
    fun health(context: Context): Boolean = LiveHealth.on(context)

    /** Asks for a talk on this device: opening the app is opening a talk. */
    fun talk(context: Context, about: About?) {
        pending = about?.let { it to SystemClock.elapsedRealtime() }
        context.startActivity(Intent(context, TalkActivity::class.java).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK))
    }

    /**
     * What the talk now opening is about, and since when. Never an extra: any app can start the exported `TalkActivity`
     * with its own.
     */
    @Volatile internal var pending: Pair<About, Long>? = null

    /**
     * `TalkActivity`, once per opening: a later one is not about the same alarm or call. One whose own opening never
     * came is forgotten after ABOUT_MS, or a later Knock knock would tell Core that the owner confirmed an old alarm.
     */
    fun takeAbout(now: Long = SystemClock.elapsedRealtime()): About? = about(now).also { pending = null }

    private fun about(now: Long) = pending?.takeIf { (_, since) -> now - since < ABOUT_MS }?.first

    /**
     * Whether the owner opens the app now, and not [clark] by a tap of its own: only the owner opens the microphone. An
     * alarm bars Clark until it is read (`barred`), so its Confirm is the owner's, however soon after Clark's last act.
     */
    internal fun ownerOpens(
        clark: Boolean = ControlService.opens(),
        now: Long = SystemClock.elapsedRealtime(),
    ): Boolean = !clark || about(now)?.kind == "critical"

    /** The talk screen while it is drawn on a lit watch and shows the talk (not the health text), or none. */
    internal val screen = MutableStateFlow<Activity?>(null)

    /** Something shows the owner that the microphone is open; without it none opens. */
    val seen: Boolean
        get() = screen.value != null || CallService.shown.value != null

    @Volatile private var network: TalkNetwork? = null

    /** The process's one: it binds the whole process. */
    @Synchronized
    fun network(context: Context): TalkNetwork =
        network ?: TalkNetwork(context.applicationContext).also { network = it }

    private var scope: CoroutineScope? = null // main thread only

    /**
     * The link service runs, from its `onCreate` to its `onDestroy`. While it does, no microphone stays open unseen,
     * and the watch's own network is held for a ring, a call or a talk only (`TalkActivity` asks for it before its talk
     * opens).
     */
    fun started(context: Context, outbox: Outbox) {
        LiveHealth.apply(context)
        wear(context, outbox)
        val network = network(context)
        scope =
            MainScope().apply {
                launch {
                    combine(TalkNow.state, CallService.shown, screen, ::Triple).collect { (talk, call, screen) ->
                        when {
                            unseen(talk, call?.id, screen != null) -> TalkNow.end()
                            // Heard elsewhere and not on view. On view it may come back, and End or Hang up needs the
                            // link to hold.
                            talk?.movedTo != null && screen == null && call == null -> network.release()
                            talk != null || call != null -> network.want()
                            screen == null -> network.release()
                        }
                    }
                }
                launch {
                    combine(LinkService.linkState, mayDraw(context.applicationContext)) { link, draws ->
                            link == R.string.connected && draws
                        }
                        .distinctUntilChanged()
                        .collect { rings(context, it) }
                }
            }
    }

    /** Whether the app may open its call screen by itself, now and at every change. */
    private fun mayDraw(context: Context) = callbackFlow {
        val ops = context.getSystemService(AppOpsManager::class.java)
        val changed = AppOpsManager.OnOpChangedListener { _, _ -> trySend(Settings.canDrawOverlays(context)) }
        ops.startWatchingMode(AppOpsManager.OPSTR_SYSTEM_ALERT_WINDOW, context.packageName, changed)
        send(Settings.canDrawOverlays(context))
        awaitClose { ops.stopWatchingMode(changed) }
    }

    /**
     * Tells the phone whether this watch rings by itself now (`WatchNear`): it then keeps its own call off Bluetooth.
     * Told at each start too: a process that was killed may have left it standing.
     */
    private fun rings(context: Context, on: Boolean) {
        val client = Wearable.getCapabilityClient(context.applicationContext)
        // Adding one that stands, or removing one that does not, fails too, and is as wanted.
        (if (on) client.addLocalCapability(CLARK_RINGS) else client.removeLocalCapability(CLARK_RINGS))
            .addOnFailureListener { Log.i("clark.call", "$CLARK_RINGS $on: ${it.message}") }
    }

    fun stopped(context: Context) {
        LiveHealth.apply(context) // signed out: it stops listening
        wrist?.let { context.getSystemService(SensorManager::class.java).unregisterListener(it) }
        wrist = null
        worn = null
        rings(context, false)
        scope?.cancel()
        scope = null
        network?.release()
    }

    private var wrist: SensorEventListener? = null // main thread only
    @Volatile internal var worn: Boolean? = null // the sensor's last word; null: none since the link service started

    /**
     * The sensor's word. Off the wrist the watch is not Clark's to use, at once and not at the next step (Ruling G).
     */
    internal fun wrist(on: Boolean, outbox: Outbox) {
        worn = on
        if (!on) LinkService.takeBack?.invoke(false)
        outbox.update(State(worn = on))
    }

    /** Why Clark may not use the watch now (`Control`); null: it may. */
    fun barred(context: Context, running: Boolean): String? =
        barred(
            worn,
            context.getSystemService(KeyguardManager::class.java).isKeyguardLocked,
            rings = clarkRings(context),
        )

    /**
     * Whether the watch is worn, from the sensor's first word on: until then it is unknown, not false. No health data,
     * so the Health switch leaves it: where the owner is and Device Use need it too.
     */
    private fun wear(context: Context, outbox: Outbox) {
        val sensors = context.getSystemService(SensorManager::class.java)
        val listener =
            object : SensorEventListener {
                override fun onSensorChanged(event: SensorEvent) = wrist(event.values[0] > 0f, outbox)

                override fun onAccuracyChanged(sensor: Sensor, accuracy: Int) {}
            }
        val heard =
            sensors.getDefaultSensor(Sensor.TYPE_LOW_LATENCY_OFFBODY_DETECT)?.let {
                sensors.registerListener(listener, it, SensorManager.SENSOR_DELAY_NORMAL)
            } ?: false
        if (heard) wrist = listener else Log.w("clark.health", "the wrist sensor is not there: worn stays unknown")
    }

    fun measure(context: Context, request: String, outbox: Outbox) = LiveHealth.measure(context, request, outbox)

    /** The permissions page is the phone's. */
    @Composable fun PermsExtra(activity: Activity, tick: Int) {}

    /** No "Decline and write": nothing is typed on the watch. */
    @Composable
    fun Incoming(sub: String?, onAnswer: () -> Unit, onDecline: () -> Unit, onMessage: () -> Unit) =
        IncomingPage(sub, onAnswer, onDecline)

    /** `talk`: this call's own; `act` takes `CallService`'s actions. */
    @Composable
    fun InCall(call: CallShown, talk: Talking?, act: (String) -> Unit) {
        val now by
            produceState(System.currentTimeMillis()) {
                while (true) {
                    delay(1000)
                    value = System.currentTimeMillis()
                }
            }
        TalkPage(talk, { act(CallService.HANGUP) }, call = true, clock = call.since?.let { callClock(now - it) })
    }

    /** `meta` (the time) has no room here. */
    @Composable
    fun Critical(title: String, body: String?, meta: String, onConfirm: () -> Unit, onDismiss: () -> Unit) =
        CriticalPage(title, body, onConfirm, onDismiss)

    private const val ABOUT_MS = 10_000L
}
