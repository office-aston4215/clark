package com.aston4215.clark.ui

import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.gestures.scrollBy
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.ColumnScope
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.RowScope
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxHeight
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.key
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberUpdatedState
import androidx.compose.runtime.setValue
import androidx.compose.runtime.snapshotFlow
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.draw.drawBehind
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.semantics.role
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.compose.LocalLifecycleOwner
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.filter
import kotlinx.serialization.json.JsonObject

// The Tasks tab on Windows (boards d1, d2, d3; D-FQ): every task in one list, and the picked one's record beside it.
// A session is the record of one run of a task, so there is no Sessions tab.

/** One group of the list. A group with nothing in it is not shown. */
internal class TaskGroup(val title: String, val count: Int, val rows: List<JsonObject>, val events: Boolean = false)

/** The list's groups, in the board's order. [closed]: the closed tasks read so far (`tasks.page`), newest first. */
internal fun taskGroups(v: JsonObject, closed: List<JsonObject>, page: JsonObject?): List<TaskGroup> {
    val open = v.rows("tasks").filter { it.str("closed_at") == null }
    val asks = open.filter { it.flag("asks") }
    val waits = open.filter { it !in asks && it.str("state") == "open" }
    val working = open.filter { it !in asks && it.str("state") != "open" }
    val events = v.rows("events").filter { it.str("state") != "taken" }
    val days = closed.groupBy { it.str("day").orEmpty() }
    val today = page?.str("today")
    val yesterday = page?.str("yesterday")
    return listOf(
            TaskGroup("Not started", events.size, events, events = true),
            TaskGroup("Needs you", asks.size, asks),
            TaskGroup("Running", working.size, working),
            TaskGroup("Queued", waits.size, waits),
        )
        .plus(
            days.map { (day, rows) ->
                when (day) {
                    today -> TaskGroup("Done today", page.int("done_today"), rows)
                    yesterday -> TaskGroup("Yesterday", page.int("done_yesterday"), rows)
                    else -> TaskGroup(monthDay(day), rows.size, rows)
                }
            }
        )
        .filter { it.rows.isNotEmpty() }
}

@Composable
internal fun TasksBoard(
    ops: OpRunner,
    slug: String,
    v: JsonObject,
    stamp: Any,
    start: String?,
    onApprove: () -> Unit,
    onOpen: (String, String) -> Unit,
) {
    val agent = v.obj("agent") ?: EMPTY
    val pages = rememberPages(ops, "tasks.page", args("agent" to slug), "tasks", stamp, "closed_at")
    val groups = taskGroups(v, pages.rows, pages.first)
    val conversation = agent.str("conversation") // Clark's session without a task
    var picked by remember(slug, start) { mutableStateOf(start) }
    var ask by remember { mutableStateOf<TaskAsk?>(null) }
    val shown = picked ?: conversation?.let { "" } ?: groups.firstOrNull { !it.events }?.rows?.firstOrNull()?.str("id")
    Row(Modifier.fillMaxSize(), horizontalArrangement = Arrangement.spacedBy(Space.s12)) {
        Section("Tasks", Modifier.width(300.dp).fillMaxHeight(), meta = "${agent.int("today")} today", fill = true) {
            Column(Modifier.verticalScroll(rememberScrollState())) {
                if (conversation != null)
                    TaskLine("Conversation", "Chat and calls on every device", null, C.fg, shown == "") {
                        picked = ""
                    }
                for (g in groups) {
                    if (g !== groups.first() || conversation != null)
                        Row(
                            Modifier.fillMaxWidth()
                                .padding(top = Space.s8, bottom = Space.s4)
                                .hairline()
                                .padding(top = Space.s8)
                        ) {
                            GroupTitle(g)
                        }
                    else Row(Modifier.padding(bottom = Space.s4)) { GroupTitle(g) }
                    for (r in g.rows) key(r.str("id")) {
                        if (g.events) EventLine(ops, r) { ask = TaskAsk.Drop(r) }
                        else {
                            val look = taskLook(r)
                            TaskLine(
                                r.str("title").orEmpty(),
                                lineWords(r),
                                r.str("closed_at") ?: r.str("created_at"),
                                look.dot,
                                shown == r.str("id"),
                            ) {
                                picked = r.str("id")
                            }
                        }
                    }
                }
                if (pages.first == null)
                    FirstPage(pages.failed, ops.problem, "Tasks", pages::load) {
                        Rows(6, 46.dp, dot = true, trail = null)
                    }
                else if (groups.isEmpty() && conversation == null) Empty("No tasks yet.")
                Older(pages)
            }
        }
        if (shown != null)
            key(shown) {
                TaskRecord(
                    ops,
                    agent,
                    if (shown == "") args("session" to conversation) else args("id" to shown),
                    stamp,
                    Modifier.weight(1f).fillMaxHeight(),
                    { if (it == TaskAsk.Review) onApprove() else ask = it },
                    conversation?.let { { picked = "" } },
                    { to, id -> if (to == slug) picked = id else onOpen(to, id) },
                )
            }
        else
            Section("Record", Modifier.weight(1f).fillMaxHeight()) {
                Empty("Select a task to see what started it and each step it took.")
            }
    }
    ask?.let { TaskDialog(ops, it) { ask = null } }
}

