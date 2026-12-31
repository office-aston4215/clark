package com.aston4215.clark.link

import android.content.Context
import android.util.Log
import com.aston4215.clark.Ack
import com.aston4215.clark.Act
import com.aston4215.clark.Auth
import com.aston4215.clark.Bye
import com.aston4215.clark.ControlEnd
import com.aston4215.clark.ControlStart
import com.aston4215.clark.DeviceMessage
import com.aston4215.clark.EXPIRED
import com.aston4215.clark.EmergencyStop
import com.aston4215.clark.Fcm
import com.aston4215.clark.FileRequest
import com.aston4215.clark.FileResult
import com.aston4215.clark.Form
import com.aston4215.clark.Health
import com.aston4215.clark.HealthMeasure
import com.aston4215.clark.HealthResult
import com.aston4215.clark.HealthSample
import com.aston4215.clark.Hello
import com.aston4215.clark.LinkMessage
import com.aston4215.clark.LocationRequest
import com.aston4215.clark.Look
import com.aston4215.clark.NotificationDismiss
import com.aston4215.clark.NotificationReply
import com.aston4215.clark.Notify
import com.aston4215.clark.NotifyState
import com.aston4215.clark.OUTDATED
import com.aston4215.clark.Observe
import com.aston4215.clark.PROTOCOL
import com.aston4215.clark.Queued
import com.aston4215.clark.RECONNECT_FIRST_SECONDS
import com.aston4215.clark.RECONNECT_MAX_SECONDS
import com.aston4215.clark.REFRESH_MARGIN_SECONDS
import com.aston4215.clark.REFUSED
import com.aston4215.clark.SIGNED_OUT
import com.aston4215.clark.Say
import com.aston4215.clark.SayLocal
import com.aston4215.clark.State
import com.aston4215.clark.Stop
import com.aston4215.clark.TalkEnd
import com.aston4215.clark.TalkMoved
import com.aston4215.clark.TalkStart
import com.aston4215.clark.Tokens
import com.aston4215.clark.Welcome
import com.aston4215.clark.health.merged
import com.aston4215.clark.ui.API_HOST
import com.aston4215.clark.ui.AccessTokens
import com.aston4215.clark.ui.coreIsOlder
import com.aston4215.clark.wire
import java.io.File
import java.io.IOException
import java.util.concurrent.BlockingQueue
import java.util.concurrent.LinkedBlockingQueue
import java.util.concurrent.TimeUnit
import kotlinx.serialization.Serializable
import okhttp3.Request
import okhttp3.Response
import okhttp3.WebSocket
import okhttp3.WebSocketListener
import okio.ByteString
import okio.ByteString.Companion.toByteString

const val LINK_URL = "wss://$API_HOST/devices"
const val PING_SECONDS = 20L // a pong missing this long ends a half-open socket, as on the server side

/**
 * What this app offers (the capabilities of the hello): voice and control always; notifications while the listener
 * access is granted, location while "Location all the time" is, files while "All files access" is, health while its
 * data may be read. Read at every connect: a grant shows from the next connect on (the protocol has no message that
 * changes the capabilities of a live link).
 */
fun capabilities(
    notifications: Boolean,
    location: Boolean,
    files: Boolean = false,
    health: Boolean = false,
): List<String> =
    listOf("voice", "control") +
        listOfNotNull(
            "notifications".takeIf { notifications },
            "location".takeIf { location },
            "files".takeIf { files },
            "health".takeIf { health },
        )

/**
 * The link's state for the ongoing notification; OUTDATED, CORE_OUTDATED: device-link speaks a newer or an older
 * protocol (it retries).
 */
enum class LinkStatus {
    CONNECTED,
    CONNECTING,
    OUTDATED,
    CORE_OUTDATED,
}

/** Which side is the older one: device-link closes with its own protocol in the reason. */
fun outdated(reason: String): LinkStatus =
    if (coreIsOlder(reason, PROTOCOL)) LinkStatus.CORE_OUTDATED else LinkStatus.OUTDATED

/** True when a hello already went out with other capabilities than the phone offers now: the link must reconnect. */
fun capabilitiesChanged(advertised: List<String>?, offered: List<String>): Boolean =
    advertised != null && advertised != offered

/** What a socket reports, in order, on the link's thread. */
sealed interface Event {
    class Text(val text: String) : Event

