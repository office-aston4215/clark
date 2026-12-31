package com.aston4215.clark.ui

import androidx.compose.foundation.Canvas
import androidx.compose.foundation.border
import androidx.compose.foundation.gestures.detectTapGestures
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.BoxWithConstraints
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.ColumnScope
import androidx.compose.foundation.layout.ExperimentalLayoutApi
import androidx.compose.foundation.layout.FlowRow
import androidx.compose.foundation.layout.IntrinsicSize
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxHeight
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.layout.widthIn
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.drawBehind
import androidx.compose.ui.geometry.CornerRadius
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.geometry.Size
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.RectangleShape
import androidx.compose.ui.graphics.StrokeCap
import androidx.compose.ui.input.pointer.pointerInput
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.onClick
import androidx.compose.ui.semantics.role
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.TextRange
import androidx.compose.ui.text.input.TextFieldValue
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.Dp
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.compose.LocalLifecycleOwner
import kotlinx.coroutines.flow.StateFlow
import kotlinx.serialization.json.JsonArray
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.doubleOrNull
import kotlinx.serialization.json.longOrNull

/**
 * Home (board W-10): the header and counts, the devices at the top right, and along the bottom the schedule, 30 days of
 * usage, the processes and the database. The phone shows only the processes and the database, at the bottom of the
 * page.
 */
@Composable
fun HomeScreen(client: UiClient, status: StateFlow<JsonObject?>) {
    val flow = remember(client) { client.again("home") }
    DisposableEffect(flow) { onDispose { client.unwatch(flow) } }
    val home by flow.collectAsState()
    val s by status.collectAsState()
    val connection by client.connection.collectAsState()
    val h = home
    val running = s?.rows("tasks")?.filter { it.str("state") == "running" }
    val stalled = running?.count { it.flag("stalled") } ?: 0
    val stats =
        listOfNotNull(
            h?.long("agents")?.let { Stat(it.toString(), "agents") },
            running?.let { Stat("${it.size - stalled}", "tasks running") },
            Stat("$stalled", "stalled", C.warn).takeIf { stalled > 0 },
            h?.long("memories")?.let { Stat(grouped(it), "memories") },
        )
    val date = h?.str("now")?.let(::longDate)
    val live = connection is Connection.Connected
    val bones = loadingBones(h, client, "home")
    // One layout for the cards and their skeleton, so nothing moves when the data comes.
    val cards: @Composable (JsonObject?) -> Unit = { data ->
        HomeCards(
            schedule = { if (data != null) Schedule(data, s, it) else bones?.Schedule(it) },
            usage = { if (data != null) Usage(data, it) else bones?.Usage(it) },
            processes = { if (data != null) Processes(s, client, live, it) else bones?.Processes(it) },
            database = { if (data != null) Database(data, s, client, live, it) else bones?.Database(it) },
        )
    }
    val setup = h?.rows("setup").orEmpty()
    if (LocalMenuButton.current != null) {
        PageColumn {
            PageHeader("Home", date, stats, bones = bones)
            Stale(client, "home", "status")
            if (setup.isNotEmpty()) SetupList(setup, client, Modifier.fillMaxWidth())
            Spacer(Modifier.weight(1f)) // the cards sit at the bottom; a low screen scrolls
            Loaded(h, client, "home", skeleton = { cards(null) }) { data -> cards(data) }
        }
        return
    }
    BoxWithConstraints(Modifier.fillMaxSize().padding(horizontal = Space.s28, vertical = Space.s22)) {
        // The cards stand at the bottom; with the setup list over them a low window scrolls.
        Column(
            (if (setup.isEmpty()) Modifier else Modifier.verticalScroll(rememberScrollState())).heightIn(
                min = this.maxHeight
            ),
            verticalArrangement = Arrangement.SpaceBetween,
        ) {
            Column(Modifier.padding(bottom = Space.s14)) {
                PageHeader("Home", date, stats, bones = bones)
                Stale(client, "home", "status")
                // beside the devices, which stand 210 wide at the right
                if (setup.isNotEmpty())
                    SetupList(setup, client, Modifier.padding(top = Space.s14, end = 230.dp).widthIn(max = 632.dp))
            }
            Column(Modifier.fillMaxWidth().padding(bottom = Space.s6)) {
                Loaded(h, client, "home", skeleton = { cards(null) }) { cards(it) }
            }
        }
        if (h != null || bones != null)
            Box(Modifier.align(Alignment.TopEnd).width(210.dp)) { if (h != null) Devices(h) else bones?.Devices() }
    }
}