@Composable
private fun RowScope.GroupTitle(g: TaskGroup) {
    Text(g.title, style = T.meta, color = C.fg4, modifier = Modifier.weight(1f))
    if (g.count > 1 || g.events) Text(g.count.toString(), style = T.meta, color = C.fg4)
}

@Composable
private fun TaskLine(title: String, sub: String?, at: String?, dot: Color, on: Boolean, onClick: () -> Unit) {
    val shape = RoundedCornerShape(Radius.xl)
    Column(
        Modifier.fillMaxWidth()
            .clip(shape)
            .background(fade(if (on) C.tint3 else Color.Transparent))
            .pressRow(onClick, shape)
            .padding(horizontal = Space.s10, vertical = Space.s8)
    ) {
        Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(Space.s10)) {
            Dot(dot)
            Text(
                title,
                style = T.bodySm,
                color = C.fg,
                maxLines = 1,
                overflow = TextOverflow.Ellipsis,
                modifier = Modifier.weight(1f),
            )
            if (at != null) Text(shortWhen(at), style = T.meta, color = C.fg4)
        }
        if (!sub.isNullOrBlank())
            Text(
                sub,
                style = T.meta,
                color = C.fg4,
                maxLines = 1,
                overflow = TextOverflow.Ellipsis,
                modifier = Modifier.padding(start = Space.s18),
            )
    }
}

/** What started an event: its trigger's kind as the Triggers tab calls it. */
internal fun eventSource(e: JsonObject): String =
    e.str("source").orEmpty().let { KIND_NAMES[it.substringBefore('.')] ?: it } // "calendar.upcoming" is a calendar's

/** A task's second line; an approval it waits for is said in words, as everywhere. */
internal fun lineWords(t: JsonObject): String =
    t.str("line").orEmpty().let {
        if (t.flag("asks")) "Waiting for approval: ${summarySentence(it.removeSuffix(" waits for your approval"))}"
        else it
    }

/** What waits to start a task: a trigger's event that was not taken, with why it failed. */
@Composable
private fun EventLine(ops: OpRunner, e: JsonObject, onDrop: () -> Unit) {
    val failing = e.str("state") == "failing"
    Column(Modifier.padding(horizontal = Space.s10, vertical = Space.s8)) {
        Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(Space.s10)) {
            Dot(if (failing) C.danger else C.fg4)
            Text(
                eventSource(e),
                style = T.bodySm,
                color = C.fg,
                maxLines = 1,
                overflow = TextOverflow.Ellipsis,
            )
        }
        Text(
            if (failing) "Failed after ${plural(e.int("attempts"), "attempt")}: ${e.str("last_error").orEmpty()}"
            else "Waiting since ${e.str("created_at")?.let(::shortWhen).orEmpty()}",
            style = T.meta,
            color = C.fg4,
            maxLines = 2,
            overflow = TextOverflow.Ellipsis,
            modifier = Modifier.padding(start = Space.s18),
        )
        Row(
            Modifier.padding(start = Space.s18, top = Space.s6),
            horizontalArrangement = Arrangement.spacedBy(Space.s6),
        ) {
            if (failing)
                Btn(
                    "Retry",
                    { ops.run("event.retry", args("id" to e.str("id")), toast = "Retrying") },
                    enabled = !ops.busy,
                    size = BtnSize.Row,
                )
            Btn("Discard", onDrop, size = BtnSize.Row)
        }
    }
}

