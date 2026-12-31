package com.aston4215.clark.ui

import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxHeight
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.offset
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.layout.wrapContentWidth
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.key
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import kotlinx.serialization.json.JsonNull
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.contentOrNull

// The Approvals and Usage tabs on both widths (boards d4, d5; D-FQ; E-20, E-21, E-114).

// ---- Approvals

/** A request's arguments as a letter reads: its short values by name, then the longest text as the body. */
internal fun requestLines(args: JsonObject?): Pair<List<Pair<String, String>>, String?> {
    val all =
        args
            .orEmpty()
            .filterValues { it !is JsonNull }
            .map { (k, v) -> k to ((v as? JsonPrimitive)?.contentOrNull ?: v.toString()) }
    val body = all.filter { '\n' in it.second || it.second.length > 80 }.maxByOrNull { it.second.length }
    return all.filter { it != body }.map { (k, v) -> k.replace('_', ' ').replaceFirstChar(Char::uppercaseChar) to v } to
        body?.second
}

internal fun approvalLook(a: JsonObject): Look =
    when (a.str("state")) {
        "pending" -> Means.Owner.look("Waiting")
        "approved",
        "executing",
        "executed" -> Means.Rest.look("Approved")
        "denied" -> Means.Rest.look("Declined")
        "failed" -> Means.Failed.look("Failed")
        else -> Means.Owner.look("Outcome unknown")
    }

/** Where an approval was decided. */
internal fun via(a: JsonObject) =
    when (val v = a.str("decided_via")) {
        "android" -> "Phone"
        "wear" -> "Watch"
        "windows" -> "Windows"
        "voice" -> "Voice"
        "cli" -> "Task cancelled" // only `task_cancel` writes it
        else -> v ?: "—"
    }

/** A decided request as a row: what was done or asked, and "Approved · Phone · Dec 19". */
internal fun decidedWords(a: JsonObject): Pair<String, String> {
    val tool = a.str("tool")
    val title =
        if (tool == null) a.str("summary").orEmpty()
        else if (a.obj("args") == null) summarySentence(a.str("summary") ?: tool)
        else toolSentence(tool, a.obj("args"), done = a.str("state") == "executed")
    return title to
        (listOf(approvalLook(a).word) +
                (if (a.str("decided_at") == null) emptyList() else listOf(via(a), seenLabel(a.str("decided_at")))))
            .joinToString(" · ")
}

/** The request's title: what it does, never only the tool's name when Clark has words for it. */
internal fun requestTitle(a: JsonObject): String =
    requestArgs(a)?.let { toolSentence(a.str("tool").orEmpty(), it) } ?: a.str("summary").orEmpty()

/** A request's arguments: its row's own, else (the chat's card) those in its summary. */
private fun requestArgs(a: JsonObject): JsonObject? =
    a.obj("args") ?: a.str("summary")?.let(::summaryCall)?.takeIf { it.first == a.str("tool") }?.second

/** All arguments of a request, readable: the short ones by name, the longest text under them; then the raw call. */
@Composable
internal fun RequestFields(a: JsonObject) {
    val args = requestArgs(a)
    val (lines, body) = requestLines(args)
    Column(verticalArrangement = Arrangement.spacedBy(Space.s6)) {
        for ((k, v) in lines) Row(horizontalArrangement = Arrangement.spacedBy(Space.s8)) {
            Text(
                k,
                style = T.bodySm,
                color = C.fg4,
                modifier = Modifier.width(66.dp),
                maxLines = 1,
                overflow = TextOverflow.Ellipsis,
            )
            Text(v, style = T.bodySm, color = C.fg, modifier = Modifier.weight(1f))
        }
        if (body != null)
            Text(
                body,
                style = T.para,
                color = C.fg,
                modifier =
                    Modifier.fillMaxWidth()
                        .hairline(lines.isNotEmpty())
                        .padding(top = if (lines.isEmpty()) 0.dp else Space.s10),
            )
        // The tool is the record's own word, not the Agent's: the owner can see what will really run.
        Fold("Technical details") {
            Text(
                "Tool: ${a.str("tool").orEmpty()}\n${args ?: a.str("summary").orEmpty()}",
                style = T.monoSm,
                color = C.fg3,
            )
        }
    }
}

