package com.aston4215.clark.voice

import android.annotation.SuppressLint
import android.app.KeyguardManager
import android.app.Notification
import android.app.NotificationManager
import android.app.PendingIntent
import android.app.Person
import android.app.Service
import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.content.IntentFilter
import android.content.pm.ServiceInfo
import android.graphics.drawable.Icon
import android.media.AudioAttributes
import android.media.AudioManager
import android.media.Ringtone
import android.media.RingtoneManager
import android.net.Uri
import android.os.Bundle
import android.os.Handler
import android.os.Looper
import android.telecom.DisconnectCause
import android.telecom.TelecomManager
import android.util.Log
import android.widget.Toast
import androidx.activity.ComponentActivity
import androidx.activity.compose.setContent
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.core.telecom.CallAttributesCompat
import androidx.core.telecom.CallControlScope
import androidx.core.telecom.CallEndpointCompat
import androidx.core.telecom.CallsManager
import com.aston4215.clark.Call
import com.aston4215.clark.CallAnswer
import com.aston4215.clark.CallDecline
import com.aston4215.clark.CallHangup
import com.aston4215.clark.DeviceMessage
import com.aston4215.clark.Form
import com.aston4215.clark.R
import com.aston4215.clark.Reports
import com.aston4215.clark.link.Outbox
import com.aston4215.clark.notify.Buzz
import com.aston4215.clark.notify.Channels
import com.aston4215.clark.notify.Ids
import com.aston4215.clark.notify.Notifications
import com.aston4215.clark.notify.SCREEN_WAIT_MS
import com.aston4215.clark.notify.clarkBuilder
import com.aston4215.clark.notify.inView
import com.aston4215.clark.notify.leftScreen
import com.aston4215.clark.notify.openOverHeadsUp
import com.aston4215.clark.notify.opensItself
import com.aston4215.clark.notify.reportsCount
import com.aston4215.clark.state.isWatch
import com.aston4215.clark.ui.ClarkTheme
import com.aston4215.clark.ui.darkEdgeToEdge
import java.time.Instant
import kotlin.coroutines.cancellation.CancellationException
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.job
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import kotlinx.coroutines.withTimeoutOrNull

/**
 * A ringing or answered call on the phone: a self-managed Telecom call (Core-Telecom), so a headset's button, a car or
 * a watch answers and hangs up, in a foreground service of type `phoneCall`. While the watch's Clark app rings by
 * itself, Telecom gets the call only once it is answered (`telecomStep`). What to ring is `callPlan`'s; the
 * conversation itself is the link service's usual talk (`PhoneVoice`, its microphone and player), which tells this
 * service when a call's talk opens and ends. Call messages go on the live link only (`Outbox.sendVoice`), never the
 * queue: a stale answer must not arrive late. Everything here runs on the main thread.
 */
class CallService : Service() {
    private val calls by lazy { CallsManager(this).apply { registerAppWithTelecom(CallsManager.CAPABILITY_BASELINE) } }
    @Volatile private var id: String? = null // the call held here, ringing or answered
    @Volatile private var answered = false
    private var answeredAt = 0L // when its talk opened (wall clock ms), the in-call screen's timer
    private var talking = false
    private var control: CallControlScope? = null // the Telecom call, once it was added
    private var job: Job? = null
    private var endpoint: CallEndpointCompat? = null
    private var endpoints: List<CallEndpointCompat> = emptyList()
    private val timers = Any() // the ring and connect timeouts' token
    private val sends = Any() // the retried call messages' token
    private var lastStart = 0
    private var bell: Ringtone? = null
    /**
     * The ring screen is up, or was just opened: the ringing notification goes on the quiet channel, so no heads-up
     * covers the screen.
     */
    private var screenUp = false

    /** The call ringing here, not answered yet: `callPlan`'s `active`. */
    private val ringing
        get() = id.takeIf { !answered }

    override fun onBind(intent: Intent?) = null