/** A task's state. One that waits for another Agent waits for nothing the owner does. */
internal fun taskLook(t: JsonObject): Look =
    when {
        t.flag("stalled") -> Means.Failed.look("Stalled")
        t.flag("asks") -> Means.Owner.look("Needs you")
        else ->
            when (t.str("state")) {
                "waiting" -> Means.Rest.look("Waiting")
                "running" -> Means.Live.look("Running")
                "done" -> Means.Rest.look("Done")
                "failed" -> Means.Failed.look("Failed")
                else -> Means.Rest.look("Open")
            }
    }

/** One picked task: its facts, what can be done with it, and its record as a timeline. */
@Composable
private fun TaskRecord(
    ops: OpRunner,
    agent: JsonObject,
    of: JsonObject,
    stamp: Any,
    modifier: Modifier,
    onAsk: (TaskAsk) -> Unit,
    onTalk: (() -> Unit)?,
    onOpen: (String, String) -> Unit,
) {
    var rec by remember { mutableStateOf<JsonObject?>(null) }
    var failed by remember { mutableStateOf(false) }
    var run by remember { mutableStateOf<String?>(null) }
    var raw by remember { mutableStateOf(false) } // each call by its tool's name with all arguments, and the run's cost
    val reads = remember { OneRead() }
    val own = remember {
        ops.aside()
    } // read every 5 s while a task runs: not on the page's error line, and no button waits for it
    fun load() = reads {
        own.run("task.record", of) { rec = it }.also { it.invokeOnCompletion { failed = rec == null } }
    }
    LaunchedEffect(stamp) { load() }
    val r = rec
    val t = r?.obj("task")
    val asks = r?.rows("approvals").orEmpty().isNotEmpty()
    val clark = agent.flag("human_channel")
    Glass(
        modifier.let { if (asks) it.border(1.dp, C.warn.copy(alpha = 0.35f), RoundedCornerShape(Radius.card)) else it }
    ) {
        if (r == null) {
            FirstPage(failed, own.problem, "The record", { load() }) { TranscriptLines() }
            return@Glass
        }
        val runs = r.rows("runs")
        val shown = runs.firstOrNull { it.str("id") == run } ?: runs.lastOrNull()
        Row(verticalAlignment = Alignment.CenterVertically) {
            Text(
                t?.str("title") ?: "Conversation",
                style = T.headline,
                color = C.fg,
                maxLines = 1,
                overflow = TextOverflow.Ellipsis,
                modifier = Modifier.weight(1f),
            )
            val look =
                if (asks) Means.Owner.look("Needs you") else if (t == null) Means.Rest.look("Open") else taskLook(t)
            Text(look.word, style = T.bodySm, color = look.color)
        }
        Row(Modifier.padding(top = Space.s4), horizontalArrangement = Arrangement.spacedBy(Space.s16)) {
            for (f in runFacts(shown, raw)) Text(f, style = T.meta, color = C.fg3, maxLines = 1)
            if (shown != null)
                Text(
                    if (raw) "Hide technical details" else "Technical details ›",
                    style = T.meta,
                    color = C.fg4,
                    maxLines = 1,
                    modifier = Modifier.press { raw = !raw },
                )
        }
        val open = t != null && t.str("closed_at") == null
        if (open || runs.size > 1 || t?.str("state") == "failed")
            Row(
                Modifier.fillMaxWidth().padding(top = Space.s12),
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(Space.s8),
            ) {
                if (runs.size > 1)
                    Segmented(
                        runs.mapIndexed { i, s -> runLabel(i, s, runs.size, t) },
                        runs.indexOf(shown),
                        { run = runs[it].str("id") },
                        small = true,
                    )
                if (open) {
                    if (asks) Btn("Review request", { onAsk(TaskAsk.Review) }, kind = Kind.Primary)
                    if (!t.flag("stalled") && !clark) Btn("Add a note", { onAsk(TaskAsk.Note(t)) })
                    Spacer(Modifier.weight(1f))
                    Btn("Cancel task", { onAsk(TaskAsk.Cancel(t)) })
                } else if (t?.str("state") == "failed")
                    Btn(
                        "Retry",
                        { ops.run("task.retry", args("id" to t.str("id")), toast = "Retrying") },
                        enabled = !ops.busy,
                    )
            }
        Box(Modifier.padding(top = Space.s14).fillMaxWidth().hairline().padding(top = Space.s14)) {
            if (shown == null)
                Column {
                    r.obj("cause")?.let { CauseStep(it, t?.str("created_at"), true) }
                    Empty(noRunText(clark, t))
                    if (clark && t != null && onTalk != null)
                        Text(
                            "Open the conversation ›",
                            style = T.bodySm,
                            color = C.fg,
                            modifier = Modifier.press(onClick = onTalk),
                        )
                }
            // a running task's facts move without the stamp: its record is read again with its lines
            else
                key(shown.str("id")) {
                    Timeline(ops, agent.str("name").orEmpty(), shown, r, stamp, raw, onOpen) { if (t != null) load() }
                }
        }
    }
}

