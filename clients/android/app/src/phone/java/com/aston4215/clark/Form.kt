package com.aston4215.clark

import android.app.Activity
import android.content.Context
import android.widget.Toast
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.produceState
import com.aston4215.clark.link.LinkService
import com.aston4215.clark.link.Outbox
import com.aston4215.clark.notify.Rings
import com.aston4215.clark.ui.CriticalScreen
import com.aston4215.clark.ui.InCallScreen
import com.aston4215.clark.ui.IncomingCallScreen
import com.aston4215.clark.ui.UiActivity
import com.aston4215.clark.ui.callClock
import com.aston4215.clark.voice.CallService
import com.aston4215.clark.voice.CallShown
import com.aston4215.clark.voice.TalkNow
import com.aston4215.clark.voice.Talking
import kotlinx.coroutines.delay

/** What the phone does its own way; `src/wear` has the watch's. The shared code asks here and nowhere else. */
object Form {
    const val PLATFORM = "android"
    const val WATCH = false
    val app: Class<out Activity> = UiActivity::class.java

    /**
     * A ringing call goes to Telecom (headset, car, Samsung's watch screen), unless the watch's Clark app rings itself.
     */
    val telecomRings: Boolean
        get() = !WatchNear.rings

    /** Something shows the owner that the microphone is open: here the ongoing notification and the talking pill do. */
    const val seen = true

    /** Health data may be read: the hello's `health`. */
    fun health(context: Context): Boolean = HealthConnect.granted(context)

    /** Asks for a talk on this device, as the side key does. */
    fun talk(context: Context, about: About?) {
        LinkService.talkKey?.invoke(about)
            ?: Toast.makeText(context, "Not connected to Clark. No talk was started.", Toast.LENGTH_LONG).show()
    }

    /** The link service runs, from its `onCreate` to its `onDestroy`. */
    fun started(context: Context, outbox: Outbox) {
        WatchNear.start(context.applicationContext)
        Rings.start(context.applicationContext)
        HealthConnect.start(context.applicationContext, outbox)
    }

    fun stopped(context: Context) {
        WatchNear.stop(context.applicationContext)
        Rings.stop(context.applicationContext)
        HealthConnect.stop()
    }

    /**
     * Why Clark may not use this device now (`Control`); null: it may. The phone's lock and unlock are `Control`'s own.
     */
    fun barred(context: Context, running: Boolean): String? = "busy".takeIf { Rings.bars(context, running) }

    fun measure(context: Context, request: String, outbox: Outbox) = outbox.send { seq ->
        HealthResult(seq, request, null, null, "This device measures nothing.")
    }

    /** Below the grants on the permissions page. */
    @Composable fun PermsExtra(activity: Activity, tick: Int) = AddWatch(activity)

    @Composable
    fun Incoming(sub: String?, onAnswer: () -> Unit, onDecline: () -> Unit, onMessage: () -> Unit) =
        IncomingCallScreen(sub, onAnswer, onDecline, onMessage)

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
        InCallScreen(
            call.since?.let { callClock(now - it) },
            talk?.line,
            call.speaker,
            call.bluetooth,
            talk?.muted == true,
            onBluetooth = if (talk == null) null else ({ act(CallService.BLUETOOTH) }),
            onSpeaker = if (talk == null) null else ({ act(CallService.SPEAKER) }),
            onMute = if (talk == null) null else TalkNow::toggleMute,
            onEnd = { act(CallService.HANGUP) },
        )
    }

    @Composable
    fun Critical(title: String, body: String?, meta: String, onConfirm: () -> Unit, onDismiss: () -> Unit) =
        CriticalScreen(title, body, meta, onConfirm, onDismiss)
}
