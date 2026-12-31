package com.aston4215.clark.ui

import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Job
import kotlinx.coroutines.channels.Channel
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.update
import kotlinx.coroutines.launch
import kotlinx.serialization.SerializationException
import kotlinx.serialization.json.JsonArray
import kotlinx.serialization.json.JsonObject

const val TUNNEL_URL = "wss://$API_HOST/ui" // ui-api through the tunnel: every device but the Main Computer
val EMPTY = JsonObject(emptyMap())
/** Why a view failed whose data its reader does not fit. */
const val MISFIT = "This page's data does not fit this app: update Clark."
/** The message of an [Outcome] that never came, and why a view is old whose link closed. */
const val NOT_CONNECTED = "not connected"

/**
 * A view that is not current. [since]: when its shown data stopped being so (epoch seconds); 0: it never brought any.
 */
data class ViewError(val why: String, val since: Long)

private const val REFRESH_MARGIN_SECONDS = 60L
private const val RECONNECT_FIRST_SECONDS = 1L
private const val KEPT_VIEWS = 32 // views a page can open again with; an Agent's, a memory's are one each
private const val RECONNECT_MAX_SECONDS = 30L

expect fun nowSeconds(): Long

expect fun newId(): String

/** A sealed read's fresh key pair, (private, base64 public), and the opening of its answer (Seal.kt). */
expect fun newSealKey(): Pair<ByteArray, String>

expect fun unsealed(private: ByteArray, sealed: String): String

/** `text` sealed to `recipient` (the welcome's seal key): a secret field's value. */
expect fun sealTo(recipient: String, text: String): String

interface Transport {
    fun send(text: String): Boolean

    fun close()
}

fun interface Connector {
    fun open(onText: (String) -> Unit, onClosed: (Int, String) -> Unit): Transport

    /** The Main PC [open] connects to now; a sign-in may change it while a socket is open. */
    fun target(): String = ""
}

data class Token(val value: String, val expiresAt: Long, val deviceId: String) {
    override fun toString() = "Token(expiresAt=$expiresAt, deviceId=$deviceId)" // never the token
}

fun interface TokenSource {
    suspend fun token(): Token
}

sealed interface Connection {
    data object Connecting : Connection

    data object Connected : Connection

    /** [retryAt]: when the next attempt starts (epoch seconds); null when none will (OUTDATED). */
    data class Closed(val code: Int, val reason: String, val retryAt: Long? = null) : Connection
}

/**
 * One connection to ui-api, kept open: hello with a fresh token, `auth` before it expires, every watch sent again after
 * a reconnect. All state lives in one coroutine that reads [events]; socket callbacks only post to it.
 */
class UiClient(private val connector: Connector, private val tokens: TokenSource, private val scope: CoroutineScope) {
    private val state = MutableStateFlow<Connection>(Connection.Connecting)
    val connection: StateFlow<Connection> = state

    /** The Main Computer's seal key from the last welcome; secret fields are sealed to it. */
    @kotlin.concurrent.Volatile
    var sealKey: String? = null
        private set

    /** The Main PC of the newest attempt ([Connector.target]); null before the first. */
    @kotlin.concurrent.Volatile
    var target: String? = null
        private set

    private sealed interface Event {
        data class Text(val epoch: Int, val text: String) : Event

        data class Closed(val epoch: Int, val code: Int, val reason: String) : Event

        data class AddWatch(val watched: Watched<*>) : Event

        data class AddFeed(val watch: Watch, val flow: MutableStateFlow<FeedSnapshot>) : Event

        data class Unwatch(val flow: StateFlow<*>) : Event

        data class AddCall(val call: Call, val answer: CompletableDeferred<Outcome>) : Event

        data class Reconnect(val epoch: Int) : Event

        data class Refresh(val epoch: Int) : Event

        data object Reload : Event
    }

