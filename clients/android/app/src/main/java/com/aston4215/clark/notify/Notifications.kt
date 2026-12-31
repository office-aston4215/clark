package com.aston4215.clark.notify

import android.app.Notification
import android.app.NotificationManager
import android.app.PendingIntent
import android.content.ComponentName
import android.content.Context
import android.content.Intent
import android.os.Bundle
import android.os.Handler
import android.os.Looper
import android.service.quicksettings.TileService
import android.util.Log
import androidx.activity.ComponentActivity
import androidx.activity.compose.setContent
import com.aston4215.clark.About
import com.aston4215.clark.ApprovalItem
import com.aston4215.clark.Call
import com.aston4215.clark.Critical
import com.aston4215.clark.Form
import com.aston4215.clark.NotifyState
import com.aston4215.clark.R
import com.aston4215.clark.Reports
import com.aston4215.clark.StopTileService
import com.aston4215.clark.link.LINK_URL
import com.aston4215.clark.link.LinkService
import com.aston4215.clark.link.SessionStore
import com.aston4215.clark.link.writeSynced
import com.aston4215.clark.ui.ClarkTheme
import com.aston4215.clark.ui.UiActivity
import com.aston4215.clark.ui.darkEdgeToEdge
import com.aston4215.clark.ui.mainHost
import com.aston4215.clark.ui.summaryText
import com.aston4215.clark.voice.CallService
import com.aston4215.clark.voice.RING_SECONDS
import com.aston4215.clark.wire
import java.io.File
import java.time.Instant
import java.time.OffsetDateTime
import java.time.ZoneId
import java.time.format.DateTimeFormatter
import kotlinx.serialization.Serializable

/**
 * What was drawn last: only what deciding the next drawing needs, never a text (D-BR: a push carries counts and ids,
 * never texts; the texts come over the socket). `full`: from the socket. `criticalFull`/`approvalsFull`: the drawn text
 * is the socket's. `approvalId`: the oldest approval drawn, when it came from the socket.
 */
@Serializable
data class Shown(
    val version: Long,
    val full: Boolean,
    val reports: Reports,
    val criticalId: String?,
    val criticalFull: Boolean,
    val coreDown: Boolean = false,
    val stop: Boolean = false,
    val approvals: Int = 0,
    val approvalsFull: Boolean = false,
    val approvalId: String? = null,
)

/**
 * Kept in noBackupFilesDir across processes, for one signed-in user on one device-link (`user`, `url`). It holds ids
 * and counts only, never a text (D-BR):
 * - `drawn`: a cold FCM start compares against it, so a new item still sounds and an older version is ignored.
 * - `read`: reads made on this phone (critical ids). They count as read here until the server's state no longer lists
 *   them, for drawing only: the reads themselves wait in the persistent `Outbox`.
 */
@Serializable
data class Saved(
    val user: String? = null,
    val url: String = LINK_URL,
    val drawn: Shown? = null,
    val read: Set<String> = emptySet(),
) {
    /** Another account or another server: its versions and reads mean nothing here. */
    fun forUser(user: String?, url: String = LINK_URL) =
        when {
            user != this.user -> Saved(user, url)
            url == this.url -> this
            mainHost(url) != null && mainHost(url) == mainHost(this.url) -> copy(url = url) // its former address
            else -> Saved(user, url)
        }

    /** After a full state: a critical id leaves `read` once the state no longer lists it. */
    fun pruned(state: NotifyState) =
        copy(read = read.filterTo(mutableSetOf()) { id -> state.critical.any { it.id == id } })
}

/**
 * What a process works from: the file's state (`stored`, null when none or unreadable) for the signed-in `user`. A
 * passing store read error leaves the user unknown: the file's state is used as is, never reset, so a later save cannot
 * wipe its drawn state or unsent reads; with no file either, null: nothing derived from it may be stored.
 */
fun working(stored: Saved?, user: Result<String?>): Saved? =
    if (user.isSuccess) (stored ?: Saved()).forUser(user.getOrNull()) else stored

sealed interface Step {
    data object Keep : Step

    data object Cancel : Step

    /** Posted with the same id, so it replaces the one shown. `alert`: something new in it sounds again. */
    data class Draw(val alert: Boolean) : Step
}

/** `alarm`: the critical to draw, from the incoming state. */
data class Plan(
    val shown: Shown,
    val reports: Step,
    val critical: Step,
    val core: Step,
    val alarm: Critical?,
    val stop: Step = Step.Cancel,
    val approvals: Step = Step.Cancel,
)

