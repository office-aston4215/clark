package com.aston4215.clark.notify

import android.app.Notification
import android.app.NotificationManager
import android.app.RemoteInput
import android.content.ComponentName
import android.content.Context
import android.content.Intent
import android.os.Bundle
import android.os.Environment
import android.service.notification.NotificationListenerService
import android.service.notification.StatusBarNotification
import android.util.Log
import com.aston4215.clark.FileRequest
import com.aston4215.clark.Form
import com.aston4215.clark.HealthMeasure
import com.aston4215.clark.LinkMessage
import com.aston4215.clark.LocationRequest
import com.aston4215.clark.NotificationDismiss
import com.aston4215.clark.NotificationReply
import com.aston4215.clark.NotificationResult
import com.aston4215.clark.NotificationsShown
import com.aston4215.clark.PhoneNotification
import com.aston4215.clark.files.PhoneFiles
import com.aston4215.clark.link.LinkService
import com.aston4215.clark.link.Outbox
import com.aston4215.clark.link.writeSynced
import com.aston4215.clark.state.PhoneLocation
import java.io.File
import java.time.Instant
import java.util.concurrent.ExecutorService
import java.util.concurrent.Executors
import java.util.concurrent.RejectedExecutionException
import kotlin.concurrent.thread

private const val TAG = "clark.notifications"

/**
 * The server stores keys and texts without NUL and with a lone surrogate turned into "?" (`_storable` in
 * device_link/server.py); a request's key is matched against keys stripped the same way.
 */
fun storable(text: String): String {
    val out = StringBuilder(text.length)
    var i = 0
    while (i < text.length) {
        val c = text[i]
        when {
            c == '\u0000' -> {}
            c.isHighSurrogate() && i + 1 < text.length && text[i + 1].isLowSurrogate() -> {
                out.append(c).append(text[i + 1])
                i++
            }
            c.isSurrogate() -> out.append('?')
            else -> out.append(c)
        }
        i++
    }
    return out.toString()
}

/** `remoteInputs` sizes of a notification's actions: it can be replied to when one action takes a RemoteInput. */
fun canReply(remoteInputCounts: List<Int>) = remoteInputCounts.any { it > 0 }

/** Not sent: the app's own, an ongoing one (music, a download, a call) and a group summary (its children are sent). */
private fun skipped(pkg: String, own: String, flags: Int) =
    pkg == own || flags and (Notification.FLAG_ONGOING_EVENT or Notification.FLAG_GROUP_SUMMARY) != 0

/**
 * One notification as the contract's message; null for one that is not sent ([skipped]). Text: the big text when there
 * is one.
 */
fun toMessage(
    seq: Int,
    key: String,
    pkg: String,
    own: String,
    label: String,
    title: CharSequence?,
    bigText: CharSequence?,
    text: CharSequence?,
    postTimeMs: Long,
    canReply: Boolean,
    flags: Int,
): PhoneNotification? {
    if (skipped(pkg, own, flags)) return null
    return PhoneNotification(
        seq,
        key,
        pkg,
        label,
        title?.toString().orEmpty(),
        bigText?.takeIf { it.isNotEmpty() }?.toString() ?: text?.toString().orEmpty(),
        Instant.ofEpochMilli(postTimeMs).toString(),
        canReply,
    )
}

/** A plain, short `detail` for a failure: the kind of the exception only (its message may quote another app). */
fun failed(what: String, e: Exception) = "$what failed (${e::class.simpleName})."

/** F26: the last content sent per key; an app's repeated post of the same content is not sent again. In memory. */
class Seen {
    private val last = HashMap<String, List<Any>>()

    @Synchronized
    fun fresh(key: String, m: PhoneNotification): Boolean {
        val content = listOf(m.postedAt, m.title, m.text, m.canReply)
        if (last[key] == content) return false
        last[key] = content
        return true
    }

    @Synchronized
    fun removed(key: String) {
        last.remove(key)
    }

    @Synchronized fun clear() = last.clear()
}

/** The keys the server takes as shown, to tell it only when one of them is gone. Used on one thread. */
class OnServer {
    private var there = emptySet<String>()

    fun posted(key: String) {
        there = there + key
    }

    /** Whether a key the server has is not in [active], which it is told next. */
    fun gone(active: Set<String>): Boolean = (!active.containsAll(there)).also { there = active }
}

/**
 * The request ids this phone has answered, with when (a small file; entries end with the notification's 3 days). An id
 * is written before the caller acts: a crash between the two loses a reply at worst, never sends one twice.
 */