/** Where the cards sit: the processes over the database on the phone, a row of all four on Windows. */
@Composable
private fun HomeCards(
    schedule: @Composable (Modifier) -> Unit,
    usage: @Composable (Modifier) -> Unit,
    processes: @Composable (Modifier) -> Unit,
    database: @Composable (Modifier) -> Unit,
) {
    if (LocalMenuButton.current != null)
        Column(verticalArrangement = Arrangement.spacedBy(Space.s12)) {
            processes(Modifier.fillMaxWidth().height(IntrinsicSize.Min)) // as high as its rows
            database(Modifier.fillMaxWidth().height(150.dp))
        }
    else
        Row(Modifier.fillMaxWidth().height(320.dp), horizontalArrangement = Arrangement.spacedBy(Space.s14)) {
            schedule(Modifier.width(276.dp).fillMaxHeight())
            usage(Modifier.weight(1f).fillMaxHeight())
            Column(Modifier.width(298.dp).fillMaxHeight(), verticalArrangement = Arrangement.spacedBy(Space.s14)) {
                // as high as its rows, or half the column; the database has the rest
                processes(Modifier.fillMaxWidth().heightIn(min = 153.dp).height(IntrinsicSize.Min))
                database(Modifier.weight(1f).fillMaxWidth())
            }
        }
}

/** A step of the setup list as Home words it: its button and what the button opens. */
private class SetupWords(
    val glyph: Glyph,
    val title: String,
    val text: String,
    val button: String,
    val open: (Shell) -> Unit,
)

/** The steps by their id in the `home` view (`setup_steps`); "installed" is done by definition and opens nothing. */
private val SETUP =
    mapOf(
        "installed" to SetupWords(I.check, "Install Clark", "Clark runs on the Main PC", "") {},
        "model" to
            SetupWords(
                I.key,
                "Connect a model account",
                "Claude, ChatGPT or Gemini, by sign-in or API key",
                "Connect",
            ) {
                it.go(SettingsPage.Keys)
            },
        "google" to
            SetupWords(I.mail, "Connect Google", "Gmail, Calendar and Drive for the Agents", "Connect") {
                it.go(Page.Connections)
            },
        "phone" to
            SetupWords(I.phone, "Add your phone", "Notifications, calls and approvals away from the PC", "Add") {
                it.go(Page.Devices)
            },
        "message" to
            SetupWords(I.chat, "Send the first message", "Ask Clark for something in the conversation", "Write") {
                ChatState.of(it.client).run {
                    if (draft.text.isEmpty()) draft = TextFieldValue(FIRST_WORDS, TextRange(FIRST_WORDS.length))
                    goTo = "chat"
                }
            },
    )

private const val FIRST_WORDS = "What can you do for me?"

/**
 * E-62: what a new installation still needs, from the server's own rows. It goes when all is done, or when the owner
 * hides it (`home.setup_hidden`, so on every device).
 */
@Composable
private fun SetupList(steps: List<JsonObject>, client: UiClient, modifier: Modifier) {
    val shell = LocalShell.current
    val ops = rememberOps(client)
    val known = steps.mapNotNull { step -> SETUP[step.str("id")]?.let { it to step.flag("done") } }
    val next = known.firstOrNull { !it.second }?.first // the one primary button
    Section("Set up Clark", modifier, "${known.count { it.second }} of ${known.size} done") {
        known.forEachIndexed { i, (words, done) ->
            Row(
                Modifier.fillMaxWidth().hairline(i > 0).heightIn(min = 50.dp).padding(vertical = Space.s6),
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(Space.s14),
            ) {
                Icon(if (done) I.check else words.glyph, 16.dp, if (done) C.ok else C.fg3)
                Column(Modifier.weight(1f)) {
                    Text(words.title, style = rowText(), color = if (done) C.fg3 else C.fg)
                    Text(words.text, style = T.meta, color = C.fg4)
                }
                if (done) StateTag("Done", C.ok)
                else Btn(words.button, { words.open(shell) }, kind = if (words === next) Kind.Primary else Kind.Pill)
            }
        }
        Row(Modifier.fillMaxWidth().hairline().padding(top = Space.s8)) {
            Btn(
                "Hide this list",
                { ops.run("settings.set", args("key" to "home.setup_hidden", "value" to true)) },
                Modifier.flushStart(),
                kind = Kind.Quiet,
                enabled = !ops.busy,
            )
        }
        ProblemLine(ops.problem)
    }
}

