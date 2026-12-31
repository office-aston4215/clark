package com.aston4215.clark.link

import android.annotation.SuppressLint
import android.app.AlarmManager
import android.app.KeyguardManager
import android.app.Notification
import android.app.NotificationManager
import android.app.PendingIntent
import android.app.Service
import android.content.BroadcastReceiver
import android.content.ComponentName
import android.content.Context
import android.content.Intent
import android.content.pm.ServiceInfo
import android.media.AudioAttributes
import android.media.AudioDeviceCallback
import android.media.AudioDeviceInfo
import android.media.AudioFocusRequest
import android.media.AudioManager
import android.net.ConnectivityManager
import android.net.Network
import android.net.NetworkCapabilities
import android.os.Build
import android.os.Environment
import android.os.Handler
import android.os.Looper
import android.os.PowerManager
import android.os.SystemClock
import android.provider.Settings
import android.service.quicksettings.TileService
import android.util.Log
import android.widget.Toast
import com.aston4215.clark.About
import com.aston4215.clark.ApprovalDecide
import com.aston4215.clark.EmergencyStop
import com.aston4215.clark.Fcm
import com.aston4215.clark.Form
import com.aston4215.clark.R
import com.aston4215.clark.RECONNECT_FIRST_SECONDS
import com.aston4215.clark.ReadCritical
import com.aston4215.clark.StopTileService
import com.aston4215.clark.control.Control
import com.aston4215.clark.control.ControlService
import com.aston4215.clark.control.Takeover
import com.aston4215.clark.control.Unlock
import com.aston4215.clark.control.UnlockStore
import com.aston4215.clark.notify.Channels
import com.aston4215.clark.notify.Ids
import com.aston4215.clark.notify.Notifications
import com.aston4215.clark.notify.PhoneAsks
import com.aston4215.clark.notify.PhoneNotifications
import com.aston4215.clark.notify.clarkBuilder
import com.aston4215.clark.state.DeviceState
import com.aston4215.clark.state.HomeFence
import com.aston4215.clark.state.PhoneLocation
import com.aston4215.clark.state.headset
import com.aston4215.clark.state.isWatch
import com.aston4215.clark.state.speakerTalk
import com.aston4215.clark.ui.talkLabel
import com.aston4215.clark.voice.Audio
import com.aston4215.clark.voice.CallService
import com.aston4215.clark.voice.Mic
import com.aston4215.clark.voice.PhoneVoice
import com.aston4215.clark.voice.Player
import com.aston4215.clark.voice.TalkNow
import com.aston4215.clark.voice.Talking
import com.aston4215.clark.voice.Vad
import com.google.firebase.messaging.FirebaseMessaging
import java.io.File
import java.time.Instant
import java.util.UUID
import java.util.concurrent.CountDownLatch
import java.util.concurrent.ExecutionException
import java.util.concurrent.FutureTask
import kotlin.concurrent.thread
import kotlinx.coroutines.MainScope
import kotlinx.coroutines.cancel
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.launch

/**
 * The foreground service that holds the link. Type `specialUse`: `dataSync` stops after 6 hours a day on Android 15+
 * and may not start at boot; this connection is meant to stay open. It runs while a session is stored and stops itself
 * when there is none (the sign-in screen then shows signed out).
 */
class LinkService : Service() {
    private val outbox by lazy { Outbox.open(applicationContext) } // one per process: what is queued outlives each link
    private val main = Handler(Looper.getMainLooper())
    private var worker: Thread? = null
    @Volatile private var advertised: List<String>? = null // the capabilities of the last hello; null before any

    private fun offered() =
        capabilities(
            notifications = PhoneNotifications.enabled(this),
            location = PhoneLocation.permitted(this),
            files = !Form.WATCH && Environment.isExternalStorageManager(),
            health = Form.health(this),
        )

