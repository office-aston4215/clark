package com.aston4215.clark.ui

import kotlin.time.Clock
import kotlin.time.ExperimentalTime
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.collectLatest
import kotlinx.coroutines.flow.combine
import kotlinx.coroutines.launch
import kotlinx.serialization.json.JsonObject

private const val KEY = "stop"
private const val RETRY_MS = 5_000L

/**
 * The emergency stop as this device wishes it (owner decision O1). A press is kept in [store] and sent with its own
 * time at once, after each reconnect and after a restart, until ui-api answers. One per process, on the main thread.
 */
class StopSwitch(
    private val client: UiClient,
    private val store: Store,
    private val scope: CoroutineScope = CoroutineScope(SupervisorJob() + Dispatchers.Main),
) {
    private val wish = MutableStateFlow(store.read(KEY)?.let(::jsonObject)) // the op's args
    private val shown = MutableStateFlow(wish.value?.flag("on"))
    private val why = MutableStateFlow<String?>(null)
    /** True: stopping, false: clearing, neither confirmed yet; null: nothing waits. */
    val pending: StateFlow<Boolean?> = shown
    /** Why the last press did nothing, or has not yet; gone at the next one. */
    val problem: StateFlow<String?> = why

    init {
        scope.launch {
            combine(client.connection, wish) { link, w ->
                    if (store.moved(KEY, client.target)) null.also { hold(null) }
                    else w.takeIf { link is Connection.Connected }
                }
                .collectLatest { if (it != null) deliver(it) }
        }
    }

    @OptIn(ExperimentalTime::class)
    fun set(on: Boolean) {
        why.value = null
        hold(args("on" to on, "at" to Clock.System.now().toString()))
    }

    private fun hold(w: JsonObject?) {
        store.write(KEY, w?.toString()) // first: the process may end before the answer
        wish.value = w
        shown.value = w?.flag("on")
    }

    private suspend fun deliver(w: JsonObject) {
        while (true) {
            val answer = client.call("estop.set", w)
            if (answer.message == NOT_CONNECTED) return // the next connection sends it again
            if (wish.value !== w) return // pressed again meanwhile: this answer is not about that press
            why.value =
                when {
                    !answer.ok -> answer.message ?: answer.code
                    answer.data?.flag("applied") == false && answer.data.flag("on") -> "A newer stop is on."
                    else -> null
                }
            // A stop that failed has not happened: it goes out again. A clear that failed leaves the stop on, the safe
            // side.
            if (answer.ok || !w.flag("on")) return hold(null)
            delay(RETRY_MS)
        }
    }
}