// The loading cards: each real card's lines, sizes and gaps, with bars where its data will be.

@Composable
private fun Bones.Devices() = Column {
    for (w in listOf(76.dp, 108.dp, 64.dp)) Row(
        verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.spacedBy(Space.s10),
    ) {
        Block(Modifier.size(16.dp), RoundedCornerShape(Radius.sm))
        Column(Modifier.weight(1f).padding(vertical = Space.s6)) {
            Line(w, 16.dp)
            Line(w + 24.dp)
        }
        Block(Modifier.size(7.dp))
    }
}

@Composable
private fun Bones.Card(
    title: Dp,
    meta: Dp,
    modifier: Modifier,
    icon: Boolean = false,
    content: @Composable ColumnScope.() -> Unit,
) =
    Glass(modifier) {
        Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(Space.s8)) {
            if (icon) Block(Modifier.size(14.dp), RoundedCornerShape(Radius.sm))
            Line(title, 16.dp)
            Spacer(Modifier.weight(1f))
            Line(meta, 16.dp)
        }
        content()
    }

@Composable
private fun Bones.Pair(name: Dp, value: Dp) =
    Row(Modifier.fillMaxWidth(), Arrangement.SpaceBetween) {
        Line(name)
        Line(value)
    }

@Composable
private fun Bones.Schedule(modifier: Modifier) =
    Card(60.dp, 96.dp, modifier) {
        Column(Modifier.padding(top = Space.s12).weight(1f)) {
            for ((title, sub) in listOf(130.dp to 84.dp, 104.dp to 110.dp, 146.dp to 70.dp, 118.dp to 92.dp)) Row(
                Modifier.fillMaxWidth()
                    .drawBehind {
                        edge(Side.Top, C.tint2)
                    }
                    .padding(vertical = Space.s6)
            ) {
                Line(34.dp, 16.dp)
                Column(Modifier.padding(start = Space.s20)) {
                    Line(title, 16.dp)
                    Line(sub)
                }
            }
        }
        Column(verticalArrangement = Arrangement.spacedBy(Space.s4)) {
            Pair(58.dp, 120.dp)
            Pair(72.dp, 20.dp)
        }
    }

@OptIn(ExperimentalLayoutApi::class)
@Composable
private fun Bones.Usage(modifier: Modifier) =
    Glass(modifier) {
        Line(126.dp, 16.dp)
        FlowRow(
            horizontalArrangement = Arrangement.spacedBy(Space.s12),
            verticalArrangement = Arrangement.spacedBy(Space.s6),
            itemVerticalAlignment = Alignment.Bottom,
        ) { // wraps as the real one does
            Column {
                Line(68.dp, 27.dp)
                Line(168.dp)
            }
            Row(Modifier.weight(1f), horizontalArrangement = Arrangement.spacedBy(Space.s12, Alignment.End)) {
                for (w in listOf(38.dp, 64.dp, 50.dp)) Line(w)
            }
        }
        Spacer(Modifier.weight(1f))
        Row(
            Modifier.fillMaxWidth().height(126.dp).drawBehind {
                edge(Side.Bottom, C.surface3)
            },
            verticalAlignment = Alignment.Bottom,
        ) {
            repeat(30) { i ->
                Box(Modifier.weight(1f)) {
                    Block(Modifier.fillMaxWidth(0.52f).height((48 + (i * i * 31 + i * 17) % 67).dp), RectangleShape)
                }
            }
        }
        Row(Modifier.fillMaxWidth().padding(top = Space.s4), Arrangement.SpaceBetween) {
            repeat(3) { Line(34.dp, 13.dp) }
        }
        Column(Modifier.padding(top = Space.s12), verticalArrangement = Arrangement.spacedBy(Space.s4)) {
            repeat(2) {
                Row {
                    Line(96.dp)
                    Spacer(Modifier.weight(1f))
                    Line(84.dp)
                    Spacer(Modifier.weight(1f))
                }
            }
        }
    }

