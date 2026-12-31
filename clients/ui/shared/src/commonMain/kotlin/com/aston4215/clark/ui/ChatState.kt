package com.aston4215.clark.ui

import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateListOf
import androidx.compose.runtime.mutableStateMapOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import androidx.compose.ui.text.input.TextFieldValue
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.launch
import kotlinx.serialization.json.JsonArray
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive

/**
 * The conversation's own state, outliving the screen that draws it: Android drops [Chat] when a page opens and Windows
 * folds it; the draft, what is being sent, the approvals answered here, the Caught up line and the sends in flight
 * stay. One per client: [of].
 */
class ChatState
internal constructor(
    val client: UiClient,
    private val scope: CoroutineScope,
    private val store: Store = MemoryStore(),
) {
    val feed: StateFlow<FeedSnapshot> = client.feed()
    var draft by mutableStateOf(TextFieldValue(""))
    /**
     * What the owner sent, until the feed brings the message with its id; see [mark] for its states. Kept in [store]:
     * one not refused when the app ended waits again, and its id keeps it one message (owner decision O12).
     */
    val outbox =
        mutableStateListOf<JsonObject>().apply {
            val kept =
                store.read(OUTBOX)?.let { text ->
                    runCatching { uiWire.parseToJsonElement(text) as? JsonArray }.getOrNull()
                }
            kept?.filterIsInstance<JsonObject>()?.mapTo(this) {
                if (it.str("refused") != null) it else inState(it, WAITS)
            }
        }
    /** Approvals answered here: gone before the feed says so. */
    val decided = mutableStateListOf<String>()
    /** The Caught up line sits above the first item that was unread when the conversation was first shown. */
    var caughtUpAfter by mutableStateOf<String?>(null)
    var problem by mutableStateOf<String?>(null)
    /** At the newest item: new items and a growing answer keep it in view. */
    var following by mutableStateOf(true)
    /** A send is on its way to the server; [sendFailed]: the last one was refused and nothing is typed since. */
    val sending
        get() = outbox.any { it.flag("sending") }

    val sendFailed
        get() = draft.text.isEmpty() && outbox.lastOrNull()?.str("refused") != null

    /** Android put back the draft of the process before this one. */
    var restored = false
    /** The talk and call cards the owner folded or unfolded, by id. */
    val unfolded = mutableStateMapOf<String, Boolean>()
    /**
     * Characters of each Clark message already typed out: a row shown again (scrolled back, panel unfolded) keeps them.
     */
    val typedOut = HashMap<String, Int>()
    /** The owner chose Later on the update dialog: a banner says why the app is not connected instead. */
    var updateLater by mutableStateOf(false)
    /**
     * `feed.older` found nothing before the oldest item (cleared on reconnect); [loadingOlder]: a page is on its way;
     * [olderFailed]: the last page could not be read.
     */
    var historyEnd by mutableStateOf(false)
    var loadingOlder by mutableStateOf(false)
    var olderFailed by mutableStateOf(false)
    /**
     * Where a notification or the tray sent the owner: "chat" (the newest message) or "approval" (the first one
     * waiting). Cleared once there.
     */
    var goTo by mutableStateOf<String?>(null)
    /** The conversation was hidden since the Caught up line was placed: the next unread batch moves it. */
    private var rearm = false

    init {
        scope.launch {
            client.connection.collect {
                if (store.moved(OUTBOX, client.target)) {
                    outbox.clear()
                    keep()
                }
                if (it is Connection.Connected) launch { resume() }
            }
        }
    }

    /**
     * Runs [op]; a refusal shows as [problem]. A success clears it unless [quiet] (bookkeeping such as `reports.read`,
     * whose failure means nothing to the owner either).
     */
    fun run(op: String, args: JsonObject = EMPTY, quiet: Boolean = false) = scope.launch {
        val answer = client.call(op, args)
        if (!quiet) problem = if (answer.ok) null else answer.message ?: answer.code
    }

    /**
     * The page before the oldest item, one at a time and not past the start of the history. A failed one waits for
     * [retry] or a reconnect.
     */
    fun loadOlder(retry: Boolean = false) {
        if (historyEnd || loadingOlder || olderFailed && !retry) return
        olderFailed = false
        loadingOlder = true
        scope.launch {
            try {
                when (client.older(feed)) {
                    null -> olderFailed = true
                    false -> historyEnd = true
                    true -> {}
                }
            } finally {
                loadingOlder = false
            }
        }
    }

    /** Sends [body], or keeps it until Clark is back ("Waiting to be sent."). */
    fun send(body: String) {
        val mine =
            args(
                "kind" to "message",
                "id" to newId(),
                "at" to epochIso(nowSeconds()),
                "from" to "owner",
                "body" to body,
            )
        outbox.add(mine)
        following = true // sending always shows the bottom
        if (client.connection.value is Connection.Closed) mark(mine, WAITS)
        else scope.launch { deliver(mark(mine, SENDING)) }
    }

    /** Retry under a message that was not sent. */
    fun retry(item: JsonObject) {
        if (outbox.none { it.str("id") == item.str("id") && it.str("refused") != null }) return // a double click
        if (client.connection.value is Connection.Closed) mark(item, WAITS)
        else scope.launch { deliver(mark(item, SENDING)) }
    }

    /** The owner deleted a message that was not sent. */
    fun remove(item: JsonObject) {
        outbox.removeAll { it.str("id") == item.str("id") }
        keep()
    }

    /** Connected again: what waited goes out, in the order it was typed. */
    private suspend fun resume() {
        while (client.connection.value is Connection.Connected) deliver(
            mark(outbox.firstOrNull { it.flag("waits") } ?: return, SENDING)
        )
    }

    private suspend fun deliver(item: JsonObject) {
        val answer = client.call("chat.send", args("id" to item.getValue("id"), "body" to item.getValue("body")))
        mark(
            item,
            when {
                answer.ok -> "sent" to JsonPrimitive(true)
                answer.message == NOT_CONNECTED -> WAITS // it may have arrived: sent again under its id it is still one
                else ->
                    "refused" to
                        JsonPrimitive(
                            (answer.message ?: answer.code ?: "Clark refused it")
                                .replaceFirstChar(Char::uppercase)
                                .trimEnd('.') + "."
                        )
            },
        )
    }

    /** The outbox entry of [item] with one state: sending, waits, refused (why) or sent. */
    private fun mark(item: JsonObject, state: Pair<String, JsonPrimitive>): JsonObject {
        val marked = inState(item, state)
        val i = outbox.indexOfFirst { it.str("id") == item.str("id") }
        if (i >= 0) outbox[i] = marked
        keep()
        return marked
    }

    private fun keep() = store.write(OUTBOX, if (outbox.isEmpty()) null else JsonArray(outbox.toList()).toString())

    fun decide(id: String, approve: Boolean) {
        decided.add(id)
        scope.launch {
            val answer = client.call("approval.decide", args("id" to id, "approve" to approve))
            problem = if (answer.ok) null else answer.message ?: answer.code
            if (!answer.ok) decided.remove(id) // the card comes back to be answered again
        }
    }

    /** Stops Clark's answer in progress (`chat.stop`). */
    fun stop() = run("chat.stop")

    /** The outbox entries the feed now holds are dropped. */
    fun settle(items: List<JsonObject>) {
        val ids = items.mapNotNull { it.str("id") }.toSet()
        if (outbox.removeAll { it.str("id") in ids }) keep()
    }

    /** Approvals answered here that the view no longer lists are forgotten. */
    fun prune(pending: Set<String>) {
        decided.retainAll { it in pending }
    }

    /** The conversation went out of sight: unread reports that arrive meanwhile get a new Caught up line. */
    fun hidden() {
        rearm = true
    }

    /** Marks the shown reports read up to [through]; called only while the owner can see the conversation. */
    fun read(items: List<JsonObject>, through: String) {
        if (caughtUpAfter == null || rearm) {
            items
                .filter(::isUnreadReport)
                .minOfOrNull { it.str("at").orEmpty() }
                ?.let {
                    caughtUpAfter = it
                    rearm = false
                }
        }
        run("reports.read", args("through" to through), quiet = true)
    }

    companion object {
        private const val OUTBOX = "outbox"
        private val SENDING = "sending" to JsonPrimitive(true)
        private val WAITS = "waits" to JsonPrimitive(true)
        private val STATES = setOf("sending", "waits", "refused", "sent")

        private fun inState(item: JsonObject, state: Pair<String, JsonPrimitive>) =
            JsonObject(item.filterKeys { it !in STATES } + state)

        private val states = mutableMapOf<UiClient, ChatState>()

        /**
         * The one state of [client]'s conversation, for as long as the process lives (one client per process). The
         * first call makes it: each app does, with its [store], where it makes its client.
         */
        fun of(client: UiClient, store: Store = MemoryStore()): ChatState =
            states.getOrPut(client) {
                ChatState(client, CoroutineScope(SupervisorJob() + Dispatchers.Main), store)
            }
    }
}