class Answered(private val file: File, private val now: () -> Long = System::currentTimeMillis) {
    private val ids = LinkedHashMap<String, Long>()

    init {
        runCatching {
            file.readLines().forEach { line -> line.split(' ').let { if (it.size == 2) ids[it[0]] = it[1].toLong() } }
        }
    }

    /**
     * True the first time `request` is seen (and it is now on disk); false for a repeat. Throws when it cannot be
     * stored.
     */
    @Synchronized
    fun first(request: String): Boolean {
        java.util.UUID.fromString(request) // request ids are UUIDs: nothing else is written to the file
        require(request.length == 36)
        val t = now()
        ids.values.removeAll { t - it > LIFE_MS }
        if (request in ids) return false
        ids[request] = t
        try {
            writeSynced(file, ids.entries.joinToString("\n") { e -> "${e.key} ${e.value}" }.toByteArray())
        } catch (e: Exception) {
            File(file.path + ".tmp").delete()
            ids.remove(request) // not recorded, so not acted on
            throw e
        }
        return true
    }

    companion object {
        const val LIFE_MS = 3L * 24 * 3600 * 1000 // D-DJ: a notification lives 3 days on the server
    }
}

/**
 * Posts every notification except Clark's own through the outbox (the owner turns on "Notification access"; without it
 * this service never runs and nothing is sent). `current` is the connected listener, for the link's asks.
 */
class PhoneNotifications : NotificationListenerService() {
    private val seen = Seen()
    private val shown = OnServer() // the worker's
    // One thread, in order: the label lookup and the outbox write (an fsync) must not run on the main thread.
    private val worker by lazy { Executors.newSingleThreadExecutor() } // shut down only in onDestroy

    override fun onListenerConnected() {
        current = this
        runCatching { activeNotifications?.forEach(::ring) } // one that rings already
        later { tellShown(always = true) } // what went while unbound was not seen
        LinkService.startIfSignedIn(
            this,
            LinkService.CAPABILITIES_CHECK,
        ) // the access was just granted: reconnect with it
    }

    override fun onListenerDisconnected() {
        if (current === this) current = null
        seen.clear() // removals while unbound are not seen
        Rings.noNotices()
    }

    override fun onDestroy() {
        if (current === this) current = null
        worker.shutdown()
        super.onDestroy()
    }

    private fun later(block: () -> Unit) {
        try {
            worker.execute {
                try {
                    block()
                } catch (e: Exception) {
                    Log.w(TAG, "a notification was not handled: ${e::class.simpleName}")
                } // never the content
            }
        } catch (e: RejectedExecutionException) {
            // the listener is shutting down
        }
    }

    /** Clark's own ring and alarm make way by themselves (`openOverHeadsUp`). */
    private fun ring(sbn: StatusBarNotification) {
        if (sbn.packageName != packageName) Rings.notice(sbn.key, sbn.notification)
    }

    override fun onNotificationPosted(sbn: StatusBarNotification) {
        ring(sbn)
        try { // read on the callback's thread: the extras belong to it
            val n = sbn.notification
            val extras = n.extras
            val key = storable(sbn.key)
            val pkg = sbn.packageName
            val title = extras.getCharSequence(Notification.EXTRA_TITLE)
            val big = extras.getCharSequence(Notification.EXTRA_BIG_TEXT)
            val text = extras.getCharSequence(Notification.EXTRA_TEXT)
            val reply = canReply((n.actions ?: emptyArray()).map { it.remoteInputs?.size ?: 0 })
            val time = sbn.postTime
            val flags = n.flags
            later { // toMessage drops Clark's own
                val message =
                    toMessage(0, key, pkg, packageName, label(pkg), title, big, text, time, reply, flags)
                        ?: return@later
                shown.posted(key)
                if (seen.fresh(key, message)) Outbox.open(applicationContext).send { seq -> message.copy(seq = seq) }
            }
        } catch (e: Exception) {
            Log.w(TAG, "a notification was not read: ${e::class.simpleName}")
        }
    }

    override fun onNotificationRemoved(sbn: StatusBarNotification) {
        Rings.notice(sbn.key, null)
        val key = storable(sbn.key)
        later {
            seen.removed(key)
            tellShown()
        }
    }

    /** Tells the server which notifications are up when one it has is gone, or [always]. On the worker. */
    private fun tellShown(always: Boolean = false) {
        val up = activeNotifications ?: return
        val keys =
            up.filterNot { skipped(it.packageName, packageName, it.notification.flags) }
                .map { storable(it.key) }
                .toSet()
        if (shown.gone(keys) || always) {
            Outbox.open(applicationContext).send { seq -> NotificationsShown(seq, keys.toList()) }
        }
    }