/**
 * What to change so the screen shows `state` (the socket's when `full`, else a push's), given what was drawn. An older
 * version is ignored (not the first state after a welcome: a reset database restarts the versions); so is the same
 * version again, unless it is the socket's full text over a push's. One critical notification shows the newest unread
 * one: reading it brings up the one before, with its own alarm. Reads made here (`read`) count as done until the
 * server's state agrees. A new critical always sounds; nothing drawn before means no forced alert for the others
 * (setOnlyAlertOnce sounds only for one not shown). A critical never changes its text on the server, so its id decides;
 * a push's text of the drawn one is at most what is drawn, so only the socket's full text over a push's is drawn again.
 * `hold`: the app is in front, where the conversation reads the reports, so none is posted (it would only flash until
 * that read); they still count as drawn, so only a report arriving after the app leaves the front is posted.
 */
fun plan(
    state: NotifyState,
    full: Boolean,
    drawn: Shown?,
    read: Set<String> = emptySet(),
    first: Boolean = false,
    hold: Boolean = false,
): Plan? {
    if (
        !first &&
            drawn != null &&
            (state.version < drawn.version || state.version == drawn.version && (!full || drawn.full))
    )
        return null
    val reports = state.reports
    val alarm = state.critical.lastOrNull { it.id !in read }
    val same = alarm != null && alarm.id == drawn?.criticalId
    val critical =
        when {
            alarm == null -> Step.Cancel
            !same -> Step.Draw(alert = true)
            full && !drawn.criticalFull -> Step.Draw(alert = false)
            else -> Step.Keep
        }
    fun flag(on: Boolean, before: Boolean?) =
        when {
            !on -> Step.Cancel
            before == null -> Step.Draw(alert = false)
            else -> if (before) Step.Keep else Step.Draw(alert = true)
        }
    val core = flag(state.coreDown, drawn?.coreDown)
    val stop = flag(state.stop, drawn?.stop)
    val waiting = state.approvals.size
    val oldest = state.approvals.firstOrNull()?.id?.ifEmpty { null } // a push's placeholders have no id
    val approvals =
        when {
            waiting == 0 -> Step.Cancel
            drawn == null || waiting != drawn.approvals -> Step.Draw(alert = drawn != null && waiting > drawn.approvals)
            full && (!drawn.approvalsFull || oldest != drawn.approvalId) -> Step.Draw(alert = false)
            else -> Step.Keep
        }
    val shown =
        Shown(
            state.version,
            full,
            reports,
            alarm?.id,
            criticalFull = if (critical == Step.Keep) drawn!!.criticalFull else full,
            coreDown = state.coreDown,
            stop = state.stop,
            approvals = waiting,
            approvalsFull = if (approvals == Step.Keep) drawn!!.approvalsFull else full,
            approvalId = if (approvals == Step.Keep) drawn!!.approvalId else oldest.takeIf { full },
        )
    val sameThrough = reports.through != null && reports.through == drawn?.reports?.through
    return Plan(
        shown,
        reports =
            when {
                reports.count == 0 || hold -> Step.Cancel
                drawn != null && reports.count == drawn.reports.count && sameThrough -> Step.Keep
                else -> Step.Draw(alert = drawn != null && !sameThrough)
            },
        critical = critical,
        core = core,
        alarm = alarm,
        stop = stop,
        approvals = approvals,
    )
}

/** The fixed text of a critical drawn from a push, which carries none; the socket's full state replaces it. */
const val CRITICAL_PUSH_BODY = "Critical report"

/** A report with high priority draws on the loud channel. */
fun reportsChannel(reports: Reports) = if (reports.high > 0) Channels.REPORTS_HIGH else Channels.REPORTS

/**
 * What the oldest approval asks, in words with every argument (Approve is on the same notification), or null from a
 * push (placeholders without an id: the count only).
 */
fun approvalsBody(items: List<ApprovalItem>): String? =
    items.firstOrNull()?.takeIf { it.id.isNotEmpty() }?.summary?.let(::summaryText)

/** Board A-35: "Approval needed · <agent>", "3 approvals needed · <agent>"; a push has no agent. */
fun approvalsTitle(items: List<ApprovalItem>): String {
    val agent = items.firstOrNull()?.agent?.ifEmpty { null }?.let { " · $it" } ?: ""
    return (if (items.size == 1) "Approval needed" else "${items.size} approvals needed") + agent
}

