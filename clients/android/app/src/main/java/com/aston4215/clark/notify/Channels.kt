package com.aston4215.clark.notify

import android.app.KeyguardManager
import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.content.Context
import android.content.Intent
import android.os.PowerManager
import android.util.Log
import androidx.activity.ComponentActivity
import androidx.lifecycle.Lifecycle
import com.aston4215.clark.Form
import com.aston4215.clark.R
import com.aston4215.clark.link.LinkService

/** Every notification's fixed id: drawn again under it, a notification replaces the one shown. */
object Ids {
    const val REPORTS = 1
    const val CRITICAL = 2
    const val CORE = 3
    const val STOP = 4
    const val APPROVALS = 5
    const val PLACES_OFF = 6
    const val CALL = 7
    const val MISSED_CALL = 8
    const val OUTAGE = 9 // the phone's own word: the Main Computer does not answer
    /**
     * The link service's own, the connection status and nothing else: with its channel off, Android drops what is
     * posted under this id and leaves the one shown before.
     */
    const val LINK = 100
    const val SIGNED_OUT = 101
    const val TALK = 102
    const val UPDATE = 103
}

/**
 * The notification channels. Their ids never change: the owner's settings of a channel stay with its id, a renamed one
 * would start from the defaults.
 */
object Channels {
    const val REPORTS = "reports"
    const val REPORTS_HIGH = "reports_high"
    /**
     * Not "emergency": a channel's sound is fixed once it exists, and the alarm's is now the app's own (`AlarmTone`).
     */
    const val CRITICAL = "emergency_alarm"
    private const val CRITICAL_OLD = "emergency"
    /** The critical while its full-screen alarm is up: no heads-up over it. */
    const val CRITICAL_SCREEN = "emergency_alarm_screen"
    const val CORE = "core"
    const val STOP = "stop"
    const val APPROVALS = "approvals"
    /** The fixed connection status alone, so that the owner can turn off just that (D-HO). */
    const val LINK = "link"
    const val UPDATE = "update"
    const val TALK = "talk"
    const val SIGNED_OUT = "signed_out"
    /** Not "call_ring", whose sound was the channel's: a channel's sound is fixed once it exists. */
    const val CALL_RING = "call_ringing"
    private const val CALL_RING_OLD = "call_ring"
    /** The ringing call while its full-screen ring screen is up: no heads-up over it. */
    const val CALL_SCREEN = "call_ringing_screen"
    const val CALL_TALK = "call_talk"
    const val MISSED_CALL = "call_missed"

    /** Once per process (`ClarkApp`); creating an existing channel keeps the owner's settings of it. */
    fun create(context: Context) {
        val manager = context.getSystemService(NotificationManager::class.java)
        fun channel(id: String, name: String, importance: Int, description: String) =
            NotificationChannel(id, name, importance).apply { this.description = description }
        manager.deleteNotificationChannel(CRITICAL_OLD)
        manager.deleteNotificationChannel(CALL_RING_OLD)
        manager.createNotificationChannels(
            listOf(
                channel(REPORTS, "Reports", NotificationManager.IMPORTANCE_DEFAULT, "New reports from Clark"),
                channel(REPORTS_HIGH, "High reports", NotificationManager.IMPORTANCE_HIGH, "New reports marked high"),
                critical(manager),
                channel(
                    CRITICAL_SCREEN,
                    "Critical reports on screen",
                    NotificationManager.IMPORTANCE_LOW,
                    "A critical report while its alarm screen is up",
                ),
                channel(
                    CORE,
                    "Clark Core",
                    NotificationManager.IMPORTANCE_DEFAULT,
                    "Clark Core not responding, and place alerts that stopped working",
                ),
                channel(STOP, "Emergency stop", NotificationManager.IMPORTANCE_HIGH, "While the emergency stop is on"),
                channel(
                    APPROVALS,
                    "Approvals",
                    NotificationManager.IMPORTANCE_HIGH,
                    "Actions waiting for your approval",
                ),
                // LOW: Android raises a foreground service's channel to it anyway
                channel(
                    LINK,
                    "Connection status",
                    NotificationManager.IMPORTANCE_LOW,
                    "The fixed \"Clark connected\" notification. Turned off, Clark stays connected and every other " +
                        "notification still comes",
                ),
                channel(
                    UPDATE,
                    "Update needed",
                    NotificationManager.IMPORTANCE_LOW,
                    "Clark cannot connect until this app or the Main PC is updated",
                ),
                channel(
                    TALK,
                    "Talking to Clark",
                    NotificationManager.IMPORTANCE_LOW,
                    "A conversation with Clark on this phone",
                ),
                channel(
                    SIGNED_OUT,
                    "Signed out",
                    NotificationManager.IMPORTANCE_DEFAULT,
                    "This phone was signed out of Clark",
                ),
                // Silent: CallService rings (a channel's sound stops when the ring moves to CALL_SCREEN).
                channel(
                        CALL_RING,
                        context.getString(R.string.call_channel),
                        NotificationManager.IMPORTANCE_HIGH,
                        "Calls from Clark",
                    )
                    .apply { setSound(null, null) },
                channel(
                    CALL_SCREEN,
                    "Calls on screen",
                    NotificationManager.IMPORTANCE_LOW,
                    "A call from Clark while its ring screen is up",
                ),
                channel(
                    CALL_TALK,
                    context.getString(R.string.call_talk_channel),
                    NotificationManager.IMPORTANCE_LOW,
                    "A call with Clark in progress",
                ),
                channel(
                    MISSED_CALL,
                    "Missed calls",
                    NotificationManager.IMPORTANCE_DEFAULT,
                    "Calls from Clark you missed",
                ),
            )
        )
    }