    class Closed(val code: Int, val reason: String) : Event

    class Failed(val error: Throwable) : Event

    /** A binary message: an audio frame (`BinaryFrame`) of local TTS. */
    class Binary(val bytes: ByteArray) : Event

    /** The outbox has something to send. */
    object Wake : Event
}

/** The fields of `new` that are known and differ from `current`; null when nothing changed (StateDiffTest). */
fun changed(current: State, new: State): State? =
    State(
            screenOn = new.screenOn?.takeIf { it != current.screenOn },
            locked = new.locked?.takeIf { it != current.locked },
            earphones = new.earphones?.takeIf { it != current.earphones },
            atHome = new.atHome?.takeIf { it != current.atHome },
            control = new.control?.takeIf { it != current.control },
            unlock = new.unlock?.takeIf { it != current.unlock },
            foregroundApp = new.foregroundApp?.takeIf { it != current.foregroundApp },
            lastInputAt = new.lastInputAt?.takeIf { it != current.lastInputAt },
            network = new.network?.takeIf { it != current.network },
            battery = new.battery?.takeIf { it != current.battery },
            place = new.place?.takeIf { it != current.place },
            worn = new.worn?.takeIf { it != current.worn },
        )
        .takeIf { it != State() }

private fun State.with(diff: State) =
    State(
        diff.screenOn ?: screenOn,
        diff.locked ?: locked,
        diff.earphones ?: earphones,
        diff.atHome ?: atHome,
        diff.control ?: control,
        diff.unlock ?: unlock,
        diff.foregroundApp ?: foregroundApp,
        diff.lastInputAt ?: lastInputAt,
        diff.network ?: network,
        diff.battery ?: battery,
        diff.place ?: place,
        diff.worn ?: worn,
    )

/** The queued part of the outbox as stored: the queue id, the next number and the messages as `DeviceMessage` json. */
@Serializable private data class StoredQueue(val queue: String, val next: Int, val items: List<String>)

/**
 * What the phone sends besides hello and auth, as `Device` in clients/windows/src/clark/device/link.py: its state
 * (whole after every welcome, then only what changed while connected), the FCM tokens, kept across drops until sent,
 * and the numbered queued messages, kept until the link answers `Ack` and sent again after every welcome. With a `file`
 * the queued messages and their numbering survive a restart (temp file + atomic move; the queue id stays, so the link
 * does not replay what it acked); a missing or unreadable file starts a new queue. A write that fails is logged and
 * kept in memory. A `FileResult` is never stored (file contents stay off the disk): it is sent, acked and resent after
 * a drop, not after a restart. Shared by the threads that see a change and the link's thread.
 */
class Outbox(private val file: File? = null, private val log: (String) -> Unit = {}) {
    private var current = State() // a field stays null (unchanged on the server) until it is known
    private var dirty: State? = null // null while disconnected: the next connection sends `current` whole
    private val pending = ArrayDeque<DeviceMessage>()
    private val queued = ArrayDeque<Queued>() // numbered, in order, until acked
    private var next = 1 // the next number to give
    private var sentSeq = 0 // the last number this connection has sent
    private val voice =
        ArrayDeque<Any>() // voice messages and audio frames: only while connected, never kept across a drop
    private var wake: () -> Unit = {}
    /** Called when the link has handled queued messages (the stop's tile draws again). */
    @Volatile var onAck: () -> Unit = {}

    /**
     * The queue's id: it stays across restarts (the link keeps its last number per id); a new one restarts the
     * numbering.
     */
    var queue: String = java.util.UUID.randomUUID().toString()
        private set

    init {
        file?.let { load(it) }
    }

    private fun load(file: File) {
        if (!file.exists()) return
        try {
            val stored = wire.decodeFromString(StoredQueue.serializer(), file.readText())
            java.util.UUID.fromString(stored.queue)
            // One the protocol no longer has is dropped alone.
            val items =
                stored.items.mapNotNull {
                    runCatching { wire.decodeFromString(DeviceMessage.serializer(), it) as Queued }.getOrNull()
                }
            queue = stored.queue
            next = stored.next
            queued.addAll(items)
        } catch (e: Exception) { // damaged: its content is never logged
            log("the outbox file is unreadable (${e::class.simpleName}); starting a new queue")
        }
    }