    /** A watch and its newest snapshot as [read] gives it. */
    private class Watched<T : Any>(
        val watch: Watch,
        val flow: MutableStateFlow<T?>,
        private val read: (JsonObject) -> T?,
    ) {
        /** Shows [data]; false (and nothing shown) when it does not fit. */
        fun show(data: JsonObject): Boolean {
            flow.value = read(data)
            return flow.value != null
        }

        fun clear() {
            flow.value = null
        }

        fun renewed(request: String) = Watched(watch.copy(request = request), flow, read)
    }

    private val events = Channel<Event>(Channel.UNLIMITED)
    private val watches = mutableMapOf<String, Watched<*>>()
    private val feeds = mutableMapOf<String, Pair<Watch, MutableStateFlow<FeedSnapshot>>>()
    private val calls = mutableMapOf<String, CompletableDeferred<Outcome>>()
    /** Calls made while connecting: sent once the welcome comes, refused if the socket closes first. */
    private val pending = mutableListOf<Pair<Call, CompletableDeferred<Outcome>>>()
    /** What is not current, by request; [viewErrors] shows it by view. */
    private val errors = mutableMapOf<String, ViewError>()
    /** Feeds not read yet since the last welcome: their first increment is the whole page. */
    private val resumed = mutableSetOf<String>()
    /**
     * The data each watch was last sent and how many `view` and `patch` messages brought it: what the next [Patch]
     * edits.
     */
    private val held = mutableMapOf<String, Pair<JsonObject, Int>>()
    /** What each view last showed, by view and args, the newest last: [again] opens with it. Read on any thread. */
    @kotlin.concurrent.Volatile private var last = emptyMap<Pair<String, JsonObject>, JsonObject>()
    private var transport: Transport? = null
    private var epoch = 0
    private var backoff = RECONNECT_FIRST_SECONDS
    private var refresh: Job? = null

    private val shownErrors = MutableStateFlow<Map<String, ViewError>>(emptyMap())
    /**
     * The views that are not current, by view name ("feed" too). ui-api sends a view only when its data changed, so
     * silence alone is not old.
     */
    val viewErrors: StateFlow<Map<String, ViewError>> = shownErrors

    fun start(): Job = scope.launch {
        connect()
        for (event in events) handle(event)
    }

    /** A view's newest snapshot; null until the first. [unwatch] it when the screen showing it goes. */
    fun watch(view: String, args: JsonObject = EMPTY): StateFlow<JsonObject?> = watch(view, args) { it }

    /** The same as [read] gives it; data it answers null for is an error ([MISFIT]) until some fits. */
    fun <T : Any> watch(view: String, args: JsonObject = EMPTY, read: (JsonObject) -> T?): StateFlow<T?> {
        val flow = MutableStateFlow<T?>(null)
        events.trySend(Event.AddWatch(Watched(Watch(request = newId(), view = view, args = args), flow, read)))
        return flow
    }

    /**
     * [watch] for a page: while connected it opens with what the view last showed, until its first read comes. Not for
     * a caller that acts on the data once: it may be older than what Clark has.
     */
    fun again(view: String, args: JsonObject = EMPTY): StateFlow<JsonObject?> {
        val flow = MutableStateFlow(if (state.value is Connection.Connected) last[view to args] else null)
        events.trySend(Event.AddWatch(Watched(Watch(request = newId(), view = view, args = args), flow) { it }))
        return flow
    }

    /** The feed: its increments merged by item id, newest first. */
    fun feed(): StateFlow<FeedSnapshot> {
        val flow = MutableStateFlow(FeedSnapshot())
        events.trySend(Event.AddFeed(Watch(request = newId(), view = "feed", args = EMPTY), flow))
        return flow
    }

