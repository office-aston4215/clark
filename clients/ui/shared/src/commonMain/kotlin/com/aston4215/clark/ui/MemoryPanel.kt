package com.aston4215.clark.ui

import androidx.compose.animation.animateContentSize
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.ColumnScope
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.selection.selectable
import androidx.compose.foundation.shape.CircleShape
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
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.draw.drawBehind
import androidx.compose.ui.draw.rotate
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.semantics.stateDescription
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.IntOffset
import androidx.compose.ui.unit.dp
import kotlinx.serialization.json.JsonArray
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive

/*
 * The panel beside the Memory map (Windows) and the sheet under it (phone), boards W-30a and A-30a: what Clark learned
 * today, what it asks, where it reads; one person or thing; what a search found. A memory opens in its place.
 */

/** How well founded a memory is. */
fun sureLabel(status: String?): String =
    when (status) {
        "confirmed_fact" -> "Confirmed by you"
        "owner_statement" -> "Stated by you"
        "external_info" -> "External source"
        "inference" -> "Inferred"
        else -> "Unknown"
    }

/** "14:20" for today, "Dec 18" before. */
private fun shortWhen(iso: String?) = whenLabel(iso).removePrefix("today ").replaceFirstChar(Char::uppercaseChar)

/** "Today 14:20", "Dec 18 10:24". */
private fun longWhen(iso: String?): String =
    iso?.takeIf(String::isNotEmpty)?.let { "${dayLabel(it).substringAfter(", ")} ${clockTime(it)}" }.orEmpty()

/** Inside a sentence: "today 14:20", "Dec 18 10:24". */
private fun String.lowerDay() = replace("Today", "today").replace("Yesterday", "yesterday")

/** Who a memory is from: the document it was read in, else its writer. */
fun sourceLabel(m: JsonObject): String = if (m.str("document_id") != null) "Document" else writerLabel(m.str("writer"))

/** How many names a search shows. */
internal const val SHOWN_NAMES = 6

/** Under a cut list of [total] names. */
@Composable
internal fun MoreNames(total: Int) {
    if (total > SHOWN_NAMES)
        Text(
            "First $SHOWN_NAMES of ${grouped(total)}. Type more of the name.",
            style = T.meta,
            color = C.fg4,
            modifier = Modifier.padding(vertical = Space.s6),
        )
}

/** A full page says so: there may be more. */
fun resultCount(n: Int, limit: Int): String = if (n >= limit) "First $n" else "$n found"

/** Why there is no review: the process's own beat decides, not the failed call. */
fun reviewTitle(status: JsonObject?): String =
    if (status?.rows("processes").orEmpty().any { it.str("name") == "memory" && it["up"] != null && !it.flag("up") })
        "Memory is not running"
    else "The review did not load"

/** The scrolling part of the panel. */
@Composable
internal fun PanelBody(content: @Composable ColumnScope.() -> Unit) =
    Column(
        Modifier.fillMaxSize()
            .verticalScroll(rememberScrollState())
            .padding(start = Space.s18, end = Space.s18, bottom = Space.s12),
        content = content,
    )

// ---- a memory

/** What a memory's row says without being opened: its tag, New before what waits for the owner. */
private fun memoryTag(m: JsonObject): Pair<String, Color>? =
    when {
        m.flag("conflict") || m.str("status") == "contested" -> "Conflict" to C.warn
        m.flag("stale") -> "Outdated?" to C.warn
        m.flag("new") -> "New" to C.fg3
        else -> null
    }