    private fun save() {
        val file = file ?: return
        try {
            val items =
                queued
                    .filter { it !is FileResult }
                    .map { wire.encodeToString(DeviceMessage.serializer(), it as DeviceMessage) }
            writeSynced(
                file,
                wire.encodeToString(StoredQueue.serializer(), StoredQueue(queue, next, items)).toByteArray(),
            )
        } catch (e: Exception) { // best effort: memory stays right, the next write tries again
            log("the outbox was not stored: ${e::class.simpleName}")
        }
    }

    /** Queues a message numbered with the next number: `make(seq)`. */
    @Synchronized
    fun send(make: (Int) -> Queued) {
        queued.addLast(make(next++))
        save()
        wake()
    }

    /**
     * Health samples and the ids of deleted ones. What still waits of them is merged into one set (`merged`), so a day
     * without a link is each sample once and not each batch; beyond [most] samples the oldest go ([most] bounds what
     * this connection has not sent; what is sent and not yet acked is beside it, until the link drops). No other
     * message is touched. While disconnected all of it waits: what was sent without an answer goes again in the merged
     * set, and the server only replaces its rows.
     */
    @Synchronized
    fun health(samples: List<HealthSample>, removed: List<String> = emptyList(), most: Int = Int.MAX_VALUE) {
        if (samples.isEmpty() && removed.isEmpty()) return
        val old = queued.filterIsInstance<Health>().filter { dirty == null || it.seq > sentSeq }
        val from = old.firstOrNull()?.seq
        if (from != null) queued.removeAll { it is Health && it.seq >= from }
        merged(old, samples, removed, most).forEach { (kept, gone) -> queued.addLast(Health(next++, kept, gone)) }
        save()
        wake()
    }

    /**
     * Clark may read no health data any more, or nobody is signed in: no value waits here, or in the file. With [lost],
     * only the samples of those kinds go.
     */
    @Synchronized
    fun dropHealth(lost: Set<String>? = null) {
        val left = queued.mapNotNull {
            when {
                it is HealthResult && it.bpm != null && lost == null -> null
                it !is Health -> it
                lost == null -> null
                it.samples.none { s -> s.kind in lost } -> it
                else ->
                    it.copy(samples = it.samples.filter { s -> s.kind !in lost }).takeIf { h ->
                        h.samples.isNotEmpty() || h.removed.isNotEmpty()
                    }
            }
        }
        if (left == queued.toList()) return
        queued.clear()
        queued.addAll(left)
        save()
    }

    /** The link handled every queued message up to `seq`. */
    @Synchronized
    fun ack(seq: Int) {
        var dropped = false
        while (queued.firstOrNull()?.let { it.seq <= seq } == true) {
            queued.removeFirst()
            dropped = true
        }
        if (dropped) {
            save()
            onAck()
        }
    }

    /**
     * Signed in to another Main PC: nothing meant for the old one goes to it. A new queue id, but the numbers go on, so
     * a late [ack] of the old one matches no new message. The places are the old one's too.
     */
    @Synchronized
    fun leave() {
        queued.clear()
        pending.clear()
        voice.clear()
        queue = java.util.UUID.randomUUID().toString()
        current = current.copy(atHome = null, place = null)
        save()
        onAck()
    }

    /** The emergency stop that waits here: true to set, false to clear, null when none does. */
    @Synchronized fun stopQueued(): Boolean? = queued.filterIsInstance<EmergencyStop>().lastOrNull()?.set

    companion object {
        @Volatile private var instance: Outbox? = null

        /**
         * The one outbox of this process, on the application context: the link service, the tile, the listener and the
         * FCM service share it, whether or not the service runs.
         */
        fun open(context: Context): Outbox =
            instance
                ?: synchronized(this) {
                    instance
                        ?: Outbox(File(context.applicationContext.noBackupFilesDir, "outbox.json")) {
                                Log.w("clark.outbox", it)
                            }
                            .also { instance = it }
                }
    }

    /** The queued messages this connection has not sent yet. */
    @Synchronized
    fun takeUnsent(): List<Queued> =
        queued.filter { it.seq > sentSeq }.also { list -> list.lastOrNull()?.let { sentSeq = it.seq } }