    /**
     * The page before the oldest item shown, merged into [feed]'s flow; false when there is none, null when it failed.
     */
    suspend fun older(feed: StateFlow<FeedSnapshot>): Boolean? {
        val oldest = feed.value.items.lastOrNull()?.get("at") ?: return false
        val answer = call("feed.older", JsonObject(mapOf("before" to oldest)))
        val items = (answer.data?.get("items") as? JsonArray)?.filterIsInstance<JsonObject>()
        if (!answer.ok) return null
        if (items.isNullOrEmpty()) return false
        (feed as? MutableStateFlow<FeedSnapshot>)?.update { it.merge(items, null) }
        return true
    }

    /** Reconnects now instead of at [Connection.Closed.retryAt] (the Retry button). */
    fun retryNow() {
        events.trySend(Event.Reconnect(epoch))
    }

    /**
     * Reads every view anew: the socket is left and a new one opened at once (the computer woke: the old one may be
     * dead, and a dead one takes up to a minute to say it closed).
     */
    fun reload() {
        events.trySend(Event.Reload)
    }

    fun unwatch(flow: StateFlow<*>) {
        events.trySend(Event.Unwatch(flow))
    }

    suspend fun call(op: String, args: JsonObject = EMPTY): Outcome {
        val answer = CompletableDeferred<Outcome>()
        events.send(Event.AddCall(Call(request = newId(), op = op, args = args), answer))
        return answer.await()
    }

    private suspend fun connect() {
        val mine = ++epoch
        val now = connector.target() // before the token: a sign-in stores its session after the Main PC
        if (target != null && now != target) { // what is shown is the Main PC's before
            sealKey = null
            last = emptyMap()
            watches.values.forEach { it.clear() }
            feeds.values.forEach { it.second.value = FeedSnapshot() }
        }
        target = now
        state.value = Connection.Connecting
        val token =
            try {
                tokens.token()
            } catch (e: Exception) {
                handleClosed(mine, 0, "no session (${e::class.simpleName})")
                return
            }
        transport =
            connector.open(
                { events.trySend(Event.Text(mine, it)) },
                { code, reason -> events.trySend(Event.Closed(mine, code, reason)) },
            )
        send(Hello(token = token.value, deviceId = token.deviceId))
        scheduleRefresh(mine, token.expiresAt)
    }

    private suspend fun handle(event: Event) {
        when (event) {
            is Event.Text -> if (event.epoch == epoch) onText(event.text)
            is Event.Closed -> handleClosed(event.epoch, event.code, event.reason)
            is Event.AddWatch -> {
                val watch = event.watched.watch
                watches[watch.request] = event.watched
                if (state.value is Connection.Connected) send(watch)
            }
            is Event.AddFeed -> {
                feeds[event.watch.request] = event.watch to event.flow
                if (state.value is Connection.Connected) send(event.watch)
            }
            is Event.Unwatch -> {
                val request =
                    watches.entries.firstOrNull { it.value.flow === event.flow }?.key
                        ?: feeds.entries.firstOrNull { it.value.second === event.flow }?.key
                if (request != null) {
                    watches.remove(request)
                    feeds.remove(request)
                    held.remove(request)
                    errors.remove(request)
                    publish()
                    if (state.value is Connection.Connected) send(Unwatch(request = request))
                }
            }
            is Event.AddCall ->
                when (state.value) {
                    Connection.Connected -> {
                        calls[event.call.request] = event.answer
                        send(event.call)
                    }
                    Connection.Connecting -> pending += event.call to event.answer
                    is Connection.Closed -> event.answer.complete(notConnected(event.call.request))
                }
            Event.Reload ->
                when (val now = state.value) {
                    Connection.Connecting -> Unit // a new socket is on its way
                    Connection.Connected -> {
                        transport?.close()
                        drop()
                        backoff = RECONNECT_FIRST_SECONDS
                        connect()
                    }
                    is Connection.Closed ->
                        if (now.retryAt != null) { // not one that waits for a newer app
                            backoff = RECONNECT_FIRST_SECONDS
                            connect()
                        }
                }
            is Event.Reconnect -> if (event.epoch == epoch && state.value is Connection.Closed) connect()
            is Event.Refresh ->
                if (event.epoch == epoch && state.value is Connection.Connected) {
                    try {
                        val token = tokens.token()
                        send(Auth(token = token.value))
                        scheduleRefresh(epoch, token.expiresAt)
                    } catch (e: Exception) { // the socket closes as expired and reconnects with a token then
                        scheduleRefresh(epoch, nowSeconds() + REFRESH_MARGIN_SECONDS + RECONNECT_MAX_SECONDS)
                    }
                }
        }
    }

