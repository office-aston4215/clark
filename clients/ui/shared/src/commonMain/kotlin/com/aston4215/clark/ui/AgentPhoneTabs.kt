package com.aston4215.clark.ui

import androidx.compose.animation.animateContentSize
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.size
import androidx.compose.runtime.Composable
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.key
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.ExperimentalComposeUiApi
import androidx.compose.ui.Modifier
import androidx.compose.ui.backhandler.BackHandler
import androidx.compose.ui.unit.dp
import kotlinx.serialization.json.JsonObject

// One Agent's Tasks and Sessions on the phone (AgentDetailPhone); Windows' Tasks are in AgentTasks. The other tabs are
// one for both widths: AgentTabs, AgentModel, AgentSettings, AgentTriggers.

/** The tasks as a tree: each after its parent, with its depth. */
fun taskTree(tasks: List<JsonObject>): List<Pair<JsonObject, Int>> {
    val ids = tasks.mapNotNull { it.str("id") }.toSet()
    val children = tasks.groupBy { it.str("parent")?.takeIf { p -> p in ids } }
    val out = mutableListOf<Pair<JsonObject, Int>>()
    fun walk(t: JsonObject, depth: Int) {
        out += t to depth
        children[t.str("id")].orEmpty().forEach { walk(it, depth + 1) }
    }
    children[null].orEmpty().forEach { walk(it, 0) }
    return out
}

private fun taskSub(t: JsonObject): String =
    when {
        t.flag("stalled") -> "Stalled ${(t.str("heartbeat_at")?.let(::secondsSince) ?: 0) / 60} min: no progress"
        t.str("closed_at") != null -> shortWhen(t.str("closed_at")!!)
        else -> t.str("created_at")?.let(::shortWhen).orEmpty()
    }

/** The phone's Tasks and Events; Windows has [TasksBoard]. */
@Composable
internal fun TasksTab(client: UiClient, ops: OpRunner, v: JsonObject) {
    val errors by client.viewErrors.collectAsState()
    val tree = taskTree(v.rows("tasks"))
    val events = v.rows("events")
    fun retry(t: JsonObject) {
        val id = t.str("id")
        fun again() {
            ops.run("task.retry", args("id" to id), toast = "Retrying")
        }
        if (t.str("closed_at") == null)
            ops.run("task.cancel", args("id" to id, "reason" to "cancelled by the owner")) { again() }
        else again()
    }
    var ask by remember { mutableStateOf<TaskAsk?>(null) }
    ask?.let { TaskDialog(ops, it) { ask = null } }
    val failing = events.count { it.str("state") == "failing" }
    val grows = Modifier.animateContentSize(Motion.spec(Motion.PANEL))
    Section("Tasks", meta = "${tree.count { it.first.str("closed_at") == null && it.second == 0 }} open") {
        Column(grows) {
            if ("agent" !in errors)
                ticking(30_000) // "stalled 12 min" is a claim about now: it counts on only while the view is current
            tree.forEachIndexed { i, (t, depth) ->
                key(t.str("id")) {
                    val look = taskLook(t)
                    val retryable = depth == 0 && (t.flag("stalled") || t.str("state") == "failed")
                    ListRow(
                        t.str("title").orEmpty(),
                        (if (depth > 0) "↳ " else "") + taskSub(t),
                        look.dot,
                        first = i == 0,
                        minHeight = 48.dp,
                    ) {
                        if (retryable) Trail("Retry", C.dangerFg) { retry(t) }
                        else if (t.str("closed_at") != null || t.flag("asks")) Trail(look.word, look.color)
                    }
                }
            }
            if (tree.isEmpty()) Empty("No tasks yet.")
        }
    }
    Section("Events", meta = if (failing > 0) "$failing failing" else events.size.toString()) {
        Column(grows) {
            events.forEachIndexed { i, e ->
                key(e.str("id")) {
                    val (dot, sub) =
                        when (e.str("state")) {
                            "failing" ->
                                C.danger to
                                    "Failed after ${plural(e.int("attempts"), "attempt")}: ${e.str("last_error").orEmpty()}"
                            "new" -> C.fg4 to "Waiting since ${e.str("created_at")?.let(::shortWhen).orEmpty()}"
                            else -> C.fg4 to "Started a task ${e.str("created_at")?.let(::shortWhen).orEmpty()}"
                        }
                    ListRow(eventSource(e), sub, dot, first = i == 0, minHeight = 48.dp) {
                        if (e.str("state") == "failing")
                            Trail("Retry") { ops.run("event.retry", args("id" to e.str("id")), toast = "Retrying") }
                        if (e.str("state") in setOf("failing", "new"))
                            Trail("Discard", C.dangerFg) { ask = TaskAsk.Drop(e) }
                    }
                }
            }
            if (events.isEmpty()) Empty("No events waiting.")
        }
    }
}

/** The phone's Sessions; on Windows a session is the record of one run of a task. */
@OptIn(ExperimentalComposeUiApi::class)
@Composable
internal fun SessionsTab(ops: OpRunner, slug: String, agentName: String, stamp: Any) {
    val pages = rememberPages(ops, "sessions.page", args("agent" to slug), "sessions", stamp, "started_at")
    var picked by remember { mutableStateOf<String?>(null) }
    val selected = pages.rows.firstOrNull { it.str("id") == picked }
    // The phone opens a session as its own screen: Back (or "‹ Sessions") returns to the list.
    if (selected != null) {
        BackHandler { picked = null }
        BackLink("Sessions") { picked = null }
        key(selected.str("id")) { Transcript(ops, selected, agentName, stamp) }
    } else
        Section("Sessions", meta = pages.first?.str("total") ?: pages.rows.size.toString()) {
            if (pages.first == null)
                FirstPage(pages.failed, ops.problem, "Sessions", pages::load) {
                    Rows(5, 46.dp, dot = true, trail = null)
                }
            else if (pages.rows.isEmpty()) Empty("No sessions yet.")
            pages.rows.forEachIndexed { i, s ->
                key(s.str("id")) {
                    val calls = s.int("tool_calls")
                    ListRow(
                        s.str("title") ?: modelId(s),
                        listOfNotNull(
                                s.str("started_at")?.let(::shortWhen),
                                if (calls > 0) plural(calls, "tool call") else null,
                            )
                            .joinToString(" · "),
                        if (s.str("state") == "open") C.ok else C.fg4,
                        first = i == 0,
                        minHeight = 48.dp,
                        onClick = { picked = s.str("id") },
                    )
                }
            }
            Older(pages)
        }
}