@Composable
private fun Bones.Processes(modifier: Modifier) =
    Card(66.dp, 72.dp, modifier) {
        Spacer(Modifier.weight(1f))
        Row(horizontalArrangement = Arrangement.spacedBy(Space.s18)) {
            for (column in PROCESS_COLUMNS) Column(
                Modifier.weight(1f),
                verticalArrangement = Arrangement.spacedBy(Space.s2),
            ) {
                for (name in column) Row(
                    verticalAlignment = Alignment.CenterVertically,
                    horizontalArrangement = Arrangement.spacedBy(Space.s8),
                ) {
                    Block(Modifier.size(7.dp))
                    Line((name.length * 6).dp, 15.dp)
                    Spacer(Modifier.weight(1f))
                    Line(16.dp, 15.dp)
                }
            }
        }
    }

@Composable
private fun Bones.Database(modifier: Modifier) =
    Card(60.dp, 70.dp, modifier, icon = true) {
        Spacer(Modifier.weight(1f))
        Column(verticalArrangement = Arrangement.spacedBy(Space.s4)) {
            Pair(50.dp, 24.dp)
            Pair(52.dp, 110.dp)
            Pair(70.dp, 84.dp)
        }
    }

/** "55m", "2h", "3d": the boards' short form of a span. */
internal fun span(seconds: Long): String =
    when {
        seconds >= 86_400 -> "${seconds / 86_400}d"
        seconds >= 3_600 -> "${seconds / 3_600}h"
        seconds >= 60 -> "${seconds / 60}m"
        else -> "${seconds.coerceAtLeast(0)}s"
    }

/** The device list at the top right: icon, name over its state line, the state dot. */
@Composable
private fun Devices(h: JsonObject) {
    Column {
        if (h.rows("devices").isEmpty()) Empty("No devices yet.")
        for (d in h.rows("devices")) Row(
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(Space.s10),
        ) {
            Icon(bodyGlyph(d), 16.dp, C.fg3)
            Column(Modifier.weight(1f).padding(vertical = Space.s6)) {
                Text(
                    d.str("name") ?: "",
                    style = T.bodySm.copy(lineHeight = 17.sp),
                    color = C.fg,
                    maxLines = 1,
                    overflow = TextOverflow.Ellipsis,
                )
                Text(d.str("line") ?: "", style = T.meta, color = C.fg4, maxLines = 1)
            }
            when (d.str("dot")) {
                "ok" -> Dot(C.ok, halo = true)
                "warn" -> Dot(C.warn, halo = true)
                else -> Dot(C.fg4)
            }
        }
    }
}

private const val DAY_SECONDS = 86_400L // ponytail: a day of 23 or 25 hours (summer time) is off by one; Korea has none

/** One day of the server's calendar; [now] is the server's time. */
internal class Day private constructor(private val from: Long, private val offset: String, private val now: Long) {
    constructor(
        now: String
    ) : this(isoSeconds("${now.take(10)}T00:00:00${now.takeLast(6)}"), now.takeLast(6), isoSeconds(now))

    fun next() = Day(from + DAY_SECONDS, offset, now)

    /** The time [e] shows on this day and the line under it; null when it does not run on it (any more). */
    fun time(e: JsonObject): Pair<String, String?>? {
        fun at(key: String) = e.str(key)?.let { isoSeconds(if (it.length == 10) "${it}T00:00:00$offset" else it) } ?: 0
        val start = at("start")
        val end = at("end")
        val until = from + DAY_SECONDS
        return when {
            start >= until || (start < from && end <= maxOf(from, now)) -> null
            e.flag("all_day") || (start <= from && end >= until) -> "All day" to null
            start < from -> "Now" to "until ${clockTime(e.str("end").orEmpty())}"
            else -> clockTime(e.str("start").orEmpty()) to null
        }
    }
}

/** What of the owner's calendars could not be read, and why. */
internal fun unread(cal: JsonObject): List<String> =
    if (cal.int("accounts") == 0) listOf("No Google account connected (Connections)")
    else
        strings(cal, "no_permission").map { "Calendar access not granted: $it" } +
            strings(cal, "signed_out").map { "Sign-in expired (Connections): $it" } +
            strings(cal, "problems").map { "Calendar not readable: $it" }

