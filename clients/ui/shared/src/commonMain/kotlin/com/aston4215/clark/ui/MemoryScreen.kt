package com.aston4215.clark.ui

import androidx.compose.animation.core.animateDpAsState
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.horizontalScroll
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.BoxWithConstraints
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.ColumnScope
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxHeight
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.offset
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.backhandler.BackHandler
import androidx.compose.ui.draw.clip
import androidx.compose.ui.focus.FocusRequester
import androidx.compose.ui.focus.focusRequester
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.paneTitle
import androidx.compose.ui.semantics.selected
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.SpanStyle
import androidx.compose.ui.text.buildAnnotatedString
import androidx.compose.ui.text.withStyle
import androidx.compose.ui.unit.dp
import kotlinx.coroutines.delay
import kotlinx.serialization.json.JsonObject

/**
 * What the Memory page shows: everything ([tab] 0 today, 1 review, 2 sources; one [kind] lit), the [picked] one with
 * those around it, or a search for [query]. [open]: the memory opened in the panel. [raised]: the phone's sheet covers
 * the map. [searching]: the phone's search field is up. [add]: the add dialog, on that tab.
 */
data class MemoryAt(
    val picked: String? = null,
    val tab: Int = 0,
    val query: String = "",
    val kind: String? = null,
    val open: String? = null,
    val raised: Boolean = false,
    val searching: Boolean = false,
    val add: Int? = null,
)

/** The Memory page: a map of every memory, and beside it (phone: under it) what is picked (boards W-30a, A-30a). */
@Composable
@OptIn(androidx.compose.ui.ExperimentalComposeUiApi::class)
fun MemoryScreen(client: UiClient, start: MemoryAt = MemoryAt()) {
    var at by remember { mutableStateOf(start) }
    DisposableEffect(Unit) {
        stripLight.value = BEHIND_MAP
        onDispose { if (stripLight.value == BEHIND_MAP) stripLight.value = 1f }
    }
    val go: (MemoryAt) -> Unit = { at = it }
    val ops = rememberOps(client)
    LaunchedEffect(at.picked, at.tab, at.query) { ops.problem = null }
    val view = watched(client, "memory.cloud") { it }
    val memory = watched(client, "memory") { it }
    val map = remember(view) { view?.let(::mapData) }
    // places last as long as the page: a new memory moves nobody
    val kept = remember { mutableMapOf<String, Offset>() }
    val places =
        remember(map) {
            map?.let { m ->
                    mapPlaces(m, kept).also {
                        kept.clear()
                        kept += it
                    }
                }
                .orEmpty()
        }
    var found by remember { mutableStateOf<Found?>(null) }
    val words = at.query.trim()
    var entered by remember { mutableStateOf("") } // Enter: search without waiting for the typing to pause
    val now = entered == words
    var limit by remember(words) { mutableIntStateOf(Found.PAGE) }
    val on = connected(client) // a search that failed offline runs again
    LaunchedEffect(words, limit, now, view, on) {
        if (words.isEmpty()) {
            found = null
            return@LaunchedEffect
        }
        val again = found?.words == words
        if (!again) found = null
        delay(
            if (again && limit == found?.limit) 2000 else if (again || now) 0 else 600
        ) // a search costs an embedding; memories change many times in a row
        val r = client.call("mem.search", args("query" to words, "limit" to limit))
        ops.problem = if (r.ok) null else r.message ?: r.code
        if (r.ok) found = Found(words, r.data?.rows("results").orEmpty(), limit)
    }

    val phone = isPhone()
    val searching = words.isNotEmpty()
    val picked = at.picked?.takeIf { !searching }?.let { id -> map?.index?.get(id)?.let(map.nodes::get) }
    val near = remember(map, picked) { picked?.let { map!!.near(it.id) }.orEmpty() }
    val shown = remember(near, phone) { near.take(if (phone) 6 else 8) }
    val entity = if (picked != null) watched(client, "memory.entity", args("id" to picked.id)) { it } else null
    val relations =
        remember(entity) {
            entity
                ?.rows("neighbors")
                .orEmpty()
                .associate { it.str("id").orEmpty() to relationWord(it.str("predicate")) }
                .filterValues(String::isNotEmpty)
        }
    val names = remember(map, words) { map?.let { named(it, words) }.orEmpty() }
    val lit: (MapNode) -> Boolean =
        remember(at.kind, names, found, searching) {
            val hot = names.map { it.id }.toSet() + found?.about.orEmpty()
            if (searching) { n -> n.id in hot } else { n -> isKind(n, at.kind) }
        }
    val chart: @Composable (MapFrame, Boolean) -> Unit = { frame, quiet ->
        if (map != null && map.nodes.isNotEmpty())
            MemoryMapView(
                map,
                places,
                frame,
                picked,
                shown,
                relations,
                lit,
                some = searching || at.kind != null,
                named = if (phone) 6 else 9,
                quiet,
            ) {
                go(MemoryAt(picked = it))
            }
    }
    val panel: @Composable ColumnScope.() -> Unit = {
        val id = at.picked
        when {
            searching -> PanelFound(client, ops, names, found, at, go) { limit = minOf(limit + 20, 100) }
            id != null -> PanelPicked(client, ops, id, picked, memory, at, go)
            else -> PanelTabs(client, ops, view, memory, at, go)
        }
    }
    val note = picked?.let { relationsLine(it.name, shown.size, near.size) }
    val back = {
        go(
            when {
                at.raised && !at.searching -> at.copy(raised = false)
                else -> MemoryAt()
            }
        )
    }
    BackHandler(enabled = at.copy(tab = 0, kind = null) != MemoryAt()) { back() }
    if (phone) PhoneMap(view, map, at, go, note, chart, panel) { entered = words }
    else WideMap(view, map, at, go, note, chart, panel) { entered = words }
    at.add?.let { AddDialog(client, ops, it) { at = at.copy(add = null) } }
}