/** One memory: its words over who wrote it and when; opened, its facts and what can be done with it. */
@Composable
internal fun MemoryRow(
    client: UiClient,
    ops: OpRunner,
    m: JsonObject,
    first: Boolean,
    open: Boolean,
    onOpen: (String?) -> Unit,
) {
    val id = m.str("id").orEmpty()
    Column(Modifier.fillMaxWidth().hairline(!first).animateContentSize(Motion.spec(Motion.PANEL))) {
        Row(
            Modifier.fillMaxWidth()
                .semantics { stateDescription = if (open) "Open" else "Closed" }
                .pressRow({ onOpen(if (open) null else id) })
                .padding(vertical = Space.s10),
            horizontalArrangement = Arrangement.spacedBy(Space.s10),
        ) {
            Column(Modifier.weight(1f)) {
                Text(
                    m.str("content").orEmpty(),
                    style = if (isPhone()) T.body else T.bodySm,
                    color = C.fg,
                    maxLines = if (open) Int.MAX_VALUE else 3,
                    overflow = TextOverflow.Ellipsis,
                )
                Text(
                    listOf(sourceLabel(m), shortWhen(m.str("created_at")))
                        .filter(String::isNotEmpty)
                        .joinToString(" · "),
                    style = T.meta,
                    color = C.fg4,
                    maxLines = 1,
                )
            }
            memoryTag(m)?.let { (text, color) ->
                Tag(text, color, border = if (color == C.warn) C.warn.copy(alpha = 0.4f) else C.tint4)
            }
        }
        if (open) OpenMemory(client, ops, id, onOpen)
    }
}

/** A memory's facts and actions; editing and the question before deleting take the actions' place. */
@Composable
private fun OpenMemory(client: UiClient, ops: OpRunner, id: String, onOpen: (String?) -> Unit) {
    val item = watched(client, "memory.item", args("id" to id)) { it }
    var editing by remember(id) { mutableStateOf<String?>(null) }
    var deleting by remember(id) { mutableStateOf(false) }
    Column(Modifier.fillMaxWidth().padding(bottom = Space.s12), verticalArrangement = Arrangement.spacedBy(Space.s12)) {
        if (item == null) {
            Loaded(item, client, "memory.item", what = "This memory", skeleton = { FactLines(4) }) {}
            return@Column
        }
        if (item.flag("gone")) {
            Text("This memory no longer exists.", style = T.meta, color = C.fg4)
            return@Column
        }
        val doc = item.obj("document")
        Column(verticalArrangement = Arrangement.spacedBy(Space.s4)) {
            for ((k, v) in
                listOf(
                    "Certainty" to sureLabel(item.str("epistemic_status")),
                    "Source" to
                        (doc?.let { it.str("title") ?: it.str("uri") }
                            ?: item.obj("source")?.str("uri")
                            ?: writerLabel(item.str("writer"))),
                    "Added" to longWhen(item.str("created_at")),
                    "About" to item.rows("entities").joinToString(", ") { ownName(it) }.ifEmpty { "Not linked yet" },
                )) Row {
                Text(k, style = T.meta, color = C.fg4, modifier = Modifier.width(88.dp))
                Text(v, style = T.meta, color = C.fg, modifier = Modifier.weight(1f))
            }
        }
        val text = editing
        when {
            text != null -> {
                Input(text, { editing = it }, Modifier.fillMaxWidth(), lines = 3)
                Row(Modifier.fillMaxWidth(), Arrangement.spacedBy(Space.s6, Alignment.End)) {
                    Btn("Cancel", { editing = null })
                    // the new text is a new memory that takes this one's place: it is the one left open
                    Btn(
                        "Save",
                        {
                            ops.run("mem.add", args("content" to text.trim(), "supersedes" to id), toast = "Saved") {
                                onOpen(it.str("id"))
                            }
                        },
                        kind = Kind.Primary,
                        enabled = text.isNotBlank() && text.trim() != item.str("content") && !ops.busy,
                    )
                }
            }
            deleting -> {
                Text(
                    "Delete this memory?" +
                        if (item.flag("replaced")) " The memory it replaced becomes current again." else "",
                    style = T.bodySm,
                    color = C.fg,
                )
                Row(Modifier.fillMaxWidth(), Arrangement.spacedBy(Space.s6, Alignment.End)) {
                    Btn("Cancel", { deleting = false })
                    Btn(
                        "Delete",
                        { ops.run("mem.rm", args("id" to id), toast = "Deleted") { onOpen(null) } },
                        kind = Kind.Danger,
                        enabled = !ops.busy,
                    )
                }
            }
            else ->
                Row(Modifier.fillMaxWidth(), Arrangement.spacedBy(Space.s6)) {
                    if (item.str("document_id") == null && item.str("epistemic_status") != "confirmed_fact")
                        Btn(
                            "Confirm",
                            { ops.run("mem.confirm", args("id" to id), toast = "Confirmed") },
                            enabled = !ops.busy,
                        )
                    Btn("Edit", { editing = item.str("content").orEmpty() })
                    Spacer(Modifier.weight(1f))
                    Btn("Delete", { deleting = true }, kind = Kind.DangerOutline)
                }
        }
    }
}