    @Volatile private var destroyed = false
    private lateinit var device: DeviceState
    private val mic = Mic()
    private var micOn = false // main thread only
    private var routed = false // a headset is set as the communication device; main thread only
    private var loud = false // the loudspeaker is; main thread only
    private val plugged =
        object : AudioDeviceCallback() { // while a talk without a taken headset is open
            override fun onAudioDevicesAdded(addedDevices: Array<out AudioDeviceInfo>) = useSpeaker()

            override fun onAudioDevicesRemoved(removedDevices: Array<out AudioDeviceInfo>) = useSpeaker()
        }
    private val player: Player = Player({ voice.position(it) }, { TalkNow.level.value = it }, { voice.quiet() })
    @Volatile private var focus: AudioFocusRequest? = null // held for the whole conversation
    private var vad: Vad? = null // loaded at the first conversation; the voice loop's only

    /** What a conversation drives on the phone; the microphone through `startMic`/`stopMic` on the main thread. */
    private val audio: Audio =
        object : Audio {
            override fun startMic(onFrame: (ByteArray) -> Unit, onLost: () -> Unit) = onMain {
                check(!destroyed) { "the service stopped" }
                check(Form.seen) { "nothing shows the talk" }
                this@LinkService.startMic(onFrame, onLost)
            }

            override fun stopMic() = onMain { this@LinkService.stopMic() }

            override fun resetVad() {
                (vad ?: Vad(assets.open("silero_vad.onnx").use { it.readBytes() }).also { vad = it }).reset()
            }

            override fun speech(pcm: ByteArray) = vad!!.speech(pcm)

            override fun play(seq: Int, rate: Int, pcm: ByteArray, timings: List<Pair<Int, Int>>, local: Boolean) =
                player.add(seq, rate, pcm, timings, local)

            override fun complete(seq: Int) = player.complete(seq)

            override fun clear() = player.clear()

            override fun stopPlayback() = player.stop()

            /** Not while the sound goes to a watch, even with earphones connected beside it. */
            override fun earphones() =
                outbox.earphones() &&
                    getSystemService(AudioManager::class.java).communicationDevice?.isWatch(this@LinkService) != true

            override fun holdFocus() {
                if (focus != null) return
                val request =
                    AudioFocusRequest.Builder(AudioManager.AUDIOFOCUS_GAIN_TRANSIENT_MAY_DUCK)
                        .setAudioAttributes(
                            AudioAttributes.Builder()
                                .setUsage(AudioAttributes.USAGE_ASSISTANT)
                                .setContentType(AudioAttributes.CONTENT_TYPE_SPEECH)
                                .build()
                        )
                        .setOnAudioFocusChangeListener {} // the other app ducks itself; the conversation goes on
                        .build()
                getSystemService(AudioManager::class.java).requestAudioFocus(request)
                focus = request
            }