    private fun label(pkg: String): String = runCatching {
        packageManager.getApplicationLabel(packageManager.getApplicationInfo(pkg, 0)).toString()
    }
        .getOrDefault(pkg)

    private fun find(key: String): StatusBarNotification? = activeNotifications?.firstOrNull { storable(it.key) == key }

    /**
     * Null on success, else the English `detail`. `record` stores the request id and says whether it was new; it runs
     * only once there is something to act on, and before the act.
     */
    fun reply(key: String, text: String, record: () -> Boolean): String? =
        try {
            val sbn = find(key)
            val action = sbn?.notification?.actions?.firstOrNull { !it.remoteInputs.isNullOrEmpty() }
            when {
                sbn == null -> NO_SUCH
                action == null -> "This notification cannot be replied to."
                !record() -> DUPLICATE
                else -> {
                    val inputs = action.remoteInputs
                    val results = Bundle().apply { inputs.forEach { putCharSequence(it.resultKey, text) } }
                    val intent = Intent()
                    RemoteInput.addResultsToIntent(inputs, intent, results)
                    action.actionIntent.send(this, 0, intent)
                    null
                }
            }
        } catch (e: Exception) {
            failed("Reply", e)
        }

    fun dismiss(key: String, record: () -> Boolean): String? =
        try {
            val sbn = find(key)
            when {
                sbn == null -> NO_SUCH
                !record() -> DUPLICATE
                else -> {
                    cancelNotification(sbn.key)
                    null
                }
            }
        } catch (e: Exception) {
            failed("Dismiss", e)
        }

    companion object {
        const val NO_SUCH = "No such notification."
        const val DUPLICATE = "duplicate"
        const val OFF = "Notification access is off on this device."
        @Volatile
        var current: PhoneNotifications? = null
            private set

        /** Whether the owner turned "Notification access" on. */
        fun enabled(context: Context): Boolean =
            context
                .getSystemService(NotificationManager::class.java)
                .isNotificationListenerAccessGranted(ComponentName(context, PhoneNotifications::class.java))
    }
}

/** The link's asks: reply, dismiss, location, files and a heart rate; each is answered by a queued message. */
class PhoneAsks(context: Context, private val outbox: Outbox, private val log: (String) -> Unit) {
    private val app = context.applicationContext

    private companion object {
        // two workers, daemon: a file request can take long, and a new thread for each would pile up
        val fileWorkers: ExecutorService =
            Executors.newFixedThreadPool(2) { r -> Thread(r, "clark-files").apply { isDaemon = true } }
    }

    private val answered by lazy { Answered(File(app.noBackupFilesDir, "answered.txt")) }

    fun handle(message: LinkMessage) {
        when (message) {
            is NotificationReply ->
                act(message.request) { l, record -> l.reply(storable(message.key), message.text, record) }
            is NotificationDismiss -> act(message.request) { l, record -> l.dismiss(storable(message.key), record) }
            is LocationRequest ->
                thread(name = "clark-location") {
                    val answer = runCatching {
                        PhoneLocation.fix(app)
                    }
                        .getOrElse { // never the coordinates
                            log("location failed: ${it::class.simpleName}")
                            null to true
                        }
                    outbox.send { seq -> PhoneLocation.answer(seq, message.request, answer.second, answer.first) }
                }
            is FileRequest ->
                fileWorkers.execute {
                    // worked out first: the outbox's lock is held only to number and store the answer
                    val result = PhoneFiles.answer(0, message, Environment.isExternalStorageManager())
                    outbox.send { seq -> result.copy(seq = seq) }
                }
            is HealthMeasure -> Form.measure(app, message.request, outbox)
            else -> {}
        }
    }

    private fun result(request: String, ok: Boolean, detail: String?) = outbox.send { seq ->
        NotificationResult(seq, request, ok, detail)
    }

    /** The listener records the id (`record`) just before it acts, and only when there is something to act on. */
    private fun act(request: String, block: (PhoneNotifications, () -> Boolean) -> String?) {
        val listener = PhoneNotifications.current ?: return result(request, false, PhoneNotifications.OFF)
        val detail =
            try {
                block(listener) { answered.first(request) }
            } catch (e: Exception) {
                failed("Reply or dismiss", e)
            }
        result(request, detail == null, detail)
    }
}