/** An entity of `memory.item` by name; the owner, whom extraction calls "I", is "You". */
private fun ownName(e: JsonObject) =
    e.str("name").orEmpty().let { n ->
        if ((strings(e, "aliases") + n).any { it.lowercase() in OWNER_WORDS }) "You" else n
    }

/** How extraction names the owner (core/src/clark/memory/worker/extract.py). */
private val OWNER_WORDS = setOf("i", "me", "나", "owner", "you")

// ---- nobody picked: Today, Review, Sources

@Composable
internal fun ColumnScope.PanelTabs(
    client: UiClient,
    ops: OpRunner,
    map: JsonObject?,
    memory: JsonObject?,
    at: MemoryAt,
    go: (MemoryAt) -> Unit,
) {
    val today = map?.obj("today")
    Tabs(
        listOf(
            "Today" + today?.let { " ${grouped(it.int("count"))}" }.orEmpty(),
            "Review" + map?.let { " ${it.int("review")}" }.orEmpty(),
            "Sources",
        ),
        at.tab,
        { go(at.copy(tab = it, open = null)) },
        Modifier.padding(start = Space.s18, end = Space.s18, top = if (isPhone()) 0.dp else Space.s14),
        halo = false,
    )
    FadeSwap(at.tab, Modifier.weight(1f)) { tab ->
        PanelBody {
            ProblemLine(ops.problem)
            Stale(client, if (tab == 0) "memory.cloud" else "memory", "memory.item")
            when (tab) {
                0 ->
                    Loaded(map, client, "memory.cloud", what = "Memory", skeleton = { Rows(5, 55.dp, trail = null) }) {
                        val last = today?.rows("last").orEmpty()
                        if (last.isEmpty())
                            Text(
                                "No memories added today.",
                                style = T.bodySm,
                                color = C.fg4,
                                modifier = Modifier.padding(vertical = Space.s14),
                            )
                        last.forEachIndexed { i, m ->
                            key(m.str("id")) {
                                MemoryRow(client, ops, m, i == 0, at.open == m.str("id")) { go(at.copy(open = it)) }
                            }
                        }
                        val more = (today?.int("count") ?: 0) - last.size
                        if (more > 0)
                            Text(
                                "and ${grouped(more)} more today",
                                style = T.meta,
                                color = C.fg4,
                                modifier = Modifier.fillMaxWidth().hairline().padding(vertical = Space.s10),
                            )
                    }
                1 ->
                    Loaded(
                        memory,
                        client,
                        "memory",
                        what = "The review",
                        skeleton = { Rows(3, 120.dp, dot = true, trail = null) },
                    ) {
                        ReviewList(it, ops)
                    }
                else ->
                    Loaded(memory, client, "memory", what = "Sources", skeleton = { Rows(6, 52.dp, trail = 60.dp) }) {
                        Sources(it, map, ops, go = { go(at.copy(add = 2)) })
                    }
            }
        }
    }
}

@Composable
private fun ReviewList(memory: JsonObject, ops: OpRunner) {
    val review = (memory["review"] as? JsonArray)?.filterIsInstance<JsonObject>()
    val status by LocalShell.current.status.collectAsState()
    when {
        review == null -> Notice(I.warning, reviewTitle(status), memory.str("review_problem"), danger = true)
        review.isEmpty() ->
            Notice(I.check, "Nothing to review", "Conflicts, duplicates and memories that may be outdated appear here.")
        else -> review.forEachIndexed { i, c -> key(c.str("id")) { ReviewItem(c, ops, i == 0) } }
    }
}

/** What the buttons of a review item do, as `mem.resolve`, `mem.dismiss` and `mem.outdated` do it. */
private fun reviewEffect(kind: String?) =
    when (kind) {
        "conflict" -> "Select the correct one: the other is replaced by it and no longer used."
        "duplicate" -> "Merge keeps the selected one; the other is replaced by it."
        else -> "An outdated memory stays stored and is no longer used."
    }