    @Synchronized
    fun update(new: State) {
        val diff = changed(current, new) ?: return
        current = current.with(diff)
        dirty?.let {
            dirty = it.with(diff)
            wake()
        }
    }

    /** The FCM token, kept until a connection has sent it. */
    @Synchronized
    fun send(message: Fcm) {
        pending.addLast(message)
        wake()
    }

    /** The full state to send after a welcome; `wake` is called whenever there is more to send. */
    @Synchronized
    fun connected(wake: () -> Unit): State {
        dirty = State()
        sentSeq = 0 // every unacked message goes again on a new connection
        this.wake = wake
        return current
    }

    /**
     * What is sent now goes out: `sendVoice` takes it. The link's status says less (a failed token refresh on a live
     * link).
     */
    val connected: Boolean
        @Synchronized get() = dirty != null

    @Synchronized
    fun disconnected() {
        dirty = null
        wake = {}
        voice.clear()
    }

    /** The phone's earphones state, for a conversation's cut-in rule. */
    @Synchronized fun earphones() = current.earphones == true

    /**
     * A voice or control message; dropped while disconnected (`voice` ends the conversation then, device-link the
     * control session).
     */
    fun sendVoice(message: DeviceMessage) = queueVoice(message)

    /** A frame (`BinaryFrame.MIC` for `voice`, `BinaryFrame.SCREEN` for the controller); dropped while disconnected. */
    fun sendVoice(frame: ByteArray) = queueVoice(frame)

    /** Returns whether it was queued (false while disconnected). */
    @Synchronized
    private fun queueVoice(item: Any): Boolean {
        if (dirty == null) return false
        voice.addLast(item)
        wake()
        return true
    }

    /** The next voice message (`DeviceMessage`) or frame (`ByteArray`) to send. */
    @Synchronized fun takeVoice(): Any? = voice.removeFirstOrNull()

    @Synchronized fun takeDirty(): State? = dirty?.takeIf { it != State() }?.also { dirty = State() }

    @Synchronized fun peek(): DeviceMessage? = pending.firstOrNull()

    /** Only once sent: an FCM token made during a drop goes with the next connection. */
    @Synchronized
    fun sent() {
        pending.removeFirst()
    }
}

interface Socket {
    fun send(text: String)

    fun send(bytes: ByteArray)

    fun close()
}

fun interface Connector {
    fun open(onEvent: (Event) -> Unit): Socket

    /** The Main PC [open] connects to now; a sign-in may change it while a socket is open. */
    fun target(): String = ""
}

/** A socket sends only to the Main PC it was opened to: no token or message reaches the one before. */
private class Bound(private val socket: Socket, private val same: () -> Boolean) : Socket {
    private fun check() {
        if (!same()) throw IOException("signed in to another Main PC")
    }

    override fun send(text: String) {
        check()
        socket.send(text)
    }

    override fun send(bytes: ByteArray) {
        check()
        socket.send(bytes)
    }

    override fun close() = socket.close()
}

/** The stored session: only the refresh token and the user id; the access token lives in memory. */
interface Sessions {
    fun load(): Session?

    /**
     * Stores `session` only while the stored refresh token is still `expected`; false when a newer sign-in replaced it.
     */
    fun saveIf(expected: String, session: Session): Boolean

    /** Forgets the stored session if it still holds this refresh token (a newer sign-in is kept). */
    fun clearIf(refreshToken: String)
}

/** A refresh finished after a newer sign-in replaced the stored session: its result is discarded. */
private class Superseded : Exception()

private class Dropped(message: String, val code: Int? = null, val reason: String? = null) : Exception(message)

/**
 * One WebSocket to device-link for as long as the owner is signed in: hello, welcome, then this phone's full state
 * (device-link may have lost a state message with the old connection), then notifications. The access token is
 * refreshed before it expires and sent as `auth`; every rotated refresh token is stored at once. After any drop it
 * connects again after RECONNECT_FIRST_SECONDS, doubling to RECONNECT_MAX_SECONDS while attempts fail; a welcome resets
 * it. There is no limit on the attempts. The same rules as clients/windows/src/clark/device/link.py.
 *
 * `outbox` holds what else goes out; `onNotify` gets every notification state, and whether it is the first after the
 * welcome.
 */