/** "1 new report", "3 new reports", "2 high reports": the notification's and the ring screen's words. */
fun reportsCount(count: Int, kind: String = "new"): String =
    if (count == 1) "1 $kind report" else "$count $kind reports"

/** Board A-35: "3 new reports", with " · 2 high" when some are high. */
fun reportsTitle(reports: Reports): String =
    reportsCount(reports.count) + if (reports.high > 0) " · ${reports.high} high" else ""

/** A contract time (ISO 8601) as epoch ms for the notification's time; null when absent (a push's placeholder). */
fun epochMs(time: String): Long? = runCatching { OffsetDateTime.parse(time).toInstant().toEpochMilli() }.getOrNull()

/** A critical's text as board A-32 draws it: the first line the title, the rest (if any) under it. */
fun criticalText(body: String): Pair<String, String?> {
    val lines = body.trim().split('\n', limit = 2)
    return lines[0].trim() to lines.getOrNull(1)?.trim()?.ifEmpty { null }
}

/**
 * The notifier's FCM data (core/src/clark/notifier/state.py `push_data`, no free text: D-BR) as a state: its newest
 * critical (with the fixed text), the approvals, the stop and the call. The call carries no ring_until: a ringing one
 * rings `RING_SECONDS` from `now`.
 */
fun pushState(data: Map<String, String>, now: Instant = Instant.now()): NotifyState {
    fun text(key: String) = data.getValue(key).ifEmpty { null }
    return NotifyState(
        version = data.getValue("version").toLong(),
        reports = Reports(data.getValue("reports").toInt(), data.getValue("high").toInt(), text("reports_through")),
        critical = listOfNotNull(text("critical_id")?.let { Critical(it, CRITICAL_PUSH_BODY, "") }),
        stop = data.getValue("stop") == "1",
        approvals =
            List(data.getValue("approvals").toInt()) {
                ApprovalItem("", "", "", "")
            }, // a push carries their count only
        coreDown = data.getValue("core_down") == "1",
        home = null, // not in a push: the home geofence follows the socket's state only
        call =
            text("call_id")?.let {
                Call(it, data.getValue("call_state"), now.plusSeconds(RING_SECONDS).toString(), null)
            },
    )
}

/**
 * Draws the notification state from both paths, the socket's `notify` and FCM: reports, the critical alarm, Core being
 * down, the emergency stop and the waiting approvals, each replaced in place under its fixed id (`Ids`).
 */
object Notifications {
    /** The app (UiActivity) is resumed: reports are not posted meanwhile (`plan`'s `hold`). */
    @Volatile var uiInFront = false

    private const val TAG = "clark.notify"
    private var saved: Saved? = null // loaded from the file on first use in this process
    private var alarm: Critical? = null // the critical drawn by this process, with its text (never stored)
    private var blind = false // the user is unknown and no file was read: `save` stores nothing
    private var screenUp =
        false // the alarm screen is up, or was just opened: the critical goes on the quiet channel, no heads-up over it

    private fun saved(context: Context): Saved =
        saved
            ?: run {
                val user = runCatching { SessionStore(context).load()?.userId }
                val stored =
                    try {
                        wire.decodeFromString(Saved.serializer(), file(context).readText())
                    } catch (e: Exception) { // none yet, or unreadable: nothing drawn, nothing read
                        null
                    }
                val state = working(stored, user)
                blind = state == null
                // A passing store error: the user is unknown, so this is not kept and the next call reads again.
                if (user.isSuccess) saved = state
                state ?: Saved()
            }

    private fun save(context: Context, new: Saved) {
        if (blind) return // derived from an unknown user and no file: it must not overwrite one
        saved = new
        try {
            writeSynced(file(context), wire.encodeToString(Saved.serializer(), new).toByteArray())
        } catch (e: Exception) { // this process still has it in memory
            Log.w(TAG, "the drawn notification state was not stored: ${e::class.simpleName}")
        }
    }

    private fun file(context: Context) = File(context.noBackupFilesDir, "notifications.json")

    /**
     * Place and home alerts do not work (Play services refused the geofences): shown on the Core channel until the next
     * registration succeeds. Local only: the contract has no device-problem message.
     */
    fun placesOff(context: Context, off: Boolean) {
        val manager = context.getSystemService(NotificationManager::class.java)
        if (!off) return manager.cancel(Ids.PLACES_OFF)
        manager.notify(
            Ids.PLACES_OFF,
            context
                .clarkBuilder(Channels.CORE)
                .setContentTitle("Place alerts are off")
                .setContentText("Google Play services refused the geofences")
                .setOnlyAlertOnce(true)
                .build(),
        )
    }