@Composable
private fun Schedule(h: JsonObject, s: JsonObject?, modifier: Modifier) {
    val cal = h.obj("schedule")
    val all = cal?.rows("events").orEmpty()
    val day = Day(h.str("now").orEmpty())
    val today = all.mapNotNull { e -> day.time(e)?.let { e to it } }
    // The first whole-day event and the first with a time; one that runs into tomorrow ("Now") is today's.
    val tomorrow =
        all.mapNotNull { e ->
                day.next()
                    .time(e)
                    ?.first
                    ?.takeIf { it != "Now" }
                    ?.let { "$it ${e.str("summary")}" to (it == "All day") }
            }
            .distinctBy { it.second }
            .joinToString(" · ") { it.first }
    val next =
        today.firstOrNull { (e, _) -> !e.flag("all_day") && (secondsSince(e.str("start") ?: "") ?: 0) < 0 }?.first
    val unread = cal?.let(::unread).orEmpty()
    Section("Schedule", modifier, "Today · ${plural(today.size, "event")}", fill = true) {
        // Scrolls in its card on a busy day, so the foot lines (Tomorrow, Voice Report) stay at its bottom.
        Column(Modifier.padding(top = Space.s4).weight(1f).verticalScroll(rememberScrollState())) {
            // an empty day is said only when at least one calendar was read
            if (today.isEmpty() && (cal?.int("accounts") ?: 0) > unread.size) Empty("Nothing scheduled today.")
            for ((e, time) in today) {
                val past = e.str("end")?.let { (secondsSince(it) ?: -1) > 0 } == true && !e.flag("all_day")
                val isNext = e === next
                Row(
                    Modifier.fillMaxWidth()
                        .drawBehind {
                            edge(Side.Top, C.tint2)
                            if (isNext)
                                drawRoundRect(
                                    C.fg,
                                    Offset(-10.dp.toPx(), 9.dp.toPx()),
                                    Size(3.dp.toPx(), 14.dp.toPx()),
                                    CornerRadius(2.dp.toPx()),
                                )
                        }
                        .padding(vertical = Space.s6)
                ) {
                    Text(
                        time.first,
                        style = T.bodySm,
                        color = if (past) C.fg4 else C.fg3,
                        modifier = Modifier.width(44.dp),
                        maxLines = 1,
                    )
                    Column(Modifier.padding(start = Space.s10).weight(1f)) {
                        Text(
                            e.str("summary") ?: "",
                            style = T.bodySm,
                            color = if (past) C.fg4 else C.fg,
                            maxLines = 1,
                            overflow = TextOverflow.Ellipsis,
                        )
                        val soon = if (isNext) "in ${span(-(secondsSince(e.str("start") ?: "") ?: 0))}" else null
                        val sub = listOfNotNull(time.second, e.str("where"), soon).joinToString(" · ")
                        if (!past && sub.isNotEmpty())
                            Text(sub, style = T.meta, color = C.fg4, maxLines = 1, overflow = TextOverflow.Ellipsis)
                    }
                }
            }
            for (line in unread) Text(line, style = T.meta, color = C.warn)
        }
        val gate = s?.obj("voice_gate")
        Facts(
            listOfNotNull(
                "Source" to "Primary calendars",
                tomorrow.ifEmpty { null }?.let { "Tomorrow" to it },
                gate?.let { "Voice reports" to if (it.flag("eligible")) "Allowed now" else "Not allowed now" },
            )
        )
    }
}

/**
 * What the Usage card counts in: the tokens Clark used, or what they cost; pressing the total changes it. Kept in this
 * device's [Store] under `usage_unit`, so the choice holds between runs.
 */
internal enum class UsageUnit(val id: String) {
    Tokens("tokens"),
    Usd("usd"),
}

/** The unit kept in the store; anything else, and nothing kept, is Tokens. */
internal fun usageUnit(kept: String?): UsageUnit = UsageUnit.entries.firstOrNull { it.id == kept } ?: UsageUnit.Tokens

/** One figure of the card: [n] tokens, or the [usd] they cost, written as the keys' own amounts are. */
internal fun usageWord(unit: UsageUnit, n: Long, usd: Double): String =
    if (unit == UsageUnit.Usd) amount(usd, "usd") else tokens(n)

/** One day's bars in [unit]: its token parts, or the dollars they cost. */
internal fun usageStack(day: JsonObject, unit: UsageUnit): List<Double> =
    (day[if (unit == UsageUnit.Usd) "usd" else "parts"] as? JsonArray).orEmpty().map {
        (it as? JsonPrimitive)?.doubleOrNull ?: 0.0
    }

/**
 * The card's title. In dollars it says the figures are the tokens converted at a third party's list and not a bill, as
 * D-FY says of the keys' own counting; the card is 320 high, so this goes in the title and takes no line of its own.
 */
internal fun usageTitle(u: JsonObject, unit: UsageUnit): String =
    "Usage · last 30 days" +
        when {
            unit == UsageUnit.Tokens -> ""
            !u.flag("priced") -> " · no prices yet"
            else -> " · list prices"
        }