class Link(
    private var deviceId: String,
    private val name: String,
    private val sessions: Sessions,
    private val refresh: (String) -> Session,
    private val connector: Connector,
    private val outbox: Outbox,
    private val onNotify: (NotifyState, Boolean) -> Unit = { _, _ -> },
    private val log: (String) -> Unit = {},
    private val onStatus: (LinkStatus) -> Unit = {},
    private val onSignedOut: () -> Unit = {},
    private val now: () -> Long = { System.currentTimeMillis() / 1000 },
    private val sleep: (Long) -> Unit = { Thread.sleep(it) },
    private val awaitNetwork: () -> Unit = {}, // blocks while the phone has no network; no cap, interruptible (D-Z)
    // The conversation (`PhoneVoice`): `voice`'s messages, local TTS frames, and every drop.
    private val onVoice: (LinkMessage) -> Unit = {},
    private val onFrame: (ByteArray) -> Unit = {},
    private val onDropped: () -> Unit = {},
    // Phone Use (`control.Control`): the controller's messages; its answers and screenshots go out through the outbox.
    private val onControl: (LinkMessage) -> Unit = {},
    // The link's asks (`LocationRequest`, `NotificationReply`, `NotificationDismiss`, `FileRequest`, `HealthMeasure`):
    // answered by
    // queued messages.
    private val onAsk: (LinkMessage) -> Unit = {},
    // `Settings.Secure.ANDROID_ID`: device-link keeps only its hash, so a reinstall keeps its device row.
    private val hardwareId: String? = null,
    // Called with the id device-link gave back for this hardware (an earlier row); the app stores it.
    private val onAdopted: (String) -> Unit = {},
    private val capabilities: () -> List<String> = { capabilities(notifications = false, location = false) },
    // Each attempt's end, and each welcome: whether the Main Computer answered at all (`Outage`).
    private val onAttempt: (Boolean) -> Unit = {},
) {
    private var session: Session? = null
    private var target: String? = null // the Main PC [session] was loaded for
    private var problem: String? = null
    private var backoff = RECONNECT_FIRST_SECONDS * 1000L // the wait before the next attempt

    /**
     * Returns when there is no usable session: none stored, or the hosted project refused its refresh token (dead:
     * retrying it would only spend the per-IP auth limits; the owner signs in again), or device-link closed with a
     * reason in SIGNED_OUT (the session is forgotten the same way). Ends with InterruptedException when the service
     * stops.
     */
    fun run() {
        while (true) {
            try {
                val now = connector.target() // before the session: a sign-in stores its session after the Main PC
                if (now != target) session = null
                target = now
                val current = session ?: sessions.load() ?: return
                session = current
                awaitNetwork()
                connection(current)
            } catch (e: InterruptedException) {
                throw e
            } catch (e: Superseded) {
                session = null // the stored sign-in is newer: the next connection loads it
            } catch (e: HostedError) {
                if (e.dead) return signedOut("the hosted session was refused (${e.reason}); sign in again")
                onAttempt(false)
                failed("token refresh failed (${e.reason}, ${e.status})") // 408, 429, 5xx: the token may still be good
            } catch (e: Dropped) {
                onAttempt(e.code != null) // a close with a code is device-link's own
                // Removed on the Devices page, or another user's session: a hello with it would only bring the
                // device back (or be refused forever).
                if (e.code == REFUSED && e.reason in SIGNED_OUT)
                    return signedOut("device-link ended this session (${e.reason}); sign in again")
                if (e.code == EXPIRED) session = session?.run { Session(accessToken, refreshToken, 0, userId) }
                if (e.code == OUTDATED) failed("another protocol: ${e.reason}", outdated(e.reason.orEmpty()))
                else failed(e.message ?: "connection closed")
            } catch (e: Exception) { // network, handshake, contract, anything else: this attempt only
                if (Thread.currentThread().isInterrupted)
                    throw InterruptedException() // OkHttp's InterruptedIOException
                onAttempt(false)
                // A message can quote the server's text (critical bodies) or a token: the kind only.
                failed("connection failed: ${e::class.simpleName}")
            }
            if (Thread.currentThread().isInterrupted) throw InterruptedException()
            sleep(backoff)
            backoff = minOf(backoff * 2, RECONNECT_MAX_SECONDS * 1000L)
        }
    }

    private fun signedOut(what: String) {
        report(what)
        // The store marks the token dead before it deletes the file, so a failure here can never send the refused
        // token again.
        session?.let {
            runCatching { sessions.clearIf(it.refreshToken) }
                .onFailure { log("the dead session was not cleared: ${it::class.simpleName}") }
        }
        session = null
        runCatching(onSignedOut).onFailure { log("the signed-out hook failed: ${it::class.simpleName}") }
    }

    private fun failed(what: String, status: LinkStatus = LinkStatus.CONNECTING) {
        report(what)
        onStatus(status)
    }

    private fun up() {
        if (problem != null) log("connected again")
        problem = null
        onStatus(LinkStatus.CONNECTED)
    }

    /** Logged once per run of the same failure: a refused device keeps retrying. */
    private fun report(what: String) {
        if (what != problem) log("$what; retrying")
        problem = what
    }

    private fun connection(start: Session) {
        var current = start
        if (current.expiresAt - REFRESH_MARGIN_SECONDS <= now()) current = refreshNow(current)
        val events = LinkedBlockingQueue<Event>()
        val to = target
        val same = { connector.target() == to }
        val socket = Bound(connector.open { events.put(it) }, same)
        try {
            socket.send(
                encode(
                    Hello(
                        token = current.accessToken,
                        deviceId = deviceId,
                        name = name,
                        platform = Form.PLATFORM,
                        hardwareId = hardwareId,
                        capabilities = capabilities(),
                        queue = outbox.queue,
                    )
                )
            )
            var welcome = next(events)
            if (welcome is Bye) welcome = next(events) // refused: the close follows, and its code and reason decide
            if (welcome !is Welcome) throw IOException("expected welcome, got ${welcome::class.simpleName}")
            if (welcome.deviceId != deviceId) { // a reinstall matched to its earlier row: that id is this device's now
                deviceId = welcome.deviceId // first: a failed write must not send the old id again
                onAdopted(welcome.deviceId)
                log("device-link gave this device its earlier id")
            }
            backoff = RECONNECT_FIRST_SECONDS * 1000L
            onAttempt(true)
            socket.send(encode(outbox.connected { events.put(Event.Wake) }))
            up() // after the outbox opened: who waits for the status may send
            var first = true // the server's state after a welcome is authoritative, whatever versions it has
            flush(socket)
            var refreshAt = current.expiresAt - REFRESH_MARGIN_SECONDS
            while (true) {
                val event = events.poll(maxOf(0, refreshAt - now()) * 1000, TimeUnit.MILLISECONDS)
                if (event == null) {
                    try {
                        current = refreshNow(current)
                        refreshAt = current.expiresAt - REFRESH_MARGIN_SECONDS
                        socket.send(encode(Auth(current.accessToken)))
                        if (problem != null) up() // an earlier try had failed
                    } catch (e: Exception) { // unreachable or busy: keep the link while the token lasts
                        // A stop arrives as OkHttp's InterruptedIOException, with the thread's flag still set.
                        if (e is InterruptedException || Thread.currentThread().isInterrupted)
                            throw InterruptedException()
                        if (e is Superseded || (e is HostedError && e.dead) || current.expiresAt <= now()) throw e
                        failed("token refresh failed: ${e::class.simpleName}")
                        refreshAt = now() + RECONNECT_FIRST_SECONDS
                    }
                    continue
                }
                if (!same()) throw IOException("signed in to another Main PC")
                if (event === Event.Wake) {
                    flush(socket)
                    continue
                }
                if (event is Event.Binary) {
                    kept("voice frame") { onFrame(event.bytes) }
                    continue
                }
                when (val message = decode(event)) {
                    is Notify ->
                        try {
                            onNotify(message.state, first)
                            first = false // only once drawn: after a failed first draw the next state is first again
                        } catch (e: Exception) { // a notification that failed to draw must not drop the link
                            log("notification state ${message.state.version} not shown: ${e::class.simpleName}")
                        }
                    is Bye -> log("device-link closes the connection: ${message.reason}")
                    is Ack -> outbox.ack(message.seq)
                    is LocationRequest,
                    is NotificationReply,
                    is NotificationDismiss,
                    is FileRequest,
                    is HealthMeasure -> kept("ask ${message::class.simpleName}") { onAsk(message) }
                    is Welcome -> throw IOException("unexpected welcome")
                    is ControlStart,
                    is Observe,
                    is Act,
                    is ControlEnd,
                    is Look -> kept("control message ${message::class.simpleName}") { onControl(message) }
                    is TalkStart,
                    is TalkEnd,
                    is TalkMoved,
                    is Tokens,
                    is Say,
                    is SayLocal,
                    is Stop -> kept("voice message ${message::class.simpleName}") { onVoice(message) }
                }
            }
        } finally {
            outbox.disconnected()
            socket.close()
            // `voice` treats the drop as the conversation's end; the phone closes its side without a message.
            runCatching(onDropped).onFailure { log("closing the voice conversation failed: ${it::class.simpleName}") }
        }
    }

    /** Runs a handler of what came in: its failure is logged and must not drop the link. */
    private fun kept(what: String, handle: () -> Unit) {
        try {
            handle()
        } catch (e: Exception) {
            log("$what failed: ${e::class.simpleName}")
        }
    }

    private fun flush(socket: Socket) {
        outbox.takeDirty()?.let { socket.send(encode(it)) }
        for (message in outbox.takeUnsent()) socket.send(encode(message as DeviceMessage))
        while (true) {
            socket.send(encode(outbox.peek() ?: break))
            outbox.sent()
        }
        while (true) {
            when (val item = outbox.takeVoice() ?: return) {
                is ByteArray -> socket.send(item)
                is DeviceMessage -> socket.send(encode(item))
            }
        }
    }

    private fun encode(message: DeviceMessage) = wire.encodeToString(DeviceMessage.serializer(), message)

    private fun next(events: BlockingQueue<Event>): LinkMessage = decode(events.take())

    private fun decode(event: Event): LinkMessage =
        when (event) {
            is Event.Text -> wire.decodeFromString(LinkMessage.serializer(), event.text)
            is Event.Closed ->
                throw Dropped("connection closed (${event.code} ${event.reason})", event.code, event.reason)
            is Event.Failed -> throw Dropped("connection failed: ${event.error::class.simpleName}")
            is Event.Binary -> throw IOException("expected a message, got an audio frame") // only before welcome
            Event.Wake -> throw IOException("expected a message") // only before welcome, when nothing wakes
        }

    private fun refreshNow(old: Session): Session {
        val fresh = refresh(old.refreshToken)
        session = fresh // the old refresh token is spent: the new one is kept before anything can fail
        val stored =
            try {
                sessions.saveIf(old.refreshToken, fresh)
            } catch (e: Exception) { // the next refresh stores its successor; a restart before then needs a new sign-in
                log("the refreshed session was not stored: ${e::class.simpleName}")
                true
            }
        if (!stored) throw Superseded()
        AccessTokens.latest.value = fresh // the UI's token
        return fresh
    }
}