/** "2,384 memories about 418 people and things · 3 to review"; the last part opens the review. */
@Composable
private fun Counts(view: JsonObject?, map: MapData?, short: Boolean, review: () -> Unit) {
    if (view == null) {
        rememberBones().Line(if (short) 150.dp else 280.dp, 18.dp, Modifier.semanticsLabel("Loading"))
        return
    }
    Row {
        val n = view.int("memories")
        Text(
            counted(n, "memory", "memories") +
                if (short || map == null || map.nodes.isEmpty()) ""
                else " about ${grouped(map.nodes.size)} people and things",
            style = if (short) T.meta else T.bodySm,
            color = C.fg3,
            maxLines = 1,
        )
        val asks = view.int("review")
        if (asks > 0)
            Text(
                buildAnnotatedString {
                    append(" · ")
                    withStyle(SpanStyle(color = C.warn)) { append("$asks to review") }
                },
                style = if (short) T.meta else T.bodySm,
                color = C.fg3,
                maxLines = 1,
                modifier = Modifier.press(onClick = review),
            )
    }
}

/** The kinds that are on the map; the one picked stays bright. */
@Composable
private fun Kinds(map: MapData?, at: MemoryAt, go: (MemoryAt) -> Unit, modifier: Modifier) {
    val kinds = remember(map) { map?.let(::kindsOf).orEmpty() }
    if (kinds.size > 1)
        Row(modifier, horizontalArrangement = Arrangement.spacedBy(Space.s6)) {
            for (k in listOf(null) + kinds) {
                val on = at.kind == k
                Box(
                    Modifier.height(if (isPhone()) 36.dp else 28.dp)
                        .clip(CircleShape)
                        .background(fade(if (on) C.fg else C.glassBase))
                        .border(1.dp, if (on) Color.Transparent else C.tint4, CircleShape)
                        .semantics { selected = on }
                        .press(CircleShape) { go(MemoryAt(tab = at.tab, kind = k)) }
                        .padding(horizontal = Space.s14),
                    contentAlignment = Alignment.Center,
                ) {
                    Text(k ?: "All", style = T.bodySm, color = if (on) C.black else C.fg2, maxLines = 1)
                }
            }
        }
}