/** One question: two memories that disagree or repeat (one is picked), or one that may be outdated. */
@Composable
internal fun ReviewItem(c: JsonObject, ops: OpRunner, first: Boolean) {
    val kind = c.str("kind")
    val sides = listOfNotNull(c.obj("a"), c.obj("b"))
    var picked by remember { mutableStateOf(0) }
    // one answer per question: its buttons stay off from the click until it leaves (or the op is refused)
    var pending by remember { mutableStateOf(false) }
    fun send(op: String, vararg more: Pair<String, Any?>) {
        pending = true
        ops.run(op, args("pair" to c.str("id"), *more)).invokeOnCompletion { if (ops.problem != null) pending = false }
    }
    Column(
        Modifier.fillMaxWidth().hairline(!first).padding(vertical = Space.s14),
        verticalArrangement = Arrangement.spacedBy(Space.s8),
    ) {
        Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(Space.s8)) {
            Dot(if (kind == "duplicate") C.fg3 else C.warn, 7.dp)
            Text(
                when (kind) {
                    "conflict" -> "Conflict"
                    "duplicate" -> "Duplicate"
                    else -> "Possibly outdated"
                },
                style = T.label,
                color = C.fg,
            )
            Text(
                c.str("about").orEmpty(),
                style = T.bodySm,
                color = C.fg3,
                maxLines = 1,
                overflow = TextOverflow.Ellipsis,
            )
        }
        c.str("reason")?.takeIf(String::isNotEmpty)?.let {
            Text(it.replaceFirstChar(Char::uppercaseChar), style = T.meta, color = C.fg3)
        }
        sides.forEachIndexed { i, m ->
            val shape = RoundedCornerShape(Radius.x2)
            val chosen = kind != "stale" && picked == i
            Column(
                Modifier.fillMaxWidth()
                    .clip(shape)
                    .background(C.field)
                    .border(1.dp, if (chosen) C.fg else C.tint3, shape)
                    .then(
                        if (kind == "stale") Modifier
                        else Modifier.selectable(chosen, role = Role.RadioButton) { picked = i }
                    )
                    .padding(horizontal = Space.s12, vertical = Space.s10)
            ) {
                Text(m.str("content").orEmpty(), style = if (isPhone()) T.body else T.bodySm, color = C.fg)
                Text(
                    listOf(
                            "Source: ${sourceLabel(m)}".takeIf { sourceLabel(m).isNotEmpty() },
                            longWhen(m.str("created_at")),
                        )
                        .filterNot(String?::isNullOrEmpty)
                        .joinToString(" · "),
                    style = T.meta,
                    color = C.fg4,
                )
            }
        }
        Text(reviewEffect(kind), style = T.meta, color = C.fg4)
        Row(Modifier.fillMaxWidth(), Arrangement.spacedBy(Space.s6, Alignment.End)) {
            when (kind) {
                "conflict" -> Btn("Keep both", { send("mem.dismiss") }, enabled = !pending)
                "duplicate" -> Btn("Keep both", { send("mem.dismiss", "note" to "not the same") }, enabled = !pending)
                else -> Btn("Mark outdated", { send("mem.outdated") }, enabled = !pending)
            }
            Btn(
                when (kind) {
                    "conflict" -> "Keep this one"
                    "duplicate" -> "Merge"
                    else -> "Still valid"
                },
                { send("mem.resolve", "keep" to sides.getOrNull(picked)?.str("id")) },
                kind = Kind.Primary,
                enabled = !pending,
            )
        }
    }
}