    override fun onCreate() {
        super.onCreate()
        current = this
        if (Form.WATCH)
            registerReceiver(
                quiet,
                IntentFilter(NotificationManager.ACTION_INTERRUPTION_FILTER_CHANGED),
                RECEIVER_NOT_EXPORTED,
            )
    }

    /** Do Not Disturb came on or went during a ring: `Buzz`, an alarm to Android, does not follow it by itself. */
    private val quiet =
        object : BroadcastReceiver() {
            override fun onReceive(context: Context, intent: Intent) {
                ringOff()
                if (ringing != null) ringOn()
            }
        }

    override fun onDestroy() {
        if (id != null) { // stopped by the system with a call held: it ends with the service
            if (talking) dropTalk()
            end(null, DisconnectCause.LOCAL)
        }
        if (current === this) current = null
        if (Form.WATCH) unregisterReceiver(quiet)
        super.onDestroy()
    }

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        lastStart = startId
        val callId = intent?.getStringExtra(ID)
        when (intent?.action) {
            RING -> ring(callId!!, Instant.parse(intent.getStringExtra(UNTIL)))
            ANSWER ->
                if (callId == ringing) {
                    answer(tapped = true)
                    answerTelecom()
                }
            DECLINE -> if (callId == ringing) end(CallDecline(callId!!), DisconnectCause.REJECTED)
            // Its talk is still open, and maybe its ring was still on its way when it opened.
            TALK ->
                if (callId == talkOpen) {
                    if (id != null && id != callId) end(null, DisconnectCause.LOCAL)
                    id = callId
                    if (!talking) talk(callId!!)
                }
            HANGUP -> if (callId == id) end(CallHangup(callId!!), DisconnectCause.LOCAL)
            SPEAKER -> if (talking) route(speaker = endpoint?.type != CallEndpointCompat.TYPE_SPEAKER)
            BLUETOOTH -> if (talking) bluetooth()
        }
        if (intent?.action == RING && callId == ringing && !CallActivity.inView()) {
            screenUp = opensItself()
            if (screenUp)
                main.postDelayed(
                    { if (callId == ringing && !CallActivity.inView()) screen(false) },
                    timers,
                    SCREEN_WAIT_MS,
                )
        }
        // Every start promised a foreground service; a tap on a stale notification ends it again at once.
        foreground()
        val shows =
            intent?.action == RING && !answered ||
                intent?.action == TALK // a talk taken up has no ring screen to go on in
        if (shows && id != null && id == callId) openOverHeadsUp(CallActivity::class.java) { putExtra(ID, callId) }
        stopIfIdle()
        return START_NOT_STICKY
    }

    private fun foreground() = startForeground(Ids.CALL, notification(), ServiceInfo.FOREGROUND_SERVICE_TYPE_PHONE_CALL)

    private fun ring(callId: String, until: Instant) {
        if (callId == id) return
        if (id != null) end(null, DisconnectCause.LOCAL) // one live call: a newer one replaces it
        id = callId
        ended = endedAtRing(callId, ended)
        answered = false
        publish()
        ringOn()
        main.postDelayed(
            { if (callId == ringing) finish(null, DisconnectCause.MISSED) },
            timers,
            maxOf(0, until.toEpochMilli() - System.currentTimeMillis()),
        )
        toTelecom(callId)
    }

    /** Gives the call to Telecom when it is time to (`telecomStep`): at the ring, or once it is answered. */
    private fun toTelecom(callId: String) {
        val step = telecomStep(answered, job != null, Form.telecomRings, Form.WATCH)
        if (step == Telecom.NONE) return
        val outgoing = step == Telecom.OUTGOING
        val before = settled
        val done = CompletableDeferred<Unit>().also { settled = it }
        job = scope.launch {
            val mine = coroutineContext.job // not the id: a call taken up again has the id of the ring ended before
            try {
                before.await() // Telecom sets up one call at a time, and refuses the next meanwhile
                if (job !== mine) return@launch // ended while it waited
                // Answered during the wait: added as incoming it could still ring over Bluetooth.
                val answeredHere = outgoing || answered
                calls.addCall(
                    CallAttributesCompat(
                        getString(R.string.call_name),
                        Uri.parse("clark:call"),
                        if (answeredHere) CallAttributesCompat.DIRECTION_OUTGOING
                        else CallAttributesCompat.DIRECTION_INCOMING,
                        CallAttributesCompat.CALL_TYPE_AUDIO_CALL,
                        0,
                    ), // no hold: pausing a talk needs a protocol message; a carrier call drops Clark's (`systemEnd`)
                    onAnswer = {
                        withContext(Dispatchers.Main) { if (job === mine && callId == ringing) answer(tapped = true) }
                    },
                    onDisconnect = { cause ->
                        withContext(Dispatchers.Main) { if (job === mine) disconnected(callId, cause.code) }
                    },
                    onSetActive = {},
                    onSetInactive = {},
                ) {
                    val call = this
                    launch {
                        currentCallEndpoint.collect {
                            main.post {
                                if (job === mine) {
                                    endpoint = it
                                    publish()
                                }
                            }
                        }
                    }
                    launch { availableEndpoints.collect { main.post { if (job === mine) offered(it) } } }
                    main.post {
                        if (job !== mine)
                            scope.launch { // ended while Telecom added it
                                // A silent Telecom must not keep every later call waiting on `done`.
                                withTimeoutOrNull(5_000) {
                                    runCatching { call.disconnect(DisconnectCause(DisconnectCause.LOCAL)) }
                                }
                                done.complete(Unit)
                                mine.cancel()
                            }
                        else {
                            done.complete(Unit)
                            control = call
                            if (answered && !answeredHere) answerTelecom() // answered before Telecom had the call
                            if (talking) activate(call) // its talk was faster
                        }
                    }
                }
            } catch (e: CancellationException) {
                throw e
            } catch (e: Exception) { // the notification still rings and answers; only the headset button is lost
                Log.w(TAG, "Telecom did not add the call: ${e::class.simpleName}")
            } finally {
                done.complete(Unit)
            }
        }
    }

    /**
     * The call is answered here. `tapped`: the owner's own answer (the notification, the ring screen, a headset, a
     * car), whose tap time goes to the server as `CallAnswer`; otherwise the server already opened its talk and nothing
     * is sent.
     */
    private fun answer(tapped: Boolean) {
        val callId = id ?: return
        answered = true
        ringOff()
        publish() // an open ring screen turns into the in-call screen
        main.removeCallbacksAndMessages(timers)
        foreground()
        toTelecom(callId)
        if (!tapped) return
        live(CallAnswer(callId, Instant.now().toString())) { sent ->
            if (!sent) { // no link: the server lets the ring time out
                if (callId == id) notConnected()
            } else { // refused (another device was first, or too late) when no talk comes
                main.postDelayed({ if (callId == id && !talking) notConnected() }, timers, CONNECT_SECONDS * 1000)
            }
        }
    }

    /** The Telecom call that rings, once there is one, is answered too; one added after the answer needs none. */
    private fun answerTelecom() {
        control?.let { scope.launch { it.answer(CallAttributesCompat.CALL_TYPE_AUDIO_CALL) } }
    }

    /** Answered, and no talk came: the call goes away with its reason. */
    private fun notConnected() {
        Toast.makeText(this, "The call did not connect", Toast.LENGTH_LONG).show()
        finish(null, DisconnectCause.LOCAL)
    }

    /** The talk of the call held here opened. */
    private fun talk(callId: String) {
        if (!answered) { // the server opened it with no tap here (answered on the watch): nothing is sent
            answer(tapped = false)
            answerTelecom()
        }
        talking = true
        answeredAt = System.currentTimeMillis()
        publish()
        main.removeCallbacksAndMessages(timers)
        foreground()
        control?.let(::activate) // null: Telecom is still being added, and does it then
    }

    /** Its talk is open: the Telecom call is active, and its sound goes to the earphones or the loudspeaker. */
    private fun activate(call: CallControlScope) {
        scope.launch {
            call.setActive()
            routeFirst()
        }
    }

    /** The system ended the call; only the owner's causes send the owner's messages (`systemEnd`). */
    private fun disconnected(callId: String, cause: Int) {
        if (callId != id) return // ended here first
        control = null
        val added = job
        scope.launch { added?.cancel() } // after this callback; `end` leaves a call without `control` to its adding
        val end = systemEnd(cause, answered, carrierCall())
        Log.i(TAG, "Telecom disconnected the call: cause $cause, answered $answered, so $end") // owner demo check (g)
        when (end) {
            CallEnd.DECLINE -> finish(CallDecline(callId), cause)
            CallEnd.HANGUP -> finish(CallHangup(callId), cause)
            CallEnd.DROP -> { // as a failed microphone: the server drops the call and rings again
                if (talking) dropTalk()
                finish(null, cause)
            }
            CallEnd.NONE -> finish(null, cause)
        }
    }

    /** A carrier call rings or runs now; false too while "Phone" is not allowed. */
    @SuppressLint("MissingPermission") // a refusal is caught
    private fun carrierCall(): Boolean = runCatching {
        getSystemService(TelecomManager::class.java).isInManagedCall
    }
        .getOrDefault(false)

    /** The in-call screen's Bluetooth: to the Bluetooth device, or from it back to the earpiece. */
    private fun bluetooth() {
        val on = endpoint?.type == CallEndpointCompat.TYPE_BLUETOOTH
        moveTo(if (on) CallEndpointCompat.TYPE_EARPIECE else CallEndpointCompat.TYPE_BLUETOOTH)
    }

    /**
     * A watch is offered as Bluetooth. An endpoint has only a name, so the audio device of that name tells, else the
     * name.
     */
    private fun CallEndpointCompat.isWatch(): Boolean =
        type == CallEndpointCompat.TYPE_BLUETOOTH &&
            (getSystemService(AudioManager::class.java)
                .getDevices(AudioManager.GET_DEVICES_OUTPUTS)
                .firstOrNull { it.productName.toString() == name.toString() }
                ?.isWatch(this@CallService) ?: isWatch(name, null))

    /** The types to choose from: a watch is no earphones, and takes a call's sound only by the Bluetooth button. */
    private fun choices(from: List<CallEndpointCompat>) = from.filter { !it.isWatch() }.map { it.type }

    private fun route(speaker: Boolean) {
        callRoute(endpoint?.takeIf { !it.isWatch() }?.type, choices(endpoints), speaker)?.let(::moveTo)
    }

    /**
     * Where a call's sound goes until the owner picks: earphones or Bluetooth, else the loudspeaker (`speakerFirst`).
     */
    private fun routeFirst() = route(speaker = speakerFirst(choices(endpoints)))

    /**
     * Telecom named the endpoints. The first may come after the talk opened, which then had none to go to; when the
     * earphones went, only the phone's own are left and the loudspeaker is the default again.
     */
    private fun offered(now: List<CallEndpointCompat>) {
        val first = endpoints.isEmpty()
        val had = speakerFirst(choices(endpoints))
        endpoints = now
        publish()
        if (talking && (first || !had && speakerFirst(choices(now)))) routeFirst()
    }

    /** Asks Telecom for the endpoint of `type`, a watch last; nothing when there is none. */
    private fun moveTo(type: Int) {
        val target = endpoints.filter { it.type == type }.minByOrNull { it.isWatch() } ?: return
        control?.let { scope.launch { it.requestEndpointChange(target) } }
    }

    /** What the call screen draws (`shown`); main thread. */
    private fun publish() {
        val types = endpoints.map { it.type }
        shown.value = id?.let {
            CallShown(
                it,
                answered,
                answeredAt.takeIf { talking },
                endpoint?.type == CallEndpointCompat.TYPE_SPEAKER,
                if (CallEndpointCompat.TYPE_BLUETOOTH in types) endpoint?.type == CallEndpointCompat.TYPE_BLUETOOTH
                else null,
            )
        }
    }

    /**
     * Ends the call here; `message` (the owner's decline or hang-up) tells the server, null: it knows already, or it
     * ended it. Retries of earlier messages stop.
     */
    private fun end(message: DeviceMessage?, cause: Int) {
        val callId = id
        val call = control
        val adding = job
        ringOff()
        id = null
        answered = false
        talking = false
        control = null
        job = null
        endpoint = null
        endpoints = emptyList()
        publish()
        main.removeCallbacksAndMessages(timers)
        main.removeCallbacksAndMessages(sends)
        CallActivity.close()
        if (message != null) {
            ended = callId // a push still showing it ringing does not ring it again
            live(message) {}
        }
        // One still being added is not cancelled: Telecom would keep a call nobody holds. It ends once added
        // (`toTelecom`).
        if (call != null)
            scope.launch {
                runCatching { call.disconnect(DisconnectCause(cause)) }
                adding?.cancel()
            }
    }

    private fun finish(message: DeviceMessage?, cause: Int) {
        end(message, cause)
        stopIfIdle()
    }

    /**
     * The ringtone, looping until answered or ended. As a call's, it follows the ringer mode, and Do Not Disturb: with
     * any filter on it does not ring (Clark is no starred contact). The watch vibrates instead.
     */
    private fun ringOn() {
        if (bell != null) return
        if (
            getSystemService(NotificationManager::class.java).currentInterruptionFilter !=
                NotificationManager.INTERRUPTION_FILTER_ALL
        )
            return
        if (Form.WATCH) return Buzz.on(this, "ring")
        bell =
            RingtoneManager.getRingtone(this, RingtoneManager.getDefaultUri(RingtoneManager.TYPE_RINGTONE))?.apply {
                audioAttributes =
                    AudioAttributes.Builder()
                        .setUsage(AudioAttributes.USAGE_NOTIFICATION_RINGTONE)
                        .setContentType(AudioAttributes.CONTENT_TYPE_SONIFICATION)
                        .build()
                isLooping = true
                runCatching { play() }.onFailure { Log.w(TAG, "the ringtone did not play: ${it::class.simpleName}") }
            }
    }

    private fun ringOff() {
        if (Form.WATCH) Buzz.off(this, "ring")
        bell?.stop()
        bell = null
    }

    /** The ring screen came up or went: the ringing notification moves channel (`screenUp`). */
    private fun screen(up: Boolean) {
        if (screenUp == up) return
        screenUp = up
        if (ringing != null) getSystemService(NotificationManager::class.java).notify(Ids.CALL, notification())
    }

    private fun stopIfIdle() {
        if (id != null) return
        stopForeground(STOP_FOREGROUND_REMOVE)
        stopSelf(lastStart) // a start that came since keeps the service
    }

    /**
     * Sends `message` on the live link, trying for CONNECT_SECONDS while it is down (a phone woken by the push), and
     * only while its call is still current (`sendable`); `done` says whether it went.
     */
    private fun live(message: DeviceMessage, done: (Boolean) -> Unit) {
        val outbox = Outbox.open(this)
        val until = System.currentTimeMillis() + CONNECT_SECONDS * 1000
        fun attempt() {
            if (!sendable(message, current?.id, ended)) return
            if (outbox.sendVoice(message)) return done(true)
            if (System.currentTimeMillis() >= until) return done(false)
            main.postDelayed(::attempt, sends, RETRY_MS)
        }
        attempt()
    }

    private fun notification(): Notification {
        val caller = Person.Builder().setName(getString(R.string.call_name)).setImportant(true).build()
        val callId = id.orEmpty()
        val screen =
            PendingIntent.getActivity(
                this,
                0,
                Intent(this, CallActivity::class.java).putExtra(ID, callId),
                PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT,
            )
        if (id != null && !answered) {
            return clarkBuilder(if (screenUp || Form.WATCH) Channels.CALL_SCREEN else Channels.CALL_RING)
                .setContentText(getString(R.string.call_incoming))
                .setStyle(
                    Notification.CallStyle.forIncomingCall(caller, pending(DECLINE, callId), pending(ANSWER, callId))
                )
                .setCategory(Notification.CATEGORY_CALL)
                .setContentIntent(screen) // a tap on the heads-up opens the ring screen (board A-30)
                .setFullScreenIntent(screen, true)
                .setOngoing(true)
                .build()
        }
        return clarkBuilder(Channels.CALL_TALK)
            .setContentIntent(screen) // the in-call screen (board A-31)
            .setContentText(if (talking) getString(R.string.call_talk) else "Connecting…")
            .setStyle(Notification.CallStyle.forOngoingCall(caller, pending(HANGUP, callId)))
            .apply {
                if (talking)
                    addAction(
                        Notification.Action.Builder(
                                Icon.createWithResource(this@CallService, android.R.drawable.stat_sys_speakerphone),
                                getString(R.string.call_speaker),
                                pending(SPEAKER, callId),
                            )
                            .build()
                    )
            }
            .setCategory(Notification.CATEGORY_CALL)
            .setOngoing(true)
            .build()
    }

    private fun pending(action: String, callId: String): PendingIntent =
        PendingIntent.getForegroundService(
            this,
            action.hashCode(),
            intent(this, action, callId),
            PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT,
        )

    companion object {
        private const val TAG = "clark.call"
        private const val RETRY_MS = 500L
        internal const val RING = "com.aston4215.clark.CALL_RING"
        internal const val ANSWER = "com.aston4215.clark.CALL_ANSWER"
        internal const val DECLINE = "com.aston4215.clark.CALL_DECLINE"
        private const val TALK = "com.aston4215.clark.CALL_TALK"
        internal const val HANGUP = "com.aston4215.clark.CALL_HANGUP"
        internal const val SPEAKER = "com.aston4215.clark.CALL_SPEAKER"
        internal const val BLUETOOTH = "com.aston4215.clark.CALL_BLUETOOTH"
        internal const val ID = "id"
        private const val UNTIL = "until"
        /** The main thread, for every call service and its companion's callers. */
        private val main = Handler(Looper.getMainLooper())
        /** Outlives each service: a disconnect sent as the service stops still runs. */
        private val scope = CoroutineScope(SupervisorJob() + Dispatchers.Main)
        /** Done once Telecom took or refused the last call given to it; main thread. */
        private var settled = CompletableDeferred(Unit)
        @Volatile private var current: CallService? = null
        /**
         * The last call the owner declined or hung up here; outlives the service (`callPlan`'s `ended`, `sendable`).
         */
        @Volatile private var ended: String? = null
        /** The call whose talk is open on this device, held here or not; main thread. */
        private var talkOpen: String? = null
        /** The call held here as its screen draws it; null: none. */
        val shown = MutableStateFlow<CallShown?>(null)
        /** Ends the open call talk as a failed one (`PhoneVoice.dropCall`); the link service sets it. */
        @Volatile var dropTalk: () -> Unit = {}

        internal fun intent(context: Context, action: String, callId: String): Intent =
            Intent(context, CallService::class.java).setAction(action).putExtra(ID, callId)

        /**
         * The call of a notify state, from the socket or a push (`push`), after `Notifications` dropped an older one.
         * An answered call is not the state's to change: its talk, its hang-up or its connect timeout ends it.
         */
        fun apply(context: Context, call: Call?, push: Boolean) {
            val service = current
            if (service?.answered == true) return
            val now = Instant.now()
            val done = ended.takeIf { push }
            var step = callPlan(call, service?.ringing, now, done)
            if (step is CallStep.Stop) {
                val stopped = step.id
                main.post { current?.let { if (it.ringing == stopped) it.finish(null, DisconnectCause.REMOTE) } }
                step = callPlan(call, null, now, done) // a newer call rings next
            }
            if (step !is CallStep.Ring) return
            try { // a high-priority push, or the link with battery optimization off: both may start it
                context.startForegroundService(
                    intent(context, RING, step.id).putExtra(UNTIL, step.ringUntil.toString())
                )
            } catch (e: Exception) {
                Log.w(TAG, "the call service was not started: ${e::class.simpleName}")
            }
        }

        /** `CallActivity` (main thread): its screen is visible or not. */
        fun screen(up: Boolean) {
            current?.screen(up)
        }

        /** `PhoneVoice` (any thread): a call's talk opened (its call id) or a call's talk ended (null). */
        fun talk(context: Context, callId: String?) {
            main.post {
                talkOpen = callId
                val service = current
                if (callId == null) {
                    if (service?.talking == true) service.finish(null, DisconnectCause.LOCAL)
                } else
                    when (callTalk(callId, service?.id, ended)) {
                        CallTalk.HELD -> service!!.talk(callId)
                        CallTalk.TAKE_UP ->
                            try {
                                context.startForegroundService(intent(context, TALK, callId))
                            } catch (e: Exception) { // the talk runs as any conversation
                                Log.w(TAG, "the call was not taken up: ${e::class.simpleName}")
                            }
                        CallTalk.PLAIN -> {}
                    }
            }
        }

        /** The watch no longer rings by itself (main thread): a call ringing now goes to Telecom after all. */
        fun watchGone() {
            current?.let { service -> service.id?.let(service::toTelecom) }
        }
    }
}