/** The OkHttp socket; its listener runs on OkHttp's thread and only hands events over. */
class OkHttpConnector : Connector {
    private val client = http.newBuilder().pingInterval(PING_SECONDS, TimeUnit.SECONDS).build()

    override fun target() = MainPc.host

    override fun open(onEvent: (Event) -> Unit): Socket {
        val ws =
            client.newWebSocket(
                Request.Builder().url(MainPc.linkUrl).build(),
                object : WebSocketListener() {
                    override fun onMessage(webSocket: WebSocket, text: String) = onEvent(Event.Text(text))

                    override fun onMessage(webSocket: WebSocket, bytes: ByteString) =
                        onEvent(Event.Binary(bytes.toByteArray()))

                    override fun onClosing(webSocket: WebSocket, code: Int, reason: String) {
                        webSocket.close(1000, null)
                        onEvent(Event.Closed(code, reason))
                    }

                    override fun onClosed(webSocket: WebSocket, code: Int, reason: String) =
                        onEvent(Event.Closed(code, reason))

                    override fun onFailure(webSocket: WebSocket, t: Throwable, response: Response?) =
                        onEvent(Event.Failed(t))
                },
            )
        return object : Socket {
            override fun send(text: String) {
                if (!ws.send(text)) throw IOException("the socket is closed")
            }

            override fun send(bytes: ByteArray) {
                if (!ws.send(bytes.toByteString())) throw IOException("the socket is closed")
            }

            override fun close() {
                ws.cancel()
            }
        }
    }
}