/** What Clark reads and who reads it: folders, what could not be read, the apps with access. */
@Composable
private fun Sources(memory: JsonObject, map: JsonObject?, ops: OpRunner, go: () -> Unit) {
    var open by remember { mutableStateOf<String?>(null) }
    var removing by remember { mutableStateOf<JsonObject?>(null) }
    var leaving by remember { mutableStateOf<JsonObject?>(null) }
    val sources = memory.rows("sources")
    val problems = memory.rows("problems")
    val bad = sources.flatMap { it.rows("unreadable") }
    fun toggle(key: String) {
        open = if (open == key) null else key
    }
    Row(
        Modifier.fillMaxWidth().padding(top = Space.s12, bottom = Space.s4),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        Column(Modifier.weight(1f)) {
            Text("Sources", style = T.label, color = C.fg)
            Text(
                listOfNotNull(
                        counted(sources.sumOf { it.int("read") }, "file"),
                        map?.get("documents")?.let { counted(map.int("documents"), "document") },
                        memory.int("waiting").takeIf { it > 0 }?.let { "${grouped(it)} waiting" },
                    )
                    .joinToString(" · "),
                style = T.meta,
                color = C.fg4,
            )
        }
        Btn("Add folder", go, icon = I.plus)
    }
    if (sources.isEmpty())
        Text(
            "No folders yet. Every file in a folder you add is read.",
            style = T.bodySm,
            color = C.fg4,
            modifier = Modifier.padding(vertical = Space.s10),
        )
    for (s in sources) key(s.str("id")) {
        Fold(
            (if (s.str("kind") == "drive") "Drive › " else "") + sourceName(s),
            sourceSub(s),
            counted(s.int("read"), "file"),
            open == s.str("id"),
            { toggle(s.str("id").orEmpty()) },
            warn = s.str("problem") != null,
        ) {
            Row(horizontalArrangement = Arrangement.spacedBy(Space.s6)) {
                Btn(
                    "Read again",
                    { ops.run("ingest.rescan", args("id" to s.str("id")), toast = "Reading again") },
                    enabled = !ops.busy,
                    size = BtnSize.Row,
                )
                Btn("Stop reading", { removing = s }, kind = Kind.QuietDanger, size = BtnSize.Row)
            }
        }
    }
    if (bad.isNotEmpty())
        Fold(
            "${counted(bad.size, "file")} could not be read",
            null,
            "",
            open == "bad",
            { toggle("bad") },
            warn = true,
        ) {
            for (f in bad) NameValue(
                f.str("title") ?: f.str("key").orEmpty().substringAfterLast('\\').substringAfterLast('/'),
                f.str("problem").orEmpty(),
            )
        }
    if (problems.isNotEmpty())
        Fold("${grouped(problems.size)} not read yet", null, "", open == "late", { toggle("late") }, warn = true) {
            for (p in problems) Row(
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(Space.s8),
            ) {
                Column(Modifier.weight(1f)) {
                    Text(
                        p.str("title").orEmpty(),
                        style = T.meta,
                        color = C.fg2,
                        maxLines = 1,
                        overflow = TextOverflow.Ellipsis,
                    )
                    Text(
                        "${p.str("problem")} · ${p.str("retry_at")?.let { "next try ${longWhen(it).lowerDay()}" } ?: "waiting for its turn"}",
                        style = T.meta,
                        color = C.fg4,
                    )
                }
                Btn(
                    "Retry",
                    { ops.run("mem.retry", args("id" to p.str("id")), toast = "Retrying") },
                    enabled = !ops.busy,
                    size = BtnSize.Row,
                )
            }
        }
    Text(
        "Apps with access",
        style = T.label,
        color = C.fg,
        modifier = Modifier.padding(top = Space.s20, bottom = Space.s4),
    )
    val clients = memory.rows("clients")
    if (clients.isEmpty())
        Text("No app has access.", style = T.bodySm, color = C.fg4, modifier = Modifier.padding(vertical = Space.s10))
    for (c in clients) key(c.str("client_id")) {
        val saved = strings(c, "rights")
        val draft = remember { Draft(saved) }
        LaunchedEffect(saved) { draft.view(saved) }
        val rights = draft.shown
        Fold(
            c.str("client_name").orEmpty(),
            c.str("last_used")?.let { "Last used ${longWhen(it).lowerDay()}" } ?: "Never used",
            rights.joinToString(", ").replaceFirstChar(Char::uppercaseChar),
            open == c.str("client_id"),
            { toggle(c.str("client_id").orEmpty()) },
        ) {
            for (r in listOf("read", "write", "delete")) Row(verticalAlignment = Alignment.CenterVertically) {
                Text(
                    when (r) {
                        "read" -> "Read memories"
                        "write" -> "Add memories"
                        else -> "Delete memories"
                    },
                    style = T.meta,
                    color = C.fg2,
                    modifier = Modifier.weight(1f),
                )
                // an app keeps at least one right: to take the last one is to disconnect it
                Toggle(r in rights, saving = draft.saving) { on ->
                    val next = if (on) rights + r else rights - r
                    if (next.isEmpty()) leaving = c
                    else {
                        draft.write(next)
                        ops.run(
                                "client.rights",
                                args(
                                    "client_id" to c.str("client_id"),
                                    "rights" to JsonArray(next.map(::JsonPrimitive)),
                                ),
                                toast = "Saved",
                                inOrder = true,
                            )
                            .invokeOnCompletion { thrown -> draft.done(thrown == null && ops.problem == null) }
                    }
                }
            }
            Btn(
                "Disconnect",
                { leaving = c },
                Modifier.flushStart(),
                kind = Kind.QuietDanger,
                size = BtnSize.Row,
            )
        }
    }
    removing?.let { s ->
        ConfirmDialog(
            "Stop reading ${sourceName(s)}?",
            "Every document read from it is deleted from memory. The files themselves are not touched.",
            "Stop reading",
            { ops.run("ingest.rm", args("id" to s.str("id")), toast = "Removed") },
        ) {
            removing = null
        }
    }
    leaving?.let { c ->
        ConfirmDialog(
            "Disconnect ${c.str("client_name")}?",
            "It loses access at once. Only a new consent gives it memory again.",
            "Disconnect",
            { ops.run("client.rm", args("client_id" to c.str("client_id")), toast = "Disconnected") },
        ) {
            leaving = null
        }
    }
}