    /** A sign-in, or a session that ended: what was drawn and read belonged to the session before. */
    @Synchronized
    fun forget(context: Context) {
        saved = null
        alarm = null
        file(context).delete()
        val manager = context.getSystemService(NotificationManager::class.java)
        listOf(Ids.REPORTS, Ids.CRITICAL, Ids.CORE, Ids.STOP, Ids.APPROVALS, Ids.PLACES_OFF, Ids.MISSED_CALL)
            .forEach(manager::cancel)
        alarmOff(context)
        CriticalActivity.close()
    }

    @Synchronized
    fun show(context: Context, state: NotifyState, full: Boolean, first: Boolean = false) {
        val current = saved(context)
        // The call goes by the version alone (an older state must not ring again), not by whether the drawing changes.
        val drawn = current.drawn
        if (first || drawn == null || state.version >= drawn.version) {
            CallService.apply(context, state.call, push = !full)
            missedCall(context, state.call, full)
        }
        val plan = plan(state, full, drawn, current.read, first, hold = uiInFront) ?: return
        val manager = context.getSystemService(NotificationManager::class.java)
        manager.createNotificationChannel(Channels.critical(manager)) // a DND access granted since reaches the channel
        fun apply(id: Int, step: Step, build: (Boolean) -> Notification) =
            when (step) {
                Step.Keep -> Unit
                Step.Cancel -> manager.cancel(id)
                is Step.Draw -> manager.notify(id, build(step.alert))
            }
        apply(Ids.REPORTS, plan.reports) { reports(context, plan.shown.reports, it) }
        if ((plan.critical as? Step.Draw)?.alert == true && !CriticalActivity.inView()) {
            screenUp = context.opensItself()
            val app = context.applicationContext
            if (screenUp)
                Handler(Looper.getMainLooper())
                    .postDelayed({ if (!CriticalActivity.inView()) criticalScreen(app, false) }, SCREEN_WAIT_MS)
        }
        apply(Ids.CRITICAL, plan.critical) { critical(context, plan.alarm!!, it).also { alarm = plan.alarm } }
        apply(Ids.CORE, plan.core) { core(context, it) }
        apply(Ids.STOP, plan.stop) { stop(context, it) }
        apply(Ids.APPROVALS, plan.approvals) { approvals(context, state.approvals, it) }
        if (plan.critical is Step.Draw) alarmOn(context) // until it is read: Keep goes on with the one sounding
        if ((plan.critical as? Step.Draw)?.alert == true) context.openOverHeadsUp(CriticalActivity::class.java)
        if (plan.critical == Step.Cancel) {
            alarm = null
            alarmOff(context)
            CriticalActivity.close()
        } // read on another device
        // A push lists only the newest critical and no reports: only the socket's full state prunes the reads.
        save(context, (if (full) current.pruned(state) else current).copy(drawn = plan.shown))
        if (!Form.WATCH && plan.shown.stop != current.drawn?.stop)
            runCatching { // the tile shows the new state
                TileService.requestListeningState(context, ComponentName(context, StopTileService::class.java))
            }
    }

    /** The stop state last drawn, for the tile; null before any state: unknown. */
    @Synchronized fun stopKnown(context: Context): Boolean? = saved(context).drawn?.stop

    /** The reports last drawn, for the ring screen's line; null before any state. */
    @Synchronized fun reportsKnown(context: Context): Reports? = saved(context).drawn?.reports

    /** The critical drawn by this process, for the full-screen alarm. */
    @Synchronized fun critical(context: Context): Critical? = alarm?.takeIf { it.id !in saved(context).read }

    /**
     * A tap or the alarm screen's button: gone at once and counted as gone by every later state until the server no
     * longer lists it, so a state sent before the read arrives never sounds it again.
     */
    @Synchronized
    fun read(context: Context, id: String) {
        val current = saved(context)
        save(context, current.copy(read = current.read + id))
        if (current.drawn?.criticalId == id) {
            context.getSystemService(NotificationManager::class.java).cancel(Ids.CRITICAL)
            alarmOff(context)
        }
    }

    /**
     * The alarm screen came up or the owner left it: the critical drawn moves channel (`screenUp`). Back on the loud
     * channel it alerts again, so its heads-up returns while it is unread.
     */
    @Synchronized
    fun criticalScreen(context: Context, up: Boolean) {
        if (screenUp == up) return
        screenUp = up
        val shown = critical(context) ?: return
        context
            .getSystemService(NotificationManager::class.java)
            .notify(Ids.CRITICAL, critical(context, shown, alert = !up))
    }