@OptIn(ExperimentalLayoutApi::class)
@Composable
private fun Usage(h: JsonObject, modifier: Modifier) {
    val store = LocalShell.current.store
    var unit by remember { mutableStateOf(usageUnit(store.read("usage_unit"))) }
    // No usage yet still takes its place, so the cards beside it keep theirs.
    val u =
        h.obj("usage")
            ?: return Glass(modifier) {
                Text("Usage · last 30 days", style = T.bodySm, color = C.fg4, maxLines = 1)
                Empty("No usage yet.")
            }
    val prompt = u.long("prompt") ?: 0
    val output = u.long("output") ?: 0
    val promptUsd = u.num("prompt_usd") ?: 0.0
    val outputUsd = u.num("output_usd") ?: 0.0
    val series = (u["series"] as? JsonArray)?.map { (it as JsonPrimitive).content }.orEmpty()
    val shades = listOf(C.fg, C.fg3, C.fg5)
    Glass(modifier) {
        Text(usageTitle(u, unit), style = T.bodySm, color = C.fg4, maxLines = 1, overflow = TextOverflow.Ellipsis)
        // Board: the legend wraps under the total when the card is narrow (flex-wrap, legend pushed right).
        FlowRow(
            horizontalArrangement = Arrangement.spacedBy(Space.s12),
            verticalArrangement = Arrangement.spacedBy(Space.s6),
            itemVerticalAlignment = Alignment.Bottom,
        ) {
            Column {
                val other = if (unit == UsageUnit.Tokens) UsageUnit.Usd else UsageUnit.Tokens
                val change = {
                    unit = other
                    store.write("usage_unit", other.id)
                }
                Text(
                    usageWord(unit, prompt + output, promptUsd + outputUsd),
                    style = T.title2,
                    color = C.fg,
                    modifier =
                        Modifier.semantics {
                                role = Role.Button
                                onClick(if (other == UsageUnit.Usd) "Show in dollars" else "Show in tokens", null)
                            }
                            .press(onClick = change)
                            // A click takes no focus: the ring, which is for the keyboard, would stay over the lines
                            // above and below.
                            .pointerInput(other) { detectTapGestures { change() } },
                )
                Text(
                    "input ${usageWord(unit, prompt, promptUsd)} · output ${usageWord(unit, output, outputUsd)}",
                    style = T.meta,
                    color = C.fg4,
                )
            }
            Row(Modifier.weight(1f), horizontalArrangement = Arrangement.spacedBy(Space.s12, Alignment.End)) {
                series.forEachIndexed { i, name ->
                    Row(
                        verticalAlignment = Alignment.CenterVertically,
                        horizontalArrangement = Arrangement.spacedBy(Space.s6),
                    ) {
                        Canvas(Modifier.size(8.dp)) { drawRect(shades[i.coerceAtMost(2)]) }
                        Text(seriesName(name), style = T.meta, color = C.fg4)
                    }
                }
            }
        }
        Spacer(Modifier.weight(1f))
        UsageChart(u.rows("days"), shades, unit)
        Column(Modifier.padding(top = Space.s12), verticalArrangement = Arrangement.spacedBy(Space.s4)) {
            u.rows("providers").chunked(2).forEach { pair ->
                Row(horizontalArrangement = Arrangement.spacedBy(Space.s12)) {
                    for (p in pair) Row(Modifier.weight(1f)) {
                        Text(usageProvider(p.str("name")), style = T.meta, color = C.fg4)
                        Text(
                            " ${usageWord(unit, p.long("tokens") ?: 0, p.num("usd") ?: 0.0)}",
                            style = T.meta,
                            color = C.fg,
                        )
                    }
                    if (pair.size == 1) Spacer(Modifier.weight(1f))
                }
            }
            // The models with no price, named rather than counted as free (D-FY); only the dollars leave them out.
            if (unit == UsageUnit.Usd) unpricedWord(u)?.let { Text(it, style = T.meta, color = C.warn, maxLines = 2) }
        }
    }
}