    /**
     * The critical reports' alarm. Bypassing Do Not Disturb takes effect only once the owner allowed its access:
     * `Notifications` creates it again on every draw, so a later grant reaches the channel too.
     */
    fun critical(manager: NotificationManager) =
        NotificationChannel(CRITICAL, "Critical reports", NotificationManager.IMPORTANCE_HIGH).apply {
            description = "A critical report: an alarm that repeats until it is read"
            setSound(null, null) // AlarmTone sounds it: a channel's sound is muted in silent ringer mode
            setBypassDnd(manager.isNotificationPolicyAccessGranted)
        }
}

/** The notifications' colour (board A-35's action text). */
val CLARK_COLOR = 0xFF9DB8FF.toInt()

/**
 * Whether Android would show a full-screen intent only as a heads-up, so Clark opens the screen itself: while the phone
 * is unlocked and in use, or always without the full-screen access. A watch shows no full-screen notification at all.
 */
fun Context.opensItself(): Boolean {
    val inUse =
        getSystemService(PowerManager::class.java).isInteractive &&
            !getSystemService(KeyguardManager::class.java).isKeyguardLocked
    return Form.WATCH || inUse || !getSystemService(NotificationManager::class.java).canUseFullScreenIntent()
}

/**
 * How long a screen Clark opens itself has to come up. Its notification waits on the quiet channel meanwhile: a
 * heads-up shown once stays over the screen for a while even when its notification moves to the quiet channel.
 */
const val SCREEN_WAIT_MS = 2_000L

/**
 * Opens `screen` when `opensItself`. Android allows that only while Clark may start activities from the background (the
 * app in front, or Phone Use's accessibility service on; on a watch SYSTEM_ALERT_WINDOW); otherwise no screen comes,
 * and the caller shows the heads-up after `SCREEN_WAIT_MS`.
 */
fun Context.openOverHeadsUp(screen: Class<*>, extras: Intent.() -> Unit = {}) {
    // Clark holding the device would lie over the buttons, or lock them: the first touch must answer.
    LinkService.takeBack?.invoke(false)
    val access = getSystemService(NotificationManager::class.java).canUseFullScreenIntent()
    if (!access && !Form.WATCH)
        Log.w("clark.notify", "no full-screen access: Settings > Apps > Clark > Full screen notifications")
    if (opensItself())
        runCatching { startActivity(Intent(this, screen).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK).apply(extras)) }
}

/**
 * A full-screen alarm or ring screen left view: true when the owner left it (Home, Recents), false when the screen only
 * went off. Only then does its notification go back to the loud channel: going back with the screen off would fire the
 * full-screen intent again and turn the screen on.
 */
fun Context.leftScreen() = getSystemService(PowerManager::class.java).isInteractive

/** A full-screen alarm or ring screen is in view, and not on its way out. */
fun ComponentActivity?.inView() =
    this != null && !isFinishing && lifecycle.currentState.isAtLeast(Lifecycle.State.STARTED)

/** A notification on `channel` with Clark's mark as its small icon, in Clark's colour. */
fun Context.clarkBuilder(channel: String): Notification.Builder =
    Notification.Builder(this, channel).setSmallIcon(R.drawable.ic_clark).setColor(CLARK_COLOR)