            override fun releaseFocus() {
                focus?.let { getSystemService(AudioManager::class.java).abandonAudioFocusRequest(it) }
                focus = null
            }
        }
    private val asks by lazy { PhoneAsks(applicationContext, outbox) { Log.w(TAG, it) } }
    private val voice: PhoneVoice =
        PhoneVoice(
            { outbox.sendVoice(it) },
            { outbox.sendVoice(it) },
            audio,
            context = this,
            log = { message, e -> Log.w(TAG, message, e) },
            onCall = { CallService.talk(applicationContext, it) }, // a call's talk runs in its Telecom call
            onShow = {
                TalkNow.state.value = it
                if (it == null) TalkNow.level.value = 0f
            },
            onLevel = { TalkNow.level.value = it },
            onNoTalk = { why ->
                main.post { Toast.makeText(this, "$why No talk was started.", Toast.LENGTH_LONG).show() }
            },
        )
    /**
     * The conversation the talk's notification shows (board A-35); a call's shows in the call's own while `CallService`
     * holds it. Main thread.
     */
    private var talking: Talking? = null
    private val talks = MainScope()
    /** Phone Use: a controller's session, executed by the accessibility service (`ControlService`). */
    private val takeover = Takeover({ ControlService.current }, { Log.w(TAG, it) }) { control.takeBack() }
    private val control: Control =
        Control(
            { outbox.sendVoice(it) },
            { outbox.sendVoice(it) },
            { ControlService.current },
            locked = { getSystemService(KeyguardManager::class.java).isKeyguardLocked },
            log = { Log.w(TAG, it) },
            watch = takeover::watch,
            take = takeover::take,
            release = takeover::release,
            unlock = {
                if (Form.WATCH) "locked" else unlocks.unlock(ControlService.current)
            }, // no secret is kept on a watch
            entered = { unlocks.entered },
            relock = { ControlService.current?.relock() },
            settle = ControlService.settle,
            barred = { running -> Form.barred(this, running) },
            letGo = takeover::letGo,
        )
    /** The phone unlock (D-CP): its sessions and the USER_PRESENT receiver share its pause. */
    private val unlocks by lazy {
        Unlock(UnlockStore.of(this), relock = { ControlService.current?.relock() }, now = SystemClock::elapsedRealtime)
    }

    /** Open while the phone has a default network; the link waits on it before each attempt. */
    @Volatile private var network = CountDownLatch(1) // closed until the callback reports a network
    @Volatile private var defaultNetwork: Network? = null // an old network's late onLost must not close the latch
    @Volatile private var internet = false // the default network reaches the internet, and this app may use it
    @Volatile private var blocked = false // by Doze or data saver
    private val outage =
        Outage(
            SystemClock::elapsedRealtime,
            { internet && !blocked },
            onSilent = {
                getSystemService(AlarmManager::class.java)
                    .setAndAllowWhileIdle(
                        AlarmManager.ELAPSED_REALTIME_WAKEUP,
                        SystemClock.elapsedRealtime() + OUTAGE_MS,
                        outageCheck(),
                    )
            },
            onOutage = { silent ->
                getSystemService(NotificationManager::class.java).notify(Ids.OUTAGE, unreachable(silent))
            },
            onAnswered = ::outageOver,
        )
    private val networkCallback =
        object : ConnectivityManager.NetworkCallback() {
            override fun onCapabilitiesChanged(network: Network, caps: NetworkCapabilities) {
                internet = caps.hasCapability(NetworkCapabilities.NET_CAPABILITY_VALIDATED)
            }

            override fun onBlockedStatusChanged(network: Network, blocked: Boolean) {
                this@LinkService.blocked = blocked
            }

            override fun onAvailable(network: Network) {
                defaultNetwork = network
                this@LinkService.network.countDown()
            }

            override fun onLost(network: Network) {
                if (network != defaultNetwork) return
                defaultNetwork = null
                internet = false
                outage.offline()
                if (this@LinkService.network.count == 0L) this@LinkService.network = CountDownLatch(1)
            }
        }

    override fun onBind(intent: Intent?) = null