    /**
     * A critical repeats until read: the owner swiped the alarm away, so it is drawn again while it is still the one
     * shown (as clients/windows/src/clark/device/toast.py `dismissed`). Only the owner's dismissal sends this intent;
     * the app's own cancel and a tap do not, so the repeat can never spin by itself. A process started by the swipe has
     * no text (none is stored): it forgets the drawn id, and that the version was the socket's, so the state sent after
     * the welcome draws it again.
     */
    @Synchronized
    fun dismissed(context: Context, id: String) {
        val current = saved(context)
        if (current.drawn?.criticalId != id || id in current.read) return
        val critical = alarm?.takeIf { it.id == id }
        if (critical == null) {
            save(context, current.copy(drawn = current.drawn.copy(criticalId = null, full = false)))
            return
        }
        context
            .getSystemService(NotificationManager::class.java)
            .notify(Ids.CRITICAL, critical(context, critical, alert = true))
        alarmOn(context)
    }

    /** The watch vibrates too, over Do Not Disturb as the tone. */
    private fun alarmOn(context: Context) {
        AlarmTone.start()
        if (Form.WATCH) Buzz.on(context, "alarm")
    }

    private fun alarmOff(context: Context) {
        AlarmTone.stop()
        if (Form.WATCH) Buzz.off(context, "alarm")
    }

    private fun reports(context: Context, reports: Reports, alert: Boolean) =
        context
            .clarkBuilder(reportsChannel(reports))
            .setContentTitle(reportsTitle(reports))
            .setOnlyAlertOnce(!alert)
            .setAutoCancel(true)
            .setContentIntent(openApp(context)) // seen in the conversation, they are read
            .build()

    private fun critical(context: Context, critical: Critical, alert: Boolean): Notification {
        val (title, body) = criticalText(critical.body) // a push has only the fixed text, the socket's state redraws it
        val alarm =
            PendingIntent.getActivity(
                context,
                0,
                Intent(context, CriticalActivity::class.java),
                PendingIntent.FLAG_IMMUTABLE,
            )
        return context
            .clarkBuilder(if (screenUp) Channels.CRITICAL_SCREEN else Channels.CRITICAL)
            .setContentTitle(title)
            .apply { body?.let { setContentText(it).setStyle(Notification.BigTextStyle().bigText(it)) } }
            .apply { epochMs(critical.createdAt)?.let { setWhen(it).setShowWhen(true) } }
            .setCategory(Notification.CATEGORY_ALARM)
            .setOnlyAlertOnce(!alert)
            .setAutoCancel(true)
            .setContentIntent(LinkService.pending(context, LinkService.READ_CRITICAL, critical.id))
            .setDeleteIntent(LinkService.pending(context, LinkService.DISMISSED, critical.id))
            .setFullScreenIntent(alarm, true)
            .build()
    }

    private fun core(context: Context, alert: Boolean) =
        context
            .clarkBuilder(Channels.CORE)
            .setContentTitle(context.getString(R.string.core_down))
            .addAction(Notification.Action.Builder(null, "Open", openApp(context)).build())
            .setOnlyAlertOnce(!alert)
            .build()

    /**
     * A call that rang out and waits to ring again (`waiting`, as clients/windows/src/clark/device/overlay.py): "Missed
     * call from Clark" at the time it stopped ringing (the socket's ring_until; a push's is made up, so none), Call
     * back asks for a talk as the side key does. Any other call state takes it away.
     */
    private fun missedCall(context: Context, call: Call?, full: Boolean) {
        val manager = context.getSystemService(NotificationManager::class.java)
        if (call?.state != "waiting") return manager.cancel(Ids.MISSED_CALL)
        manager.notify(
            Ids.MISSED_CALL,
            context
                .clarkBuilder(Channels.MISSED_CALL)
                .setContentTitle("Missed call from Clark")
                .setContentText("Clark will call again.")
                .apply { if (full) epochMs(call.ringUntil)?.let { setWhen(it).setShowWhen(true) } }
                .setCategory(Notification.CATEGORY_MISSED_CALL)
                .setContentIntent(openApp(context))
                .addAction(
                    Notification.Action.Builder(
                            null,
                            "Call back",
                            LinkService.pending(context, LinkService.TALK, call.id),
                        )
                        .build()
                )
                .setOnlyAlertOnce(true)
                .build(),
        )
    }