/** A Drive folder by the name it was picked by, any other source by where it is. */
internal fun sourceName(s: JsonObject): String = s.str("name") ?: s.str("location").orEmpty()

/** A source's line: its problem, else what it is and when Clark reads it. */
fun sourceSub(s: JsonObject): String =
    s.str("problem")
        ?: if (s.str("kind") == "drive")
            "${s.str("account")} · " +
                (if (s.flag("enabled"))
                    s.str("checked_at")?.let { "checked ${longWhen(it).lowerDay()}" } ?: "not checked yet"
                else "off")
        else "Main PC · ${if (s.flag("enabled")) "read when a file changes" else "off"}"

/** "name ...... value" with the name cut first. */
@Composable
private fun NameValue(name: String, value: String) =
    Row(horizontalArrangement = Arrangement.spacedBy(Space.s10)) {
        Text(
            name,
            style = T.meta,
            color = C.fg2,
            maxLines = 1,
            overflow = TextOverflow.Ellipsis,
            modifier = Modifier.weight(1f),
        )
        Text(value, style = T.meta, color = C.fg4)
    }

/** A row that opens in its place. */
@Composable
private fun Fold(
    title: String,
    sub: String?,
    end: String,
    open: Boolean,
    toggle: () -> Unit,
    warn: Boolean = false,
    content: @Composable ColumnScope.() -> Unit,
) {
    Column(Modifier.fillMaxWidth().hairline().animateContentSize(Motion.spec(Motion.PANEL))) {
        Row(
            Modifier.fillMaxWidth()
                .semantics { stateDescription = if (open) "Open" else "Closed" }
                .pressRow(toggle)
                .padding(vertical = Space.s8),
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(Space.s10),
        ) {
            Column(Modifier.weight(1f)) {
                Text(
                    title,
                    style = if (isPhone()) T.body else T.bodySm,
                    color = if (warn && sub == null) C.warn else C.fg,
                    maxLines = 1,
                    overflow = TextOverflow.Ellipsis,
                )
                if (sub != null)
                    Text(
                        sub,
                        style = T.meta,
                        color = if (warn) C.warn else C.fg4,
                        maxLines = 2,
                        overflow = TextOverflow.Ellipsis,
                    )
            }
            if (end.isNotEmpty()) Text(end, style = T.meta, color = C.fg3)
            Icon(I.chevronRight, 12.dp, C.fg4, Modifier.rotate(if (open) -90f else 90f))
        }
        if (open)
            Column(
                Modifier.fillMaxWidth().padding(bottom = Space.s12),
                verticalArrangement = Arrangement.spacedBy(Space.s8),
                content = content,
            )
    }
}