/** What waits for the owner, then what was decided, on both widths. [onTask] opens a request's task (Windows). */
@Composable
internal fun ApprovalsBoard(ops: OpRunner, slug: String, name: String, stamp: Any, onTask: ((String) -> Unit)?) {
    val phone = isPhone()
    var waiting by remember { mutableStateOf<List<JsonObject>?>(null) }
    val reads = remember(slug) { OneRead() }
    var failed by remember { mutableStateOf(false) }
    fun load() = reads {
        failed = false
        ops.run("approvals.page", args("agent" to slug, "state" to "pending")) { waiting = it.rows("approvals") }
            .also { it.invokeOnCompletion { failed = waiting == null } }
    }
    LaunchedEffect(stamp) { load() }
    val requests: @Composable () -> Unit = {
        if (failed) FirstPage(true, ops.problem, "The waiting requests", { load() }) {}
        for (a in waiting.orEmpty()) key(a.str("id")) {
            Request(ops, name, a, onTask) { waiting = waiting.orEmpty() - a }
        }
    }
    if (phone) {
        requests()
        Earlier(ops, slug, stamp, Modifier)
    } else
        Column(Modifier.fillMaxSize(), verticalArrangement = Arrangement.spacedBy(Space.s12)) {
            // The page scrolls when several wait; one request keeps its card whole.
            Column(
                Modifier.weight(1f, fill = false).verticalScroll(rememberScrollState()),
                verticalArrangement = Arrangement.spacedBy(Space.s12),
            ) {
                requests()
            }
            Earlier(ops, slug, stamp, Modifier.weight(1f).fillMaxWidth())
        }
}

@Composable
private fun Earlier(ops: OpRunner, slug: String, stamp: Any, modifier: Modifier) {
    val phone = isPhone()
    var filter by remember { mutableStateOf<String?>(null) }
    val pages =
        key(filter) {
            rememberPages(
                ops,
                "approvals.page",
                args("agent" to slug, "state" to (filter ?: "decided")),
                "approvals",
                stamp,
            )
        }
    val f = pages.first
    var counts by remember { mutableStateOf<JsonObject?>(null) }
    LaunchedEffect(f) { if (f != null) counts = f }
    val filters = listOf(null to "All", "approved" to "Approved", "declined" to "Declined")
    val tabs =
        @Composable {
            Segmented(
                filters.map { (k, l) -> listOfNotNull(l, counts?.str(k ?: "decided")).joinToString(" ") },
                filters.indexOfFirst { it.first == filter },
                { filter = filters[it].first },
                small = true,
            )
        }
    Section(
        "History",
        modifier,
        fill = !phone,
        header = {
            Spacer(Modifier.weight(1f))
            if (!phone) tabs()
        },
    ) {
        if (phone) Box(Modifier.padding(bottom = Space.s6)) { tabs() }
        Column(if (phone) Modifier else Modifier.verticalScroll(rememberScrollState())) {
            if (f == null)
                FirstPage(pages.failed, ops.problem, "Approvals", pages::load) { Rows(5, 45.dp, trail = 100.dp) }
            else if (pages.rows.isEmpty()) Empty("No decisions yet.")
            pages.rows.forEachIndexed { i, a ->
                key(a.str("id")) {
                    val (what, how) = decidedWords(a)
                    val ink = approvalLook(a).color.let { if (it == C.fg3) C.fg4 else it }
                    val subject = a.obj("args")?.str("subject")
                    if (phone) ListRow(what, subject, first = i == 0, note = how, noteColor = ink)
                    else
                        ListRow(what, subject, first = i == 0, minHeight = 45.dp) {
                            Text(how, style = T.meta, color = ink)
                        }
                }
            }
            Older(pages)
        }
    }
}