    /** Board A-35's Open: the app, at the conversation, also when it stands on another page. */
    private fun openApp(context: Context) =
        PendingIntent.getActivity(
            context,
            1,
            Intent(context, Form.app)
                .putExtra(UiActivity.CHAT, true)
                .addFlags(
                    Intent.FLAG_ACTIVITY_NEW_TASK or Intent.FLAG_ACTIVITY_CLEAR_TOP or Intent.FLAG_ACTIVITY_SINGLE_TOP
                ),
            PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT,
        )

    private fun stop(context: Context, alert: Boolean) =
        context
            .clarkBuilder(Channels.STOP)
            .setContentTitle(context.getString(R.string.stop_on))
            .setContentText(context.getString(R.string.stop_clear_hint))
            .addAction(action(context, R.string.clear_stop, LinkService.CLEAR_STOP, ""))
            .setOngoing(true)
            .setOnlyAlertOnce(!alert)
            .build()

    /** From the socket the oldest's text and time with Approve and Decline; from a push the count only. */
    private fun approvals(context: Context, items: List<ApprovalItem>, alert: Boolean): Notification {
        val text = approvalsBody(items)
        return context
            .clarkBuilder(Channels.APPROVALS)
            .setContentTitle(approvalsTitle(items))
            .apply {
                if (text != null) {
                    setContentText(text).setStyle(Notification.BigTextStyle().bigText(text))
                    epochMs(items[0].createdAt)?.let { setWhen(it).setShowWhen(true) }
                    addAction(action(context, R.string.approve, LinkService.APPROVE, items[0].id))
                    addAction(action(context, R.string.decline, LinkService.DECLINE, items[0].id))
                }
            }
            .addAction(Notification.Action.Builder(null, "Open", openApp(context)).build())
            .setOnlyAlertOnce(!alert)
            .build()
    }

    /** An action that lowers safety or grants something: it needs the phone unlocked (setAuthenticationRequired). */
    private fun action(context: Context, title: Int, intent: String, value: String) =
        Notification.Action.Builder(
                null,
                context.getString(title),
                LinkService.pending(context, intent, value),
            )
            .setAuthenticationRequired(true)
            .build()
}

/**
 * The full-screen alarm over the lock screen (board A-32): the critical's text, Confirm and Dismiss only (owner). Both
 * read it; Confirm then asks for a talk with Clark, as the side key does (`Form.talk`).
 */
class CriticalActivity : ComponentActivity() {
    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        darkEdgeToEdge()
        open = this
        // Back does not dismiss a critical message: Confirm or Dismiss does (prototype CriticalActivity).
        onBackPressedDispatcher.addCallback(
            this,
            object : androidx.activity.OnBackPressedCallback(true) {
                override fun handleOnBackPressed() {}
            },
        )
        val critical = Notifications.critical(this) ?: return finish() // read meanwhile
        val (title, body) = criticalText(critical.body)
        val at = runCatching {
            OffsetDateTime.parse(critical.createdAt)
                .atZoneSameInstant(ZoneId.systemDefault())
                .format(DateTimeFormatter.ofPattern("HH:mm"))
        }
            .getOrNull() // a push's placeholder has no time
        fun read() {
            Notifications.read(this, critical.id) // at once: leaving the screen must not bring its heads-up back
            startForegroundService(LinkService.intent(this, LinkService.READ_CRITICAL, critical.id))
        }
        setContent {
            ClarkTheme {
                Form.Critical(
                    title,
                    body,
                    listOfNotNull("Clark", at).joinToString(" · "),
                    onConfirm = {
                        read()
                        Form.talk(this, About("critical", critical.id))
                        finish()
                    },
                    onDismiss = {
                        read()
                        finish()
                    },
                )
            }
        }
    }

    override fun onStart() {
        super.onStart()
        Notifications.criticalScreen(this, true)
    }

    override fun onStop() {
        if (!isChangingConfigurations && leftScreen())
            Notifications.criticalScreen(this, false) // not for a newer critical's recreate
        super.onStop()
    }

    /** A newer critical while this one is open: show that one. */
    override fun onNewIntent(intent: Intent) {
        super.onNewIntent(intent)
        recreate()
    }

    override fun onDestroy() {
        if (open === this) open = null
        super.onDestroy()
    }

    companion object {
        @Volatile private var open: CriticalActivity? = null

        fun inView() = open.inView()

        /** Signed out: the alarm must not stay over the lock screen. */
        fun close() {
            open?.let { it.runOnUiThread { it.finish() } }
        }
    }
}