    private fun onText(text: String) {
        val message =
            try {
                uiWire.decodeFromString(ApiMessage.serializer(), text)
            } catch (e: SerializationException) {
                return // a newer ui-api's message this app does not know; the protocol number guards real breaks
            }
        when (message) {
            is Welcome -> {
                sealKey = message.sealKey
                state.value = Connection.Connected
                backoff = RECONNECT_FIRST_SECONDS
                held.clear()
                if (message.patches) send(Patches)
                for (watched in watches.values) send(watched.watch)
                for ((watch, _) in feeds.values) send(watch)
                resumed += feeds.keys
                for ((call, answer) in pending) {
                    calls[call.request] = answer
                    send(call)
                }
                pending.clear()
            }
            is Outcome -> calls.remove(message.request)?.complete(message)
            is View ->
                if (message.error == null) show(message.request, message.data)
                else if (message.request in watches || message.request in feeds) {
                    fail(
                        message.request,
                        message.error,
                        watches[message.request]?.flow?.value != null ||
                            feeds[message.request]?.second?.value?.loaded == true,
                    )
                    publish()
                }
            is Patch ->
                if (message.request in watches || message.request in feeds) {
                    val (data, count) = held[message.request] ?: (EMPTY to 0)
                    val patched = if (count > 0 && count == message.after) data.patched(message.edits) else null
                    if (patched != null) show(message.request, patched) else renew(message.request)
                }
            is Feed ->
                feeds[message.request]?.let { (_, flow) ->
                    if (message.error != null) fail(message.request, message.error, flow.value.loaded)
                    else {
                        val gone =
                            if (resumed.remove(message.request)) goneSince(flow.value.items, message.items)
                            else message.removed
                        flow.update { it.merge(message.items, message.state, gone) }
                        errors.remove(message.request)
                    }
                    publish()
                }
            is Bye -> Unit // the close follows
        }
    }

    /** Shows a watch's whole [data]; the feed's is its newest page, the state and whether there are no older items. */
    private fun show(request: String, data: JsonObject) {
        val feed = feeds[request]?.second
        val fits =
            if (feed != null) {
                val items = (data["items"] as? JsonArray).orEmpty().filterIsInstance<JsonObject>()
                val gone = goneSince(feed.value.items, items, data.flag("whole"))
                feed.update { it.merge(items, data["state"] as? JsonObject, gone) }
                true
            } else {
                val watched = watches[request] ?: return
                val key = watched.watch.view to watched.watch.args
                last = (last - key + (key to data)).entries.toList().takeLast(KEPT_VIEWS).associate { it.toPair() }
                watched.show(data)
            }
        held[request] = data to (held[request]?.second ?: 0) + 1
        if (fits) errors.remove(request) else fail(request, MISFIT, false)
        publish()
    }

    /**
     * Watches anew under a new id, for the whole data: a patch did not fit what is held. What is shown stays until
     * then.
     */
    private fun renew(request: String) {
        val id = newId()
        send(Unwatch(request = request))
        held.remove(request)
        errors.remove(request)?.let { errors[id] = it }
        watches.remove(request)?.renewed(id)?.let {
            watches[id] = it
            send(it.watch)
        }
        feeds.remove(request)?.let { (watch, flow) ->
            watch.copy(request = id).let {
                feeds[id] = it to flow
                send(it)
            }
        }
    }

    private fun fail(request: String, why: String, hasData: Boolean) {
        errors[request] = ViewError(why, if (!hasData) 0 else errors[request]?.since?.takeIf { it > 0 } ?: nowSeconds())
    }

