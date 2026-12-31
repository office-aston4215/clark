package com.aston4215.clark.ui

import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.unit.dp
import kotlinx.coroutines.Job
import kotlinx.serialization.json.JsonArray
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive

// A session's transcript: read a page at a time, and shown (the phone's Sessions; Windows shows it as a task's record).

internal fun argsLine(a: JsonObject?): String =
    (a ?: EMPTY).entries.joinToString(", ") { (k, v) ->
        val text = (v as? JsonPrimitive)?.let { if (it.isString) "\"${it.content}\"" else it.content } ?: v.toString()
        "$k=${if (text.length > 48) text.take(47) + "…\"" else text}"
    }

/** The results in a transcript, by their call's id. */
internal fun toolResults(items: List<JsonObject>): Map<String?, String?> =
    items
        .filter { it.str("role") == "tool_result" }
        .associate { it.obj("content")?.str("id") to it.obj("content")?.str("output") }

/**
 * What became of a tool call: from its `tool_calls` row, else (a call from before rows were linked) from its result.
 */
internal fun callOutcome(call: JsonObject?, result: String?): String {
    fun line(s: String?) = s?.lineSequence()?.firstOrNull()?.take(120)
    val outcome = call?.obj("outcome")
    return when {
        call == null -> line(result) ?: "no outcome recorded"
        call.str("finished_at") == null -> "running"
        outcome?.str("state") == "outcome_unknown" -> "outcome unknown"
        outcome?.flag("ok") == true -> line(result ?: outcome.str("output")).orEmpty()
        else -> "failed: ${line(outcome?.str("output") ?: result) ?: outcome?.str("code").orEmpty()}"
    }
}

/** Whether a call did what it says: only then is it told as done. A call from before rows were linked has a result. */
internal fun succeeded(call: JsonObject?, result: String?): Boolean =
    if (call == null) result != null else call.obj("outcome")?.flag("ok") == true

/**
 * A session's transcript (`transcript.page`): read on after the last item, with the calls still running. [newest]: the
 * first read takes the end of it, and [readEarlier] the page before what is held.
 */
internal class Lines(private val ops: OpRunner, private val session: String?, private val newest: Boolean = false) {
    var items by mutableStateOf<List<JsonObject>?>(null)
        private set

    var calls by mutableStateOf<Map<String, JsonObject>>(emptyMap())
        private set

    var more by mutableStateOf(false)
        private set

    var earlier by mutableStateOf(false)
        private set

    var failed by mutableStateOf(false)
        private set

    private val reads = OneRead()
    val loading
        get() = reads.busy

    fun load() = reads {
        failed = false
        val end = newest && items == null
        read(if (end) "before" to Long.MAX_VALUE else "after" to (id(items?.lastOrNull()) ?: 0L)) { page ->
                items = items.orEmpty() + page
                if (end) earlier = page.size >= FULL else more = page.size >= FULL
            }
            .also { it.invokeOnCompletion { failed = items == null } }
    }

    fun readEarlier() = reads {
        read("before" to (id(items?.firstOrNull()) ?: Long.MAX_VALUE)) { page ->
            items = page + items.orEmpty()
            earlier = page.size >= FULL
        }
    }

    private fun id(item: JsonObject?) = item?.str("id")?.toLongOrNull()

    private fun read(from: Pair<String, Long>, take: (List<JsonObject>) -> Unit): Job {
        val running = calls.filterValues { it.str("finished_at") == null }.keys.map(::JsonPrimitive)
        return ops.run(
            "transcript.page",
            args("session" to session, from.first to from.second, "calls" to JsonArray(running)),
        ) { data ->
            take(data.rows("items"))
            calls = calls + data.rows("tool_calls").associateBy { it.str("id").orEmpty() }
        }
    }

    private companion object {
        const val FULL = Pages.PAGE * 4
    } // `transcript.page`'s own limit
}

@Composable
internal fun Transcript(ops: OpRunner, s: JsonObject, agentName: String, stamp: Any) {
    val id = s.str("id")
    val lines = remember(id) { Lines(ops, id) }
    LaunchedEffect(lines, stamp) { lines.load() }
    Section(
        s.str("title") ?: "Session",
        meta =
            listOfNotNull(
                    s.str("started_at")?.let(::shortWhen),
                    modelName(modelId(s)),
                )
                .joinToString(" · "),
    ) {
        val shown = lines.items
        Column(verticalArrangement = Arrangement.spacedBy(Space.s10)) {
            if (shown == null)
                FirstPage(lines.failed, ops.problem, "The transcript", { lines.load() }) { TranscriptLines() }
            else {
                val results = toolResults(shown)
                for (item in shown) {
                    val c = item.obj("content")
                    when (item.str("role")) {
                        "user" -> Said("Input", c?.str("text").orEmpty())
                        "assistant" -> Said(agentName, c?.str("text").orEmpty())
                        "system" -> Said("Clark", c?.str("text").orEmpty())
                        "tool_call" -> CallBox(c, lines.calls[c?.str("call")], results[c?.str("id")])
                    }
                }
                if (shown.isEmpty()) Empty("Nothing in this session.")
                if (lines.more) Btn("More", { lines.load() }, enabled = !lines.loading)
            }
        }
    }
}

/** A tool call in a transcript: what it did, its outcome, and the raw call in a fold. */
@Composable
private fun CallBox(c: JsonObject?, call: JsonObject?, result: String?) {
    val name = c?.str("name").orEmpty()
    Column(
        Modifier.fillMaxWidth()
            .clip(RoundedCornerShape(Radius.xl))
            .border(1.dp, C.tint3, RoundedCornerShape(Radius.xl))
            .background(C.surface.copy(alpha = 0.55f))
            .padding(horizontal = Space.s10, vertical = Space.s8)
    ) {
        Text(toolSentence(name, c?.obj("args"), succeeded(call, result)), style = T.bodySm, color = C.fg)
        Text(callOutcome(call, result), style = T.meta, color = C.fg3)
        Fold("Technical details") { Text("$name(${argsLine(c?.obj("args"))})", style = T.monoSm, color = C.fg4) }
    }
}

/** A labelled block of a transcript: "Input" over its text. */
@Composable
fun Said(label: String, text: String) {
    Column(verticalArrangement = Arrangement.spacedBy(Space.s2)) {
        Text(label, style = T.meta, color = C.fg4)
        Text(text, style = T.para, color = C.fg)
    }
}