    @Suppress("DEPRECATION") // getToken: see ClarkMessagingService.onNewToken
    override fun onCreate() {
        super.onCreate()
        cancelNotices() // left by a process that was killed
        getSystemService(ConnectivityManager::class.java).registerDefaultNetworkCallback(networkCallback)
        device = DeviceState(this, outbox, unlocks).apply { start() }
        val app = applicationContext
        if (!Form.WATCH)
            outbox.onAck = {
                runCatching { TileService.requestListeningState(app, ComponentName(app, StopTileService::class.java)) }
            }
        CallService.dropTalk = voice::dropCall
        talkKey = { voice.talkKey(it) }
        takeBack = { owner -> if (owner) control.takeBack() else control.makeWay() }
        // On the watch Clark can tap Unmute too, and only the owner opens the microphone.
        TalkNow.mute = { on -> if (on || !Form.WATCH || !ControlService.acts()) voice.mute(on) }
        TalkNow.end = voice::hangUp
        // The current token: an onNewToken in an earlier process may have died in its outbox before it was sent.
        runCatching { FirebaseMessaging.getInstance().token.addOnSuccessListener { outbox.send(Fcm(it)) } }
            .onFailure { Log.w(TAG, "no FCM token: ${it::class.simpleName}") }
        talks.launch { TalkNow.outsideCall().collect(::talkShown) }
        talks.launch { CallService.shown.collect { if (it != null) releaseRoute() } } // Telecom routes a call
        Form.started(this, outbox)
    }

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        startForeground(Ids.LINK, status(linkState.value), type()) // KEEP: a status swiped away is back
        val value = intent?.getStringExtra(VALUE)
        when (intent?.action) {
            READ_CRITICAL ->
                value?.let {
                    Notifications.read(this, it)
                    outbox.send { seq -> ReadCritical(seq, it) }
                }
            DISMISSED -> value?.let { Notifications.dismissed(this, it) }
            CLEAR_STOP -> outbox.send { seq -> EmergencyStop(seq, false, Instant.now().toString()) }
            MUTE -> TalkNow.toggleMute()
            END_TALK -> TalkNow.end()
            TALK -> { // the missed call's Call back
                getSystemService(NotificationManager::class.java).cancel(Ids.MISSED_CALL)
                Form.talk(this, value?.let { About("call", it) })
            }
            // during Phone Use the press is Clark's own, never the owner's (their touch is a take-back): no answer to
            // its own ask
            APPROVE,
            DECLINE ->
                value
                    ?.takeIf { !control.active() }
                    ?.let { id -> outbox.send { seq -> ApprovalDecide(seq, id, intent.action == APPROVE) } }
            // awake long enough for two attempts, which decide (`Outage`)
            OUTAGE_CHECK ->
                getSystemService(PowerManager::class.java)
                    .newWakeLock(PowerManager.PARTIAL_WAKE_LOCK, "clark:outage")
                    .acquire(OUTAGE_AWAKE_MS)
            // a permission was granted or revoked: reconnect so the next hello carries the new capabilities
            CAPABILITIES_CHECK -> if (capabilitiesChanged(advertised, offered())) worker?.interrupt()
            SIGNED_IN -> { // the link holds the old session: its end restarts it with the new one
                getSystemService(NotificationManager::class.java).cancel(Ids.SIGNED_OUT)
                worker?.interrupt()
            }
        }
        if (worker == null) startLink()
        return START_STICKY
    }

    override fun onDestroy() {
        destroyed = true
        talks.cancel()
        worker?.interrupt()
        getSystemService(ConnectivityManager::class.java).unregisterNetworkCallback(networkCallback)
        outageOver() // signed out: nothing watches the computer any more
        cancelNotices()
        device.stop()
        CallService.dropTalk = {}
        talkKey = null
        takeBack = null
        linkState.value = R.string.connecting
        TalkNow.mute = {}
        TalkNow.end = {}
        TalkNow.state.value = null
        TalkNow.level.value = 0f
        voice.stop { vad?.close() } // on the voice loop, the VAD's only thread
        try {
            mic.stop()
        } finally {
            releaseRoute()
        }
        player.stop()
        Form.stopped(this)
    }

    /**
     * A conversation's microphone (`TalkStart`): the service adds the `microphone` type first, which only the default
     * assistant may do from the background (docs/research/android-assistant-mic.md). Throws when the platform refuses
     * the type or the microphone cannot be opened. On the main thread, as `stopMic`.
     */
    private fun startMic(onFrame: (ByteArray) -> Unit, onLost: () -> Unit) {
        micOn = true
        try {
            startForeground(Ids.LINK, status(linkState.value), type())
            useRoute()
            mic.start(onFrame, onLost)
        } catch (e: Exception) {
            stopMic()
            throw e
        }
    }

    /** `TalkEnd` (or a conversation that failed): the microphone closes and the service drops its type. */
    private fun stopMic() {
        try {
            mic.stop()
        } finally {
            releaseRoute()
        }
        if (!micOn) return
        micOn = false
        if (!destroyed) startForeground(Ids.LINK, status(linkState.value), type())
    }

    /**
     * With the phone in a pocket the talk is heard and spoken on its Bluetooth headset (`headset`). Not on the watch,
     * and not beside a call, which Telecom routes. A refused request leaves the phone's own microphone. Chosen once,
     * when the talk opens, and kept: a screen or a headset that changes later moves nothing. With no headset taken, the
     * loudspeaker (`useSpeaker`), which follows earphones that come and go.
     */
    private fun useRoute() {
        if (Form.WATCH || CallService.shown.value != null) return
        val audio = getSystemService(AudioManager::class.java)
        val all = audio.availableCommunicationDevices
        headset(getSystemService(PowerManager::class.java).isInteractive, all.map { it.type to it.isWatch(this) })
            ?.let {
                // the class name and the answer only: a device's name is the owner's
                runCatching { audio.setCommunicationDevice(all[it]) }
                    .onSuccess { taken ->
                        if (taken) {
                            routed = true
                            Log.i(TAG, "a headset was taken for the talk")
                        } else Log.w(TAG, "the headset was refused: false")
                    }
                    .onFailure { e -> Log.w(TAG, "the headset was not taken: ${e::class.simpleName}") }
            }
        if (routed) return
        useSpeaker()
        audio.unregisterAudioDeviceCallback(plugged) // a pre-listen's talk opens the microphone again
        audio.registerAudioDeviceCallback(plugged, main)
    }

    /**
     * Takes the loudspeaker, not the earpiece, while those two are the only choices beside a watch; gives it back when
     * earphones come.
     */
    private fun useSpeaker() {
        val audio = getSystemService(AudioManager::class.java)
        val choices = audio.availableCommunicationDevices
        val wanted =
            speakerTalk(
                choices.map { it.type to it.isWatch(this) },
                audio.getDevices(AudioManager.GET_DEVICES_OUTPUTS).map { it.type to it.isWatch(this) },
            )
        if (wanted == loud) return
        if (wanted) {
            loud =
                runCatching {
                        audio.setCommunicationDevice(choices.first { it.type == AudioDeviceInfo.TYPE_BUILTIN_SPEAKER })
                    }
                    .getOrDefault(false)
            if (!loud) Log.w(TAG, "the loudspeaker was refused")
        } else {
            loud = false
            audio.clearCommunicationDevice()
        }
    }

    /** The device goes back: left set, it would outlive the talk for as long as this process lives. */
    private fun releaseRoute() {
        val audio = getSystemService(AudioManager::class.java)
        audio.unregisterAudioDeviceCallback(plugged)
        if (!routed && !loud) return
        routed = false
        loud = false
        audio.clearCommunicationDevice()
    }

    /** `specialUse` always (it may start at boot); `microphone` only while a conversation holds the microphone. */
    private fun type() =
        ServiceInfo.FOREGROUND_SERVICE_TYPE_SPECIAL_USE or
            if (micOn) ServiceInfo.FOREGROUND_SERVICE_TYPE_MICROPHONE else 0

    /** Always on the main thread, so a sign-in's start and a link's end never race. */
    private fun startLink() {
        if (worker != null || destroyed) return // a pending retry and an onStartCommand may both get here
        val sessions = SessionStore(this)
        val stored =
            try {
                sessions.load()
            } catch (e: Exception) { // a passing store error (I/O, Keystore busy): not signed out
                Log.w(TAG, "the session could not be read: ${e::class.simpleName}")
                main.postDelayed({ if (!destroyed) startLink() }, RECONNECT_FIRST_SECONDS * 1000L)
                return
            }
        if (stored == null) {
            stopSelf()
            return
        }
        val hosted = Hosted()
        worker =
            thread(name = "clark-link") {
                try {
                    Link(
                            deviceId(this),
                            Build.MODEL,
                            sessions,
                            hosted::refresh,
                            OkHttpConnector(),
                            outbox,
                            onNotify = { state, first
                                -> // each on its own: a drawing failure must not skip the geofence
                                val drawn = runCatching { Notifications.show(this, state, full = true, first = first) }
                                runCatching { HomeFence.apply(this, state.home, state.places) }
                                    .onFailure { Log.w(TAG, "home geofence not applied: ${it::class.simpleName}") }
                                drawn.getOrThrow() // the link logs the kind, and the next state is still the first
                            },
                            log = { Log.w(TAG, it) },
                            onStatus = ::show,
                            onSignedOut = ::postSignedOut,
                            awaitNetwork = { network.await() },
                            onVoice = voice::handle,
                            onFrame = voice::audioFrame,
                            onDropped = {
                                control.linkLost()
                                voice.linkLost()
                            },
                            onControl = control::handle,
                            onAsk = asks::handle,
                            capabilities = { offered().also { advertised = it } },
                            hardwareId = hardwareId(this),
                            onAttempt = { if (!Form.WATCH) outage.attempt(it) }, // the phone says it, once (D-FX)
                            onAdopted = { adopt(this, it) },
                        )
                        .run()
                } catch (e: InterruptedException) {
                    // the service stops
                } catch (e: Throwable) {
                    Log.e(TAG, "the link stopped", e)
                } finally {
                    // No session left (or a crash): look again on the main thread, after the usual pause.
                    main.postDelayed(
                        {
                            worker = null
                            if (!destroyed) startLink()
                        },
                        RECONNECT_FIRST_SECONDS * 1000L,
                    )
                }
            }
    }

    /** The notifications follow the link; signed out is posted by `postSignedOut`, as the service stops. */
    private fun show(link: LinkStatus) {
        if (destroyed) return // a late status must not re-post the connection status
        linkState.value =
            when (link) {
                LinkStatus.CONNECTED -> R.string.connected
                LinkStatus.CONNECTING -> R.string.connecting
                LinkStatus.OUTDATED -> R.string.outdated
                LinkStatus.CORE_OUTDATED -> R.string.core_outdated
            }
        val manager = getSystemService(NotificationManager::class.java)
        if (link == LinkStatus.CONNECTED) manager.cancel(Ids.SIGNED_OUT) // a sign-in replaced the refused session
        manager.notify(Ids.LINK, status(linkState.value))
        main.post { if (!destroyed) showUpdate() }
    }

    /** On its own channel, so that it comes with the connection status turned off. Main thread, as `onDestroy`. */
    private fun showUpdate() {
        val manager = getSystemService(NotificationManager::class.java)
        val text = updateNotice(linkState.value) ?: return manager.cancel(Ids.UPDATE)
        manager.notify(
            Ids.UPDATE,
            clarkBuilder(Channels.UPDATE)
                .setContentTitle(getString(text))
                .setContentIntent(openApp())
                .setOngoing(true)
                .build(),
        )
    }

    /** Those that Android does not take away with the service. */
    private fun cancelNotices() {
        val manager = getSystemService(NotificationManager::class.java)
        manager.cancel(Ids.TALK)
        manager.cancel(Ids.UPDATE)
    }

    /** An ordinary, visible notification: the service stops itself next, and takes the ongoing one with it. */
    private fun postSignedOut() {
        val manager = getSystemService(NotificationManager::class.java)
        manager.notify(
            Ids.SIGNED_OUT,
            clarkBuilder(Channels.SIGNED_OUT)
                .setContentTitle(getString(R.string.signed_out))
                .setContentIntent(openApp())
                .setAutoCancel(true)
                .build(),
        )
    }

    /** To this service while it runs in the foreground: an alarm may not start a foreground service. */
    private fun outageCheck() =
        PendingIntent.getService(this, 0, intent(this, OUTAGE_CHECK), PendingIntent.FLAG_IMMUTABLE)

    private fun outageOver() {
        getSystemService(AlarmManager::class.java).cancel(outageCheck())
        getSystemService(NotificationManager::class.java).cancel(Ids.OUTAGE)
    }

    private fun unreachable(silentMs: Long) =
        clarkBuilder(Channels.CORE)
            .setContentTitle(getString(R.string.unreachable))
            .setContentText(getString(R.string.unreachable_why))
            .setWhen(System.currentTimeMillis() - silentMs)
            .setShowWhen(true)
            .setContentIntent(openApp())
            .build()

    /** A conversation opened, ended or was muted: its notification follows. */
    private fun talkShown(shown: Talking?) {
        if (
            destroyed ||
                shown?.since == talking?.since && shown?.muted == talking?.muted && shown?.state == talking?.state
        )
            return
        talking = shown
        val manager = getSystemService(NotificationManager::class.java)
        if (shown == null) manager.cancel(Ids.TALK) else manager.notify(Ids.TALK, talk(shown))
    }

    /** Board A-35's "Talking to Clark" with Mute and End. */
    private fun talk(talk: Talking): Notification =
        clarkBuilder(Channels.TALK)
            .setContentTitle(
                if (talk.movedTo == null) "Talking to Clark"
                else "Talking on ${talk.movedTo.ifEmpty { "another device" }}"
            )
            .setContentText(if (talk.movedTo == null) talkLabel(talk.state) else null)
            .setWhen(talk.since)
            .setUsesChronometer(true)
            .setShowWhen(true)
            .setContentIntent(openApp())
            .apply { // heard elsewhere, there is no microphone here to mute
                if (talk.movedTo == null)
                    addAction(
                        Notification.Action.Builder(
                                null,
                                if (talk.muted) "Unmute" else "Mute",
                                pending(this@LinkService, MUTE, ""),
                            )
                            .build()
                    )
            }
            .addAction(
                Notification.Action.Builder(
                        null,
                        if (talk.callId == null) "End" else "Hang up",
                        pending(this, END_TALK, ""),
                    )
                    .build()
            )
            .setOngoing(true)
            .build()

    /**
     * The fixed connection status, which holds the service in the foreground. Android 14 and later let the owner swipe
     * an ongoing one away: it comes back at once (`KEEP`). Its channel off hides it, and the service runs on (D-HO).
     */
    private fun status(state: Int): Notification =
        clarkBuilder(Channels.LINK)
            .setContentTitle(getString(if (updateNotice(state) == null) state else R.string.connecting))
            .setContentIntent(openApp())
            .setDeleteIntent(pending(this, KEEP, ""))
            .setOngoing(true)
            .build()

    /** A tap on the service's notifications: the app (signed out, its first run signs in). */
    private fun openApp() = PendingIntent.getActivity(this, 0, Intent(this, Form.app), PendingIntent.FLAG_IMMUTABLE)

    companion object {
        /**
         * The side key (`ClarkSessionService`) and the alarm's Confirm: `PhoneVoice.talkKey` while the service runs,
         * else null.
         */
        @Volatile var talkKey: ((About?) -> Unit)? = null
        /**
         * Gives the device back to the owner while Clark holds it: by the owner's own act (`Control.takeBack`), or
         * false: without it (`Control.makeWay`). Null while no service runs.
         */
        @Volatile var takeBack: ((owner: Boolean) -> Unit)? = null
        /** The link's state (a string resource) for the notifications; the watch's settings show it too. */
        val linkState = MutableStateFlow(R.string.connecting)
        private const val TAG = "clark.link"

        /** Notification taps (actions with their `VALUE`) and the sign-in screen's start. */
        const val READ_CRITICAL = "com.aston4215.clark.READ_CRITICAL"
        const val DISMISSED = "com.aston4215.clark.DISMISSED"
        const val CLEAR_STOP = "com.aston4215.clark.CLEAR_STOP"
        const val APPROVE = "com.aston4215.clark.APPROVE"
        const val DECLINE = "com.aston4215.clark.DECLINE"
        const val SIGNED_IN = "com.aston4215.clark.SIGNED_IN"
        const val CAPABILITIES_CHECK = "com.aston4215.clark.CAPABILITIES_CHECK"
        const val OUTAGE_CHECK = "com.aston4215.clark.OUTAGE_CHECK"
        private const val OUTAGE_AWAKE_MS = 90_000L
        const val MUTE = "com.aston4215.clark.MUTE"
        const val END_TALK = "com.aston4215.clark.END_TALK"
        const val TALK = "com.aston4215.clark.TALK"
        private const val KEEP = "com.aston4215.clark.KEEP"
        private const val VALUE = "value"

        fun intent(context: Context, action: String? = null, value: String? = null): Intent =
            Intent(context, LinkService::class.java).setAction(action).putExtra(VALUE, value)

        /**
         * For a notification: its tap or dismissal is an FGS start exemption. One per action and value: extras do not
         * tell two PendingIntents apart, so an older notification's Approve would answer the newest request.
         */
        fun pending(context: Context, action: String, value: String): PendingIntent =
            PendingIntent.getForegroundService(
                context,
                action.hashCode(),
                intent(context, action, value).setIdentifier(value),
                PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT,
            )

        fun start(context: Context, action: String? = null) {
            context.startForegroundService(intent(context, action))
        }

        /** From a push or a geofence event, which allow the start; a refused start waits for the next one. */
        fun startIfSignedIn(context: Context, action: String? = null) {
            if (!context.signedIn()) return // a store error starts it: the service retries the read
            runCatching { start(context, action) }
                .onFailure { Log.w(TAG, "the link service was not started: ${it::class.simpleName}") }
        }

        /** Chosen once and kept for the app's life, unless device-link returns an earlier row's id; not a secret. */
        @Synchronized
        fun deviceId(context: Context): String {
            val file = File(context.noBackupFilesDir, "device_id")
            if (!file.exists()) writeSynced(file, UUID.randomUUID().toString().toByteArray())
            return file.readText().trim()
        }

        /** A welcome for another id (a reinstall matched to its earlier row): the file is rewritten. */
        @Synchronized
        fun adopt(context: Context, id: String) =
            writeSynced(File(context.noBackupFilesDir, "device_id"), id.toByteArray())

        /** Stable across reinstalls with the same signing key; device-link stores only its hash. */
        @SuppressLint("HardwareIds")
        fun hardwareId(context: Context): String? =
            Settings.Secure.getString(context.contentResolver, Settings.Secure.ANDROID_ID)
    }
}

/** What the owner has to update for the link to work (a string resource); null: nothing. */
internal fun updateNotice(state: Int): Int? = state.takeIf { it == R.string.outdated || it == R.string.core_outdated }

/** Runs `block` on the main thread and returns its result (or throws its exception) to the calling thread. */
internal fun <T> Context.onMain(block: () -> T): T {
    if (Looper.myLooper() == Looper.getMainLooper()) return block()
    val task = FutureTask(block)
    mainExecutor.execute(task)
    try {
        return task.get()
    } catch (e: ExecutionException) {
        throw e.cause ?: e
    }
}

/** At boot and after an app update; the service stops itself again when nobody is signed in. */
class StartReceiver : BroadcastReceiver() {
    override fun onReceive(context: Context, intent: Intent) {
        if (intent.action == Intent.ACTION_BOOT_COMPLETED || intent.action == Intent.ACTION_MY_PACKAGE_REPLACED) {
            LinkService.startIfSignedIn(context)
        }
    }
}