    private fun publish() {
        shownErrors.value =
            errors
                .mapNotNull { (request, e) -> (watches[request]?.watch ?: feeds[request]?.first)?.let { it.view to e } }
                .toMap()
    }

    /** The items of [old] that a [page] would hold but does not; a [whole] one holds all there are. */
    private fun goneSince(old: List<JsonObject>, page: List<JsonObject>, whole: Boolean = false): List<String> {
        val ids = page.mapNotNullTo(HashSet()) { it.str("id") }
        val floor = if (whole) "" else page.minOfOrNull { it.str("at").orEmpty() }.orEmpty()
        return old.filter { it.str("at").orEmpty() >= floor }.mapNotNull { it.str("id") }.filter { it !in ids }
    }

    /** The socket is gone: its calls are refused and what its views show is old from now on. */
    private fun drop() {
        transport = null
        refresh?.cancel()
        for ((request, answer) in calls) answer.complete(notConnected(request))
        calls.clear()
        for ((call, answer) in pending) answer.complete(notConnected(call.request))
        pending.clear()
        for ((request, watched) in watches) if (request !in errors && watched.flow.value != null)
            fail(request, NOT_CONNECTED, true)
        for ((request, feed) in feeds) if (request !in errors && feed.second.value.loaded)
            fail(request, NOT_CONNECTED, true)
        publish()
    }

    private fun handleClosed(closed: Int, code: Int, reason: String) {
        if (closed != epoch) return
        drop()
        if (code == OUTDATED) { // a newer app is needed; reconnecting cannot help
            state.value = Connection.Closed(code, reason)
            return
        }
        val wait = backoff
        state.value = Connection.Closed(code, reason, nowSeconds() + wait)
        backoff = minOf(backoff * 2, RECONNECT_MAX_SECONDS)
        scope.launch {
            delay(wait * 1000)
            events.send(Event.Reconnect(closed))
        }
    }

    private fun scheduleRefresh(mine: Int, expiresAt: Long) {
        refresh?.cancel()
        refresh = scope.launch {
            delay(maxOf(0L, expiresAt - REFRESH_MARGIN_SECONDS - nowSeconds()) * 1000)
            events.send(Event.Refresh(mine))
        }
    }

    /** To the Main PC the socket was opened to only: no token or call of a new sign-in reaches the one before. */
    private fun send(message: AppMessage) {
        if (transport != null && connector.target() != target) {
            transport?.close()
            transport = null
            events.trySend(Event.Closed(epoch, 0, "signed in to another Main PC"))
        }
        transport?.send(uiWire.encodeToString(AppMessage.serializer(), message))
    }

    private fun notConnected(request: String) =
        Outcome(request = request, ok = false, code = "failed", message = NOT_CONNECTED)
}

/** Below 0 when version [a] is before [b], by their numbers ("0.9.2" is before "0.10.0"). */
fun compareVersions(a: String, b: String): Int {
    val (x, y) = listOf(a, b).map { v -> v.split('.').map { it.toIntOrNull() ?: 0 } }
    return (0 until maxOf(x.size, y.size))
        .map { x.getOrElse(it) { 0 }.compareTo(y.getOrElse(it) { 0 }) }
        .firstOrNull { it != 0 } ?: 0
}

/** The protocol a server names in the reason of its OUTDATED close. */
internal fun namedProtocol(reason: String): String? =
    Regex("protocol (\\d+(?:\\.\\d+)*)").find(reason)?.groupValues?.get(1)

/**
 * The server closed with OUTDATED and names its protocol: true when Clark Core is older than [mine]. A whole number is
 * from before 0.9.0, when protocols were counted.
 */
fun coreIsOlder(reason: String, mine: String = UI_PROTOCOL): Boolean {
    val core = namedProtocol(reason) ?: return false
    return '.' !in core || compareVersions(core, mine) < 0
}