/** 30 stacked bars (board: bar 52 % of its step, baseline hairline, first / middle / Today under it), 140 high. */
@Composable
private fun UsageChart(days: List<JsonObject>, shades: List<Color>, unit: UsageUnit) {
    val stacks = days.map { usageStack(it, unit) }
    val max =
        (stacks.maxOfOrNull { it.sum() } ?: 0.0).takeIf { it > 0 } ?: 1.0 // nothing used: flat, never a division by 0
    val grow = rememberGrow()
    Column {
        Canvas(Modifier.fillMaxWidth().height(126.dp)) {
            val step = size.width / days.size.coerceAtLeast(1)
            val room = size.height * 0.92f * grow
            stacks.forEachIndexed { i, parts ->
                var y = size.height
                parts.forEachIndexed { k, v ->
                    val bar = (room * v / max).toFloat()
                    drawRect(shades[k.coerceAtMost(2)], Offset(i * step, y - bar), Size(step * 0.52f, bar))
                    y -= bar
                }
            }
            edge(Side.Bottom, C.surface3)
        }
        Box(
            Modifier.fillMaxWidth().padding(top = Space.s4)
        ) { // a Row would centre the middle date between the other two
            for ((day, side) in
                listOf(
                    days.firstOrNull()?.str("date")?.let(::monthDay) to Alignment.CenterStart,
                    days.getOrNull(days.size / 2)?.str("date")?.let(::monthDay) to Alignment.Center,
                    "Today" to Alignment.CenterEnd,
                )) Text(day.orEmpty(), Modifier.align(side), style = T.caption, color = C.fg4)
        }
    }
}

/** The card's two columns (owner, 2026-12-22): Clark itself, its Agents last; then connections and devices. */
private val PROCESS_COLUMNS =
    listOf(
        listOf("supervisor", "wsl:clark-db", "system", "memory", "llm", "agents"),
        listOf("tunnel", "ui-api", "device", "device-link", "computer-use", "browser", "voice"),
    )

/** "Clark" for Core's slug; an Agent's slug with a capital. */
internal fun seriesName(slug: String): String = if (slug == "core") "Clark" else slug.replaceFirstChar(Char::uppercase)

private fun usageProvider(id: String?): String = if (id == "local") "Local" else providerName(id)

/** The processes of `status`, each as the quicker `beats` view has it when that has one. */
internal fun processes(status: JsonObject?, beats: JsonObject?): List<JsonObject> {
    val newer = beats?.rows("processes").orEmpty().associateBy { it.str("name") }
    return status?.rows("processes").orEmpty().map { newer[it.str("name")] ?: it }
}

/** Seconds since [p]'s heartbeat, on the clock of the [reading] it came with: this device's own clock takes no part. */
internal fun age(p: JsonObject, reading: JsonObject?): Long? {
    val now = reading?.str("now") ?: return null
    return p.str("at")?.let { (isoSeconds(now) - isoSeconds(it)).coerceAtLeast(0) }
}

/**
 * Whether each is up and how old its heartbeat is, as the server says each second; without a connection the dots are
 * grey and the ages hold: nothing is known then.
 */
@Composable
private fun Processes(s: JsonObject?, client: UiClient, live: Boolean, modifier: Modifier) {
    val beats = watchShown(client, "beats")
    val procs = remember(s, beats) { processes(s, beats) }
    fun up(p: JsonObject) = p.flag("up")
    val (agents, others) = procs.partition { it.str("name")?.startsWith("agent:") == true }
    // A process with no heartbeat yet has no age to show: a dash, never "down".
    val cells =
        others.map { p ->
            Triple(
                p.str("name") ?: "",
                if (!live || p.str("at") == null) C.fg4 else if (up(p)) C.ok else C.danger,
                age(p, beats ?: s)?.let(::span) ?: "—",
            )
        } +
            listOfNotNull(
                agents
                    .takeIf { it.isNotEmpty() }
                    ?.let { a ->
                        val n = a.count(::up)
                        Triple("agents", if (!live) C.fg4 else if (n == a.size) C.ok else C.warn, "$n of ${a.size}")
                    }
            )
    // One that is not installed is left out and its column closes up; one the columns do not name goes under the
    // shorter.
    val (left, right) =
        PROCESS_COLUMNS.map { names -> names.mapNotNull { n -> cells.find { it.first == n } }.toMutableList() }
    for (cell in cells) if (PROCESS_COLUMNS.none { cell.first in it })
        (if (left.size <= right.size) left else right) += cell
    Section(
        "Processes",
        modifier,
        if (s == null) "—" else if (live) "${procs.count(::up)} of ${procs.size} up" else "${procs.size}",
        fill = true,
    ) {
        Spacer(Modifier.weight(1f))
        Row(horizontalArrangement = Arrangement.spacedBy(Space.s18)) {
            for (column in listOf(left, right)) Column(
                Modifier.weight(1f),
                verticalArrangement = Arrangement.spacedBy(Space.s2),
            ) {
                for ((name, color, value) in column) {
                    Row(
                        verticalAlignment = Alignment.CenterVertically,
                        horizontalArrangement = Arrangement.spacedBy(Space.s8),
                    ) {
                        Dot(color, 7.dp)
                        Text(
                            name,
                            style = T.meta.copy(lineHeight = 15.sp),
                            color = C.fg,
                            maxLines = 1,
                            overflow = TextOverflow.Ellipsis,
                            modifier = Modifier.weight(1f),
                        )
                        Text(value, style = T.meta.copy(lineHeight = 15.sp), color = C.fg4, maxLines = 1)
                    }
                }
            }
        }
    }
}