@Composable
private fun Request(
    ops: OpRunner,
    name: String,
    a: JsonObject,
    onTask: ((String) -> Unit)?,
    onDone: () -> Unit,
) {
    val phone = isPhone()
    fun decide(yes: Boolean) =
        ops.run(
            "approval.decide",
            args("id" to a.str("id"), "approve" to yes),
            toast = if (yes) "Approved" else "Declined",
        ) {
            onDone()
        }
    val frame =
        Modifier.clip(RoundedCornerShape(Radius.xl))
            .background(C.fieldFaint)
            .border(1.dp, C.tint3, RoundedCornerShape(Radius.xl))
            .heightIn(max = if (phone) 360.dp else 260.dp)
            .verticalScroll(rememberScrollState())
            .padding(horizontal = Space.s14, vertical = Space.s12)
    val reasons =
        @Composable {
            a.str("asked")?.let { Why("Your request", "“$it”") }
            a.str("title")?.let { Why("Task", it) }
            Why(
                "Reason for approval",
                "“${toolAction(a.str("tool").orEmpty())}” requires approval in $name’s approval policy.",
            )
        }
    val since = "Waiting since ${a.str("created_at")?.let(::shortWhen).orEmpty()}"
    Glass(Modifier.fillMaxWidth().border(1.dp, C.warn.copy(alpha = 0.55f), RoundedCornerShape(Radius.card))) {
        Row(horizontalArrangement = Arrangement.spacedBy(Space.s12)) {
            Text(
                requestTitle(a),
                style = T.headline,
                color = C.fg,
                modifier = Modifier.weight(1f),
            )
            if (!phone) Text(since, style = T.bodySm, color = C.warn)
        }
        if (phone) {
            Text(since, style = T.meta, color = C.warn)
            Column(Modifier.padding(top = Space.s12), verticalArrangement = Arrangement.spacedBy(Space.s12)) {
                Column(Modifier.fillMaxWidth().then(frame)) { RequestFields(a) }
                reasons()
            }
        } else
            Row(Modifier.padding(top = Space.s12), horizontalArrangement = Arrangement.spacedBy(Space.s18)) {
                Column(Modifier.weight(1.7f).then(frame)) { RequestFields(a) }
                Column(Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(Space.s10)) { reasons() }
            }
        Row(Modifier.fillMaxWidth().padding(top = Space.s12), horizontalArrangement = Arrangement.spacedBy(Space.s8)) {
            val cell = if (phone) Modifier.weight(1f) else Modifier
            val size = if (phone) BtnSize.Main else BtnSize.Normal
            if (onTask != null) a.str("task_id")?.let { Btn("Open task", { onTask(it) }) }
            if (!phone) Spacer(Modifier.weight(1f))
            Btn("Decline", { decide(false) }, cell, enabled = !ops.busy, size = size)
            Btn("Approve", { decide(true) }, cell, kind = Kind.Primary, enabled = !ops.busy, size = size)
        }
    }
}

@Composable
private fun Why(label: String, text: String) = Column {
    Text(label, style = T.meta, color = C.fg4)
    Text(text, style = T.bodySm, color = C.fg, maxLines = 6, overflow = TextOverflow.Ellipsis)
}

// ---- Usage

@Composable
internal fun UsageBoard(ops: OpRunner, slug: String, model: String?, stamp: Any) {
    var span by remember { mutableStateOf(30) }
    var data by remember(slug) { mutableStateOf<Pair<Int, JsonObject>?>(null) } // and the days it was read for
    var failed by remember(slug) { mutableStateOf(false) }
    val reads = remember(slug) { OneRead() }
    fun load() = reads {
        failed = false
        val asked = span
        ops.run("usage.page", args("agent" to slug, "span" to asked)) { data = asked to it }
            .also { it.invokeOnCompletion { failed = data == null } }
    }
    LaunchedEffect(slug, span, stamp) { load() }
    val (readSpan, d) = data ?: return FirstPage(failed, ops.problem, "Usage", { load() }) { AgentUsage() }
    val phone = isPhone()
    val totals = d.rows("totals")
    fun n(t: JsonObject, k: String) = t.long(k) ?: 0L
    val input = totals.sumOf { n(it, "input") }
    val output = totals.sumOf { n(it, "output") }
    val days = d.rows("days")
    Column(
        if (phone) Modifier else Modifier.fillMaxSize().verticalScroll(rememberScrollState()),
        verticalArrangement = Arrangement.spacedBy(Space.s12),
    ) {
        Section(
            "Usage",
            header = {
                Spacer(Modifier.weight(1f))
                Segmented(
                    listOf("7 days", "30 days"),
                    if (span == 7) 0 else 1,
                    { span = if (it == 0) 7 else 30 },
                    small = true,
                )
            },
        ) {
            Row(
                Modifier.padding(bottom = Space.s10),
                verticalAlignment = Alignment.Bottom,
                horizontalArrangement = Arrangement.spacedBy(Space.s10),
            ) {
                Text(tokens(input + output), style = T.display1, color = C.fg)
                Text("tokens", style = T.bodySm, color = C.fg3)
                Spacer(Modifier.weight(1f))
                Text(plural(d.int("sessions"), "run"), style = T.bodySm, color = C.fg3)
            }
            DayBars(days.map { n(it, "tokens") }, days.map { it.str("day")?.let(::monthDay).orEmpty() })
            Column(Modifier.padding(top = Space.s12)) {
                Facts(usageFacts(d, input, output))
                unpricedWord(d)?.let { Text(it, style = T.meta, color = C.warn) }
            }
        }
        Section("Largest tasks", Modifier.fillMaxWidth(), meta = "$readSpan days") {
            val heavy = d.rows("heaviest")
            if (heavy.isEmpty()) Empty("No task used a model in these days.")
            heavy.forEachIndexed { i, t ->
                ListRow(t.str("title").orEmpty(), t.str("at")?.let(::monthDay), first = i == 0, minHeight = 46.dp) {
                    val share = n(t, "tokens") * 100 / (input + output).coerceAtLeast(1)
                    Trail("${tokens(n(t, "tokens"))} tokens · ${if (share < 1) "under 1" else share}%", C.fg)
                }
            }
        }
        Column(Modifier.onAurora()) {
            Fold("Technical details") {
                Glass(Modifier.fillMaxWidth()) {
                    Text("Tokens by model", style = T.label, color = C.fg)
                    val byModel = totals.sortedByDescending { n(it, "input") + n(it, "output") }
                    if (byModel.isEmpty()) Empty("No model used in these days.")
                    byModel.forEachIndexed { i, t ->
                        val m = t.str("model").orEmpty()
                        ListRow(
                            modelName(m),
                            agentProvider(m.substringBefore("/")) + if (m == model) ", in use now" else "",
                            first = i == 0,
                        ) {
                            Trail("${tokens(n(t, "input"))} in, ${tokens(n(t, "output"))} out", C.fg)
                        }
                    }
                }
            }
        }
    }
}