/**
 * The call held here, for its screen: `since`: when its talk opened (wall clock ms), null while it connects;
 * `bluetooth` null when no device is there.
 */
data class CallShown(
    val id: String,
    val answered: Boolean,
    val since: Long?,
    val speaker: Boolean,
    val bluetooth: Boolean?,
)

/** The ring screen's third line (board A-30): the reports waiting, high ones first; none without any. */
fun ringSub(reports: Reports?): String? =
    when {
        reports == null || reports.count == 0 -> null
        reports.high > 0 -> reportsCount(reports.high, "high")
        else -> reportsCount(reports.count)
    }

/**
 * The call's screen over the lock screen: ringing (the full-screen intent, board A-30) with Answer and Decline as the
 * notification's, then in the call (board A-31) until it ends. Decline and write declines and opens the conversation
 * once the phone is unlocked.
 */
class CallActivity : ComponentActivity() {
    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        darkEdgeToEdge()
        open = this
        val sub = ringSub(Notifications.reportsKnown(this))
        setContent {
            ClarkTheme {
                val call by CallService.shown.collectAsState()
                val talk by TalkNow.state.collectAsState()
                val held = call
                if (held == null) LaunchedEffect(Unit) { finish() } // ended, or a tap on a stale notification
                else {
                    fun act(action: String) = startForegroundService(CallService.intent(this, action, held.id))
                    if (!held.answered)
                        Form.Incoming(
                            sub,
                            { act(CallService.ANSWER) },
                            { act(CallService.DECLINE) },
                            {
                                getSystemService(KeyguardManager::class.java)
                                    .requestDismissKeyguard(
                                        this,
                                        object : KeyguardManager.KeyguardDismissCallback() {
                                            override fun onDismissSucceeded() {
                                                act(CallService.DECLINE)
                                                startActivity(Intent(this@CallActivity, Form.app))
                                            }
                                        },
                                    )
                            },
                        )
                    else Form.InCall(held, talk?.takeIf { it.callId == held.id }, ::act)
                }
            }
        }
    }

    /** Up: no heads-up over it. Gone without an answer (Home): the heads-up comes back. */
    override fun onStart() {
        super.onStart()
        CallService.screen(true)
    }

    override fun onStop() {
        if (open === this && !isChangingConfigurations && leftScreen())
            CallService.screen(false) // not for a newer ring's screen
        super.onStop()
    }

    override fun onDestroy() {
        if (open === this) open = null
        super.onDestroy()
    }

    companion object {
        @Volatile private var open: CallActivity? = null

        fun inView() = open.inView()

        /** The call ended: the screen goes with it. */
        fun close() {
            open?.let { it.runOnUiThread { it.finish() } }
        }
    }
}
