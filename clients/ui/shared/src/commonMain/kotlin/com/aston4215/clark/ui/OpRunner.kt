package com.aston4215.clark.ui

import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.key
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.CoroutineStart
import kotlinx.coroutines.NonCancellable
import kotlinx.coroutines.launch
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import kotlinx.coroutines.withContext
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.decodeFromJsonElement

// What a page does with the client: its ops and its views.

/** One op at a time from a page: its refusal is shown, its data handed on. */
class OpRunner(private val client: UiClient, private val scope: CoroutineScope) {
    var problem by mutableStateOf<String?>(null)
    /** Ops in flight: a button that writes passes `enabled = !ops.busy`, so a double click sends one op. */
    var busy by mutableStateOf(false)
        private set

    private var inFlight = 0
    private val turn = Mutex() // fair: first pressed, first sent

    /**
     * A second runner for reads that repeat by themselves: they neither clear this one's problem line nor grey its
     * buttons.
     */
    fun aside() = OpRunner(client, scope)

    /** A secret field: `{"sealed": ...}` to the Main Computer's key; null (and a problem) before the welcome. */
    fun secret(text: String): JsonObject? {
        val key =
            client.sealKey
                ?: run {
                    problem = "Not connected: the value cannot be sealed yet."
                    return null
                }
        return args("sealed" to sealTo(key, text))
    }

    /**
     * [toast]: the line shown when the op succeeds ("Saved"); a write the owner made says so, and one refused says "Not
     * saved" in a red toast as well as on the problem line (the line may be scrolled out of sight). [inOrder]: sent
     * only after the last such op was answered, since ui-api runs calls side by side and an earlier write could land
     * last. One still waiting is sent even when the page is left.
     */
    fun run(
        op: String,
        args: JsonObject = EMPTY,
        toast: String? = null,
        inOrder: Boolean = false,
        then: (JsonObject) -> Unit = {},
    ) =
        scope.launch(start = if (inOrder) CoroutineStart.UNDISPATCHED else CoroutineStart.DEFAULT) {
            // undispatched: a field that saves as its page goes would else be cancelled with the page before it was
            // sent
            inFlight++
            busy = true
            val answer =
                try {
                    if (inOrder) withContext(NonCancellable) { turn.withLock { client.call(op, args) } }
                    else client.call(op, args)
                } finally {
                    busy = --inFlight > 0
                }
            problem = if (answer.ok) null else answer.message ?: answer.code
            if (answer.ok) {
                toast?.let(Toast::show)
                then(answer.data ?: EMPTY)
            } else if (toast != null) Toast.show("Not saved · ${problem ?: "refused"}".take(120), bad = true)
        }

    /** Writes [value] over [draft]'s: shown at once, sent in order, and taken back when it is refused. */
    internal fun <T> save(
        draft: Draft<T>,
        value: T,
        op: String,
        args: JsonObject,
        toast: String? = null,
        then: (JsonObject) -> Unit = {},
    ) {
        draft.write(value)
        run(op, args, toast, inOrder = true, then).invokeOnCompletion { thrown ->
            draft.done(thrown == null && problem == null)
        }
    }

    /** A sealed read (D-FA): a fresh key per read; only this app can open the answer. */
    fun sealed(op: String, args: JsonObject, then: (String) -> Unit) {
        val (private, public) = newSealKey()
        run(op, JsonObject(args + ("key" to JsonPrimitive(public)))) { data ->
            data.str("sealed")?.let { then(unsealed(private, it)) }
        }
    }
}

@Composable
fun rememberOps(client: UiClient): OpRunner {
    val scope = rememberCoroutineScope()
    return remember { OpRunner(client, scope) }
}

/** A view, opening with what it last showed ([UiClient.again]); [fresh]: null until Clark has read it anew. */
@Composable
fun <T> watched(
    client: UiClient,
    view: String,
    args: JsonObject = EMPTY,
    fresh: Boolean = false,
    read: (JsonObject?) -> T,
): T {
    val flow = remember(view, args) { if (fresh) client.watch(view, args) else client.again(view, args) }
    DisposableEffect(flow) { onDispose { client.unwatch(flow) } }
    return read(flow.collectAsState().value)
}

/** [data] as [T]; null when it does not fit. */
inline fun <reified T : Any> decoded(data: JsonObject): T? = runCatching {
    uiWire.decodeFromJsonElement<T>(data)
}
    .getOrNull()

/**
 * A view as its generated class (UiViews.kt); null until it came. One that does not fit this app shows as a failed
 * page.
 */
@Composable
inline fun <reified T : Any> watchedAs(client: UiClient, view: String, args: JsonObject = EMPTY): T? {
    val flow = remember(view, args) { client.watch(view, args) { decoded<T>(it) } }
    DisposableEffect(flow) { onDispose { client.unwatch(flow) } }
    return flow.collectAsState().value
}