/** What the tokens were, and what they cost at the providers' list prices; no price before Core has read one. */
internal fun usageFacts(d: JsonObject, input: Long, output: Long): List<Pair<String, String>> =
    listOfNotNull(
        "Input tokens" to tokens(input),
        "Output tokens" to tokens(output),
        if (d.flag("priced"))
            "At list prices" to amount((d.num("prompt_usd") ?: 0.0) + (d.num("output_usd") ?: 0.0), "usd")
        else null,
    )

/** The distance between two scale lines: 1, 2 or 5 times a power of ten, two to five of them under [top]. */
internal fun scaleStep(top: Long): Long {
    var ten = 1L
    while (ten * 10 <= top) ten *= 10
    return when {
        top >= ten * 5 -> ten * 2
        top >= ten * 2 -> ten
        else -> (ten / 2).coerceAtLeast(1L)
    }
}

/** Thin bars over scale lines; the highest and today's say their value, and each seventh day its date. */
@Composable
private fun DayBars(values: List<Long>, labels: List<String>) {
    if (values.isEmpty()) return
    val top = values.max().coerceAtLeast(1L)
    val step = scaleStep(top)
    val plot = 116.dp
    val grow = rememberGrow()
    val high = values.indexOf(top)
    Box(Modifier.fillMaxWidth().padding(top = Space.s18).height(plot)) {
        for (k in 0..(top / step)) {
            val y = plot * (1f - (k * step).toFloat() / top)
            Box(Modifier.offset(y = y).fillMaxWidth().height(1.dp).background(C.tint2))
            if (k > 0)
                Text(
                    tokens(k * step),
                    style = T.meta,
                    color = C.fg4,
                    modifier = Modifier.align(Alignment.TopEnd).offset(y = y - 18.dp),
                )
        }
        Row(Modifier.fillMaxSize().padding(end = 44.dp), verticalAlignment = Alignment.Bottom) {
            values.forEachIndexed { i, v ->
                val tall = plot * (grow * v / top)
                Box(
                    Modifier.weight(1f).fillMaxHeight(),
                    contentAlignment = Alignment.BottomCenter,
                ) { // the value lies over the plot: it takes no height from its bar
                    if (i == values.lastIndex || i == high && i < values.lastIndex - 1)
                        Text(
                            tokens(v),
                            style = T.meta,
                            color = C.fg,
                            softWrap = false,
                            modifier = Modifier.offset(y = -tall - 2.dp).wrapContentWidth(unbounded = true),
                        )
                    Box(
                        Modifier.width(12.dp)
                            .height(tall)
                            .clip(RoundedCornerShape(topStart = 2.dp, topEnd = 2.dp))
                            .background(C.fg.copy(alpha = if (i == values.lastIndex) 1f else 0.4f))
                    )
                }
            }
        }
    }
    Row(Modifier.fillMaxWidth().padding(top = Space.s6, end = 44.dp)) {
        labels.forEachIndexed { i, l ->
            val last = i == labels.lastIndex
            Box(Modifier.weight(1f), contentAlignment = Alignment.Center) {
                if (last || i % 7 == 0 && i < labels.lastIndex - 2)
                    Text(
                        if (last) "Today" else l,
                        style = T.meta,
                        color = C.fg4,
                        softWrap = false,
                        modifier = Modifier.wrapContentWidth(unbounded = true),
                    )
            }
        }
    }
}