/** The page before its data, without a connection, or without anybody on the map. */
@Composable
private fun NoMap(view: JsonObject, modifier: Modifier, add: () -> Unit) {
    val n = view.int("memories")
    Notice(
        I.memory,
        if (n == 0) "No memories yet" else "${counted(n, "memory", "memories")}, none linked yet",
        if (n == 0) "Each point stands for one memory, grouped by the person or thing it names."
        else "A memory is linked to people and things once it is processed. Search already finds it.",
        modifier,
        action = "Add memory",
        onAction = add,
    )
}

@Composable
private fun WideMap(
    view: JsonObject?,
    map: MapData?,
    at: MemoryAt,
    go: (MemoryAt) -> Unit,
    note: String?,
    chart: @Composable (MapFrame, Boolean) -> Unit,
    panel: @Composable ColumnScope.() -> Unit,
    search: () -> Unit,
) {
    BoxWithConstraints(Modifier.fillMaxSize()) {
        val w = maxWidth.value
        val h = maxHeight.value
        chart(remember(w, h) { MapFrame.wide(w, h) }, false)
        if (view != null && map!!.nodes.isEmpty())
            NoMap(view, Modifier.align(Alignment.CenterStart).width(maxWidth - 380.dp)) { go(at.copy(add = 0)) }
        Column(Modifier.fillMaxWidth().padding(start = Space.s28, end = Space.s28, top = Space.s22)) {
            Row(Modifier.fillMaxWidth().height(50.dp), Arrangement.spacedBy(Space.s8), Alignment.CenterVertically) {
                Column(Modifier.weight(1f)) {
                    Column(Modifier.onAurora()) {
                        Text("Memory", style = T.pageTitle, color = C.fg)
                        Counts(view, map, short = w < 860f) { go(MemoryAt(tab = 1)) }
                    }
                }
                SearchField(
                    at.query,
                    { go(at.copy(query = it, open = null)) },
                    "Search memories",
                    Modifier.width(if (w < 860f) 180.dp else 240.dp),
                    onSearch = search,
                )
                Btn("Add memory", { go(at.copy(add = 0)) }, icon = I.plus)
            }
            Kinds(map, at, go, Modifier.padding(top = Space.s12, end = 336.dp).horizontalScroll(rememberScrollState()))
        }
        if (map != null && map.nodes.isNotEmpty())
            Text(
                note
                    ?: "Each point is a memory, each line a relation. Point at a group to see its name. A ring marks memories added in the last hour.",
                style = T.meta,
                color = C.fg3,
                modifier =
                    Modifier.align(Alignment.BottomStart)
                        .padding(start = Space.s28, bottom = Space.s28)
                        .width(300.dp)
                        .onAurora(),
            )
        Column(
            Modifier.align(Alignment.TopEnd)
                .padding(top = 84.dp, end = Space.s28, bottom = if (LocalFolded.current) 84.dp else Space.s28)
                .width(324.dp)
                .fillMaxHeight()
                .glass()
                .semantics { paneTitle = "Details" },
            content = panel,
        )
    }
}