/** "Started 14:02", "3m 12s"; [raw]: also "5 tool calls", "38.2K tokens", "Claude Sonnet 5.6". */
internal fun runFacts(run: JsonObject?, raw: Boolean): List<String> =
    if (run == null) emptyList()
    else
        listOfNotNull(
            run.str("started_at")?.let { "Started ${shortWhen(it)}" },
            duration(run.str("started_at"), run.str("ended_at")).ifEmpty { null },
            plural(run.int("tool_calls"), "tool call").takeIf { raw },
            run.long("tokens")?.takeIf { raw && it > 0 }?.let { "${tokens(it)} tokens" },
            modelName(modelId(run)).takeIf { raw },
        )

/**
 * Under a task no session was opened for. Core works on Clark's own tasks in its conversation, so those never have one.
 */
internal fun noRunText(clark: Boolean, task: JsonObject?): String {
    val closed = task?.str("closed_at") != null
    return when {
        clark -> "Clark ${if (closed) "worked" else "works"} on this in the conversation."
        closed -> "It ended without a run."
        else -> "It has not started yet."
    }
}

/**
 * The calls that wait for the owner. A gated call only files its request and is finished at once; its result is Core's
 * `APPROVAL_WAIT` with that request's summary. Of equal requests, the last calls wait, one for each still pending.
 */
internal fun waitingCalls(items: List<JsonObject>, approvals: List<JsonObject>): Set<String> {
    val results = toolResults(items)
    return approvals
        .groupingBy { it.str("summary") }
        .eachCount()
        .flatMap { (summary, n) ->
            // up to "end your turn.": a summary that begins another does not match it
            val wait = "Waiting for the owner's approval: $summary. Do not close the task; end your turn."
            items
                .filter {
                    it.str("role") == "tool_call" && results[it.obj("content")?.str("id")]?.startsWith(wait) == true
                }
                .takeLast(n)
                .mapNotNull { it.str("id") }
        }
        .toSet()
}

private val OWNER_SAID =
    Regex("^(Message from the owner|Note from the owner|Spoken message from the owner \\(on .*\\)):\n")

/**
 * Who a line of a transcript is from, and its words. Core stores events, results and notices as `user` too
 * (`task_run.py`), so only what it marked as the owner's is "You", without that mark.
 */
internal fun saidBy(role: String?, text: String, agent: String): Pair<String, String> =
    when (role) {
        "assistant" -> agent to text
        "user" -> OWNER_SAID.find(text)?.let { "You" to text.substring(it.range.last + 1) } ?: ("Input" to text)
        else -> "Clark" to text
    }

/** A run before the last did not finish the task; the last one ended as the task did. */
internal fun runLabel(i: Int, run: JsonObject, of: Int, task: JsonObject?): String =
    "Run ${i + 1}, " +
        when {
            i < of - 1 -> "not finished"
            run.str("ended_at") == null -> "running"
            else -> task?.str("state") ?: "done"
        }