@Composable
private fun Database(h: JsonObject, s: JsonObject?, client: UiClient, live: Boolean, modifier: Modifier) {
    val db = h.obj("database")
    val delays = postgresDelays(client)
    val silent = live && delays.isNotEmpty() && delays.last() == null
    Section(
        "Database",
        if (silent) modifier.border(1.dp, C.danger, RoundedCornerShape(Radius.card)) else modifier,
        if (silent) "Not answering" else if (db?.str("mode") == "local") "Local · WSL" else "Hosted",
        metaColor = if (silent) C.dangerFg else C.fg3,
        fill = true,
        icon = I.database,
    ) {
        Spacer(Modifier.weight(1f))
        Column(verticalArrangement = Arrangement.spacedBy(Space.s4)) {
            Facts(listOf("Realtime" to if (!live || s == null) "—" else if (s.flag("realtime")) "On" else "Off"))
            Row(verticalAlignment = Alignment.CenterVertically) {
                Text("Latency", style = T.meta, color = C.fg4, modifier = Modifier.weight(1f))
                Sparkline(delays, Modifier.width(72.dp).height(14.dp))
                // a fixed width: the graph stays where it is as the number gains and loses digits
                Text(
                    delays.lastOrNull()?.takeIf { live }?.let { "$it ms" } ?: "—",
                    style = T.meta,
                    color = C.fg,
                    textAlign = TextAlign.End,
                    maxLines = 1,
                    modifier = Modifier.width(48.dp),
                )
            }
            if (silent) Text("Nothing can be read or saved until it answers.", style = T.meta, color = C.dangerFg)
            else
                Facts(
                    listOf("Last backup" to (if (s == null) "—" else s.str("last_backup")?.let(::dayTime) ?: "Never"))
                )
        }
    }
}

/** The database's delays of the last minute in ms, oldest first; null where it did not answer. */
@Composable
private fun postgresDelays(client: UiClient): List<Long?> =
    (watchShown(client, "database")?.get("ms") as? JsonArray).orEmpty().map { (it as? JsonPrimitive)?.longOrNull }

/**
 * A view that is sent every second or two, watched only while the window is on screen: the client outlives it on the
 * phone. Null while it is not.
 */
@Composable
private fun watchShown(client: UiClient, name: String): JsonObject? {
    val shown by LocalLifecycleOwner.current.lifecycle.currentStateFlow.collectAsState()
    if (!shown.isAtLeast(Lifecycle.State.STARTED)) return null
    val flow = remember(client) { client.watch(name) }
    DisposableEffect(flow) { onDispose { client.unwatch(flow) } }
    val view by flow.collectAsState()
    return view
}

/** The newest value at the right edge, 0 at the bottom; a null leaves a gap. */
@Composable
private fun Sparkline(values: List<Long?>, modifier: Modifier) {
    Canvas(modifier) {
        val top = values.maxOfOrNull { it ?: 0 }?.coerceAtLeast(1) ?: return@Canvas
        val step = size.width / (SPARK_POINTS - 1)
        val pen = 1.25.dp.toPx()
        fun at(i: Int, v: Long) =
            Offset(size.width - (values.lastIndex - i) * step, size.height - pen - (size.height - 2 * pen) * v / top)
        values.zipWithNext().forEachIndexed { i, (a, b) ->
            if (a != null && b != null) drawLine(C.fg3, at(i, a), at(i + 1, b), pen, StrokeCap.Round)
        }
        values.lastOrNull()?.let { drawCircle(C.ok, 2.dp.toPx(), at(values.lastIndex, it)) }
    }
}

/** As many as ui-api keeps (`home.DELAYS`). */
private const val SPARK_POINTS = 30