/** The phone: the map above, the panel as a sheet under it that its handle raises over the map. */
@Composable
private fun PhoneMap(
    view: JsonObject?,
    map: MapData?,
    at: MemoryAt,
    go: (MemoryAt) -> Unit,
    note: String?,
    chart: @Composable (MapFrame, Boolean) -> Unit,
    panel: @Composable ColumnScope.() -> Unit,
    search: () -> Unit,
) {
    val searching = at.searching || at.query.isNotEmpty()
    val raised = at.raised || searching
    BoxWithConstraints(Modifier.fillMaxSize()) {
        val w = maxWidth.value
        val low = maxHeight.value * 0.617f
        chart(remember(w, low, note != null) { MapFrame.phone(w, low, if (note != null) 28f else 4f) }, raised)
        if (note != null && !raised)
            Text(note, style = T.meta, color = C.fg3, modifier = Modifier.offset(16.dp, (low - 24f).dp))
        Row(
            Modifier.fillMaxWidth().height(52.dp).padding(horizontal = Space.s6),
            verticalAlignment = Alignment.CenterVertically,
        ) {
            if (searching) {
                val focus = remember { FocusRequester() }
                LaunchedEffect(Unit) { focus.requestFocus() }
                IconBtn(I.back, "Close search", { go(MemoryAt(tab = at.tab)) }, size = 44.dp, iconSize = 20.dp)
                SearchField(
                    at.query,
                    { go(at.copy(query = it, open = null, searching = true)) },
                    "Search memories",
                    Modifier.weight(1f).padding(end = Space.s10).height(40.dp).focusRequester(focus),
                    onSearch = search,
                )
            } else {
                LocalMenuButton.current?.invoke()
                Column(Modifier.weight(1f).padding(start = Space.s4).onAurora()) {
                    Text("Memory", style = T.pageTitle, color = C.fg)
                    Counts(view, map, short = true) { go(MemoryAt(tab = 1, raised = true)) }
                }
                IconBtn(
                    I.search,
                    "Search memories",
                    { go(at.copy(picked = null, searching = true, open = null)) },
                    size = 44.dp,
                    iconSize = 18.dp,
                )
                IconBtn(I.plus, "Add memory", { go(at.copy(add = 0)) }, size = 44.dp, iconSize = 18.dp)
            }
        }
        Kinds(
            map,
            at,
            go,
            Modifier.offset(y = 52.dp)
                .horizontalScroll(rememberScrollState())
                .padding(horizontal = Space.s16, vertical = Space.s4),
        )
        if (view != null && map!!.nodes.isEmpty() && !raised)
            NoMap(view, Modifier.padding(top = 96.dp)) { go(at.copy(add = 0)) }
        val top by animateDpAsState(if (raised) 100.dp else low.dp, Motion.spec(Motion.PANEL))
        Column(
            Modifier.padding(start = Space.s8, end = Space.s8, bottom = Space.s8)
                .offset(y = top)
                .fillMaxWidth()
                .height(maxHeight - 8.dp - top)
                .glass()
                .semantics { paneTitle = "Details" }
        ) {
            Box(
                Modifier.fillMaxWidth()
                    .height(24.dp)
                    .press { go(at.copy(raised = !raised, searching = false, query = "")) }
                    .semantics { contentDescription = if (raised) "Show the map" else "Show more" },
                contentAlignment = Alignment.Center,
            ) {
                Box(Modifier.size(36.dp, 4.dp).background(C.fg5, CircleShape))
            }
            panel()
        }
    }
}

// ---- words

/** "owner" -> "You", "agent:mail" -> "Mail", "client:x" -> "x". */
fun writerLabel(writer: String?): String =
    when {
        writer == null -> ""
        writer == "owner" -> "You"
        writer.startsWith("agent:") ->
            writer.removePrefix("agent:").split('-', '_').joinToString(" ") { it.replaceFirstChar(Char::uppercaseChar) }
        else -> writer.substringAfter(':')
    }

/** "today 14:20", "yesterday", "Dec 3" (the boards' memory times). */
fun whenLabel(iso: String?): String {
    if (iso.isNullOrEmpty()) return ""
    return when (val d = dayLabel(iso)) {
        "Today" -> "today ${clockTime(iso)}"
        "Yesterday" -> "yesterday"
        else -> d.substringAfter(", ")
    }
}

/** "1 file", "2,384 files". */
internal fun counted(n: Int, one: String, many: String = one + "s"): String =
    "${grouped(n)} ${if (n == 1) one else many}"

/** An entity's name as the boards show it: the owner is "You". */
internal fun entityName(e: JsonObject): String = if (e.flag("owner")) "You" else e.str("name").orEmpty()