@Composable
private fun Timeline(
    ops: OpRunner,
    agentName: String,
    run: JsonObject,
    rec: JsonObject,
    stamp: Any,
    raw: Boolean,
    onOpen: (String, String) -> Unit,
    onBeat: () -> Unit,
) {
    val own = remember { ops.aside() }
    val talk = rec.obj("task") == null // Clark's conversation never ends: it is read from its end
    val lines = remember { Lines(own, run.str("id"), newest = talk) }
    // A task's run is read from its start: past the first page, only "More" goes on.
    fun readOn() {
        if (talk || lines.items == null || !lines.more) lines.load()
    }
    LaunchedEffect(stamp) { readOn() }
    // A run going on writes and finishes calls without changing the stamp: read on, calmly, while its record is open.
    // Not while the window is hidden (the signal [rememberClock] stops on).
    val window by LocalLifecycleOwner.current.lifecycle.currentStateFlow.collectAsState()
    val live =
        window.isAtLeast(Lifecycle.State.STARTED) &&
            run.str("ended_at") == null &&
            rec.obj("task")?.str("state").let { it == null || it == "running" }
    val beat by rememberUpdatedState(onBeat)
    LaunchedEffect(live) {
        while (live) {
            delay(5_000)
            readOn()
            beat()
        }
    }
    val all =
        lines.items ?: return FirstPage(lines.failed, own.problem, "The record", { lines.load() }) { TranscriptLines() }
    val results = toolResults(all)
    val shown = all.filter { it.str("role") in setOf("user", "assistant", "system", "tool_call") }
    val waiting = if (lines.more) emptySet() else waitingCalls(all, rec.rows("approvals"))
    val scroll = rememberScrollState(if (talk) Int.MAX_VALUE else 0) // the conversation opens at its end
    // Rows put in front keep the owner's place; rows read on move the view only when it is at the end.
    if (talk)
        LaunchedEffect(scroll) {
            var max: Int? = null
            var head: String? = null
            snapshotFlow { scroll.maxValue }
                .filter { it != Int.MAX_VALUE }
                .collect { now -> // MAX_VALUE: not laid out yet
                    val first = lines.items?.firstOrNull()?.str("id")
                    max?.let { if (first != head || scroll.value >= it) scroll.scrollBy((now - it).toFloat()) }
                    max = now
                    head = first
                }
        }
    Column(Modifier.verticalScroll(scroll)) {
        if (lines.earlier)
            Box(Modifier.padding(bottom = Space.s10)) {
                Btn("Earlier", { lines.readEarlier() }, enabled = !lines.loading)
            }
        rec.obj("cause")?.let { CauseStep(it, run.str("started_at"), shown.isEmpty()) }
        shown.forEachIndexed { i, item ->
            key(item.str("id")) {
                val c = item.obj("content")
                val last = i == shown.lastIndex && !lines.more
                if (item.str("role") == "tool_call") {
                    val name = c?.str("name").orEmpty()
                    val row = lines.calls[c?.str("call")]
                    val waits = item.str("id") in waiting
                    Step(item.str("created_at"), if (waits) C.warn else C.fg5, last) {
                        val result = results[c?.str("id")]
                        val done = !waits && !asked(result) && succeeded(row, result)
                        Text(toolSentence(name, c?.obj("args"), done), style = T.bodySm, color = C.fg)
                        Row(Modifier.padding(top = Space.s2), horizontalArrangement = Arrangement.spacedBy(Space.s8)) {
                            // the result of a gated call is Core's note to the model (`APPROVAL_WAIT`), also after the
                            // decision
                            Text(
                                when {
                                    waits -> "Waiting for your approval"
                                    asked(result) -> "Approval was requested"
                                    else -> callOutcome(row, result)
                                },
                                style = T.meta,
                                color = if (waits) C.warn else C.fg3,
                                maxLines = 1,
                                overflow = TextOverflow.Ellipsis,
                                modifier = Modifier.weight(1f, fill = false),
                            )
                            // task_split answers with the id of the task it made
                            rec.rows("children")
                                .firstOrNull { ch -> result?.contains(ch.str("id").orEmpty()) == true }
                                ?.let { ch ->
                                    Text(
                                        "Open task ›",
                                        style = T.meta,
                                        color = C.fg,
                                        modifier =
                                            Modifier.press {
                                                onOpen(ch.str("agent").orEmpty(), ch.str("id").orEmpty())
                                            },
                                    )
                                }
                        }
                        if (raw)
                            Text(
                                "$name ${c?.obj("args") ?: EMPTY}",
                                style = T.monoSm,
                                color = C.fg4,
                                modifier = Modifier.padding(top = Space.s4),
                            )
                    }
                } else
                    Step(item.str("created_at"), C.fg, last) {
                        val (who, words) = saidBy(item.str("role"), c?.str("text").orEmpty(), agentName)
                        Text(who, style = T.meta, color = C.fg4)
                        Text(words, style = T.para, color = C.fg)
                    }
            }
        }
        if (lines.more) Btn("More", { lines.load() }, enabled = !lines.loading)
    }
}