// ---- one person or thing

@Composable
internal fun ColumnScope.PanelPicked(
    client: UiClient,
    ops: OpRunner,
    id: String,
    node: MapNode?,
    memory: JsonObject?,
    at: MemoryAt,
    go: (MemoryAt) -> Unit,
) {
    val entity = watched(client, "memory.entity", args("id" to id)) { it }
    val gone = entity?.flag("gone") == true
    val e = entity.takeUnless { gone }
    var menu by remember(id) { mutableStateOf(false) }
    var dialog by remember(id) { mutableStateOf<String?>(null) }
    val name = e?.let(::entityName) ?: node?.name.orEmpty()
    Column(
        Modifier.fillMaxWidth()
            .hairlineBelow()
            .padding(start = Space.s18, end = Space.s18, top = if (isPhone()) 0.dp else Space.s12, bottom = Space.s12)
    ) {
        Row(
            Modifier.height(if (isPhone()) 36.dp else 24.dp).press { go(MemoryAt(tab = at.tab)) },
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(Space.s4),
        ) {
            Icon(I.back, 12.dp, C.fg3)
            Text("Everything", style = T.meta, color = C.fg3)
        }
        Row(verticalAlignment = Alignment.CenterVertically) {
            Text(name, style = T.pageTitle, color = C.fg, modifier = Modifier.weight(1f))
            if (e != null)
                Box {
                    IconBtn(
                        I.more,
                        "More",
                        { menu = true },
                        if (isPhone()) Modifier else Modifier.border(1.dp, C.tint4, CircleShape),
                        size = if (isPhone()) 40.dp else 28.dp,
                        iconSize = 14.dp,
                        shape = CircleShape,
                    )
                    if (menu)
                        Menu(
                            listOf("edit" to "Edit", "merge" to "Merge with…", "delete" to "Delete"),
                            with(LocalDensity.current) { IntOffset(0, (if (isPhone()) 46.dp else 34.dp).roundToPx()) },
                            { menu = false },
                        ) {
                            menu = false
                            dialog = it
                        }
                }
        }
        val type = e?.str("type") ?: node?.type
        if (type != null)
            Text(
                "${type.replaceFirstChar(Char::uppercaseChar)} · ${counted(e?.int("count") ?: node?.count ?: 0, "memory", "memories")}",
                style = T.meta,
                color = C.fg3,
            )
        val also = e?.let { strings(it, "aliases") } ?: node?.aliases.orEmpty()
        if (also.isNotEmpty())
            Text(
                "Also ${also.joinToString(", ")}",
                style = T.meta,
                color = C.fg4,
                maxLines = 2,
                overflow = TextOverflow.Ellipsis,
            )
    }
    Box(Modifier.weight(1f)) {
        PanelBody {
            ProblemLine(ops.problem)
            Stale(client, "memory.entity", "memory", "memory.item")
            if (gone) {
                Notice(I.memory, "No longer in memory", "It was deleted or merged into another.")
                return@PanelBody
            }
            val asks =
                memory?.rows("review").orEmpty().filter { c ->
                    listOfNotNull(c.obj("a"), c.obj("b")).any { id in strings(it, "entities") }
                }
            for ((i, c) in asks.withIndex()) key(c.str("id")) { ReviewItem(c, ops, i == 0) }
            Loaded(e, client, "memory.entity", what = "This entry", skeleton = { Rows(6, 55.dp, trail = null) }) { found
                ->
                val rows = found.rows("memories")
                // ponytail: all of the view's rows are composed; a LazyColumn when somebody passes some 500
                var most by remember(id) { mutableStateOf(MEMORY_PAGE) }
                rows.take(most).forEachIndexed { i, m ->
                    key(m.str("id")) {
                        MemoryRow(client, ops, m, i == 0 && asks.isEmpty(), at.open == m.str("id")) {
                            go(at.copy(open = it))
                        }
                    }
                }
                if (rows.isEmpty())
                    Text(
                        "No current memory names it.",
                        style = T.bodySm,
                        color = C.fg4,
                        modifier = Modifier.padding(vertical = Space.s14),
                    )
                else
                    Row(
                        Modifier.fillMaxWidth().hairline().padding(vertical = Space.s10),
                        verticalAlignment = Alignment.CenterVertically,
                    ) {
                        Text(
                            "Newest ${grouped(minOf(most, rows.size))} of ${grouped(rows.size)}",
                            style = T.meta,
                            color = C.fg4,
                            modifier = Modifier.weight(1f),
                        )
                        if (rows.size > most) Btn("Show more", { most += 2 * MEMORY_PAGE })
                    }
            }
        }
    }
    if (e != null)
        when (dialog) {
            "edit" -> EntityEditDialog(ops, e, { dialog = null }, { dialog = "merge" }) { dialog = null }
            "merge" ->
                MergeDialog(client, ops, e, { dialog = null }) { into ->
                    dialog = null
                    go(MemoryAt(picked = into))
                }
            "delete" ->
                Dialog(
                    "Delete $name?",
                    { dialog = null },
                    buttons = {
                        Btn("Cancel", { dialog = null })
                        Btn(
                            "Delete",
                            {
                                ops.run("mem.entity_rm", args("id" to id), toast = "Deleted") {
                                    dialog = null
                                    go(MemoryAt())
                                }
                            },
                            kind = Kind.Danger,
                            enabled = !ops.busy,
                        )
                    },
                ) {
                    DialogText(
                        "Its links and relations are deleted. Its ${counted(e.int("count"), "memory stays", "memories stay")}, and a later memory that names it can bring it back."
                    )
                }
        }
}