internal fun causeLine(c: JsonObject): String =
    when (c.str("kind")) {
        "trigger" -> "Started by a trigger: ${KIND_NAMES[c.str("from")] ?: c.str("from").orEmpty()}"
        "agent" -> "Delegated by ${agentName(c.str("from").orEmpty())}"
        "message" -> "Started by your message"
        else -> "Restarted"
    }

@Composable
private fun CauseStep(c: JsonObject, at: String?, last: Boolean) =
    Step(at, C.fg, last) {
        Text(c.str("text").orEmpty(), style = T.bodySm, color = C.fg, maxLines = 3, overflow = TextOverflow.Ellipsis)
        Text(causeLine(c), style = T.meta, color = C.fg4)
    }

/** Whether a call's result is Core's note that it waits for the owner, not what the tool gave. */
private fun asked(result: String?) = result?.startsWith("Waiting for the owner's approval:") == true

/** One line of the record: its time, a dot on the thread, what happened. */
@Composable
private fun Step(at: String?, dot: Color, last: Boolean, content: @Composable ColumnScope.() -> Unit) {
    Row(horizontalArrangement = Arrangement.spacedBy(Space.s12)) {
        Text(at?.let(::clockTime).orEmpty(), style = T.meta, color = C.fg4, modifier = Modifier.width(34.dp))
        Column(
            Modifier.weight(1f)
                .drawBehind {
                    val x = 4.dp.toPx()
                    drawCircle(dot, x, Offset(x, 9.dp.toPx()))
                    if (!last)
                        drawLine(C.tint4, Offset(x, 18.dp.toPx()), Offset(x, size.height + 2.dp.toPx()), 1.dp.toPx())
                }
                .padding(start = Space.s20, bottom = Space.s12),
            content = content,
        )
    }
}

/** What the owner is asked before a task or an event is changed. */
internal sealed interface TaskAsk {
    class Note(val task: JsonObject) : TaskAsk

    class Cancel(val task: JsonObject) : TaskAsk

    class Drop(val event: JsonObject) : TaskAsk

    data object Review : TaskAsk // the Approvals tab answers it
}

@Composable
internal fun TaskDialog(ops: OpRunner, ask: TaskAsk, onDone: () -> Unit) {
    fun close() {
        ops.problem = null
        onDone()
    }
    when (ask) {
        is TaskAsk.Note -> {
            var text by remember { mutableStateOf("") }
            fun add() {
                if (text.isNotBlank())
                    ops.run(
                        "task.note",
                        args("id" to ask.task.str("id"), "text" to text.trim()),
                        toast = "Note added",
                    ) {
                        onDone()
                    }
            }
            Dialog(
                "Add a note",
                ::close,
                buttons = {
                    Btn("Cancel", ::close)
                    Btn("Add note", ::add, kind = Kind.Primary, enabled = text.isNotBlank() && !ops.busy)
                },
            ) {
                DialogText(ask.task.str("title").orEmpty())
                Input(text, { text = it }, lines = 3, placeholder = "Information for the agent")
                ProblemLine(ops.problem)
            }
        }
        is TaskAsk.Cancel ->
            Dialog(
                "Cancel this task?",
                ::close,
                buttons = {
                    Btn("Keep", ::close)
                    Btn(
                        "Cancel task",
                        {
                            onDone()
                            ops.run(
                                "task.cancel",
                                args("id" to ask.task.str("id"), "reason" to "cancelled by the owner"),
                                toast = "Task cancelled",
                            )
                        },
                        kind = Kind.Danger,
                        enabled = !ops.busy,
                    )
                },
            ) {
                DialogText("“${ask.task.str("title").orEmpty()}” stops now. This cannot be undone.")
            }
        is TaskAsk.Drop ->
            Dialog(
                "Discard this event?",
                ::close,
                buttons = {
                    Btn("Keep", ::close)
                    Btn(
                        "Discard event",
                        {
                            onDone()
                            ops.run("event.drop", args("id" to ask.event.str("id")), toast = "Event discarded")
                        },
                        kind = Kind.Danger,
                        enabled = !ops.busy,
                    )
                },
            ) {
                DialogText(
                    "The event from ${eventSource(ask.event)} is deleted and starts no task. This cannot be undone."
                )
            }
        TaskAsk.Review -> {}
    }
}