private const val MEMORY_PAGE = 30

private fun Modifier.hairlineBelow(): Modifier = drawBehind {
    edge(Side.Bottom, C.tint2)
}

// ---- a search

/** The names that hold the words, then the memories Clark finds by meaning. */
@Composable
internal fun ColumnScope.PanelFound(
    client: UiClient,
    ops: OpRunner,
    names: List<MapNode>,
    found: Found?,
    at: MemoryAt,
    go: (MemoryAt) -> Unit,
    more: () -> Unit,
) {
    Box(Modifier.weight(1f)) {
        PanelBody {
            ProblemLine(ops.problem)
            Stale(client, "memory.cloud", "memory.item")
            if (names.isNotEmpty()) {
                Text(
                    "People and things",
                    style = T.label,
                    color = C.fg,
                    modifier = Modifier.padding(top = Space.s12, bottom = Space.s4),
                )
                names.take(SHOWN_NAMES).forEachIndexed { i, n ->
                    ListRow(n.name, first = i == 0, minHeight = 38.dp, onClick = { go(MemoryAt(picked = n.id)) }) {
                        Trail("${n.type.replaceFirstChar(Char::uppercaseChar)} · ${grouped(n.count)}", C.fg4)
                    }
                }
                MoreNames(names.size)
            }
            val rows = found?.rows
            Row(Modifier.fillMaxWidth().padding(top = Space.s14, bottom = Space.s4)) {
                Text("Results", style = T.label, color = C.fg, modifier = Modifier.weight(1f))
                if (rows != null) Text(resultCount(rows.size, found.limit), style = T.meta, color = C.fg4)
            }
            when {
                rows == null -> if (ops.problem == null) rememberBones().Rows(4, 55.dp, trail = null)
                rows.isEmpty() ->
                    Text(
                        "Nothing matches. Try a name or fewer words.",
                        style = T.bodySm,
                        color = C.fg3,
                        modifier = Modifier.padding(vertical = Space.s14),
                    )
                else -> {
                    rows.forEachIndexed { i, m ->
                        key(m.str("id")) {
                            MemoryRow(client, ops, m, i == 0, at.open == m.str("id")) { go(at.copy(open = it)) }
                        }
                    }
                    if (rows.size >= found.limit && found.limit < 100)
                        Btn("Show more", more, Modifier.padding(top = Space.s10), enabled = !ops.busy)
                }
            }
        }
    }
}

/** What a search for [words] gave; [limit] is how many were asked for. */
internal class Found(val words: String, val rows: List<JsonObject>, val limit: Int) {
    /** Whom the results are about: lit on the map. */
    val about: Set<String> = rows.flatMap { strings(it, "entities") }.toSet()

    companion object {
        const val PAGE = 10
    }
}
