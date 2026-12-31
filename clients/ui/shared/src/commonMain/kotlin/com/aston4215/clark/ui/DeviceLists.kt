package com.aston4215.clark.ui

import androidx.compose.animation.animateContentSize
import androidx.compose.animation.core.animateFloatAsState
import androidx.compose.foundation.ScrollState
import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxHeight
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.derivedStateOf
import androidx.compose.runtime.getValue
import androidx.compose.runtime.key
import androidx.compose.runtime.mutableStateListOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.rotate
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.semantics.heading
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.semantics.stateDescription
import androidx.compose.ui.text.SpanStyle
import androidx.compose.ui.text.buildAnnotatedString
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.text.withStyle
import androidx.compose.ui.unit.dp
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import kotlinx.serialization.json.JsonObject

// The Devices page's lists: Places and sessions, as tables on Windows (a [Grid]) and as rows on the phone (no [Grid]),
// and Recipes. Credentials have DeviceCredentials.

/** The panel's three columns, under the edges of the stage's first three devices (board W-40b). */
internal class Grid(scale: Float) {
    val a = (378 * scale).dp
    val b = (124 * scale).dp
    val gap = (STAGE_GAP * scale).dp
}

@Composable
internal fun Grid.Line(
    modifier: Modifier = Modifier,
    align: Alignment.Vertical = Alignment.CenterVertically,
    first: @Composable () -> Unit = {},
    second: @Composable () -> Unit = {},
    third: @Composable () -> Unit = {},
) =
    Row(modifier.fillMaxWidth(), Arrangement.spacedBy(gap), align) {
        Box(Modifier.width(a)) { first() }
        Box(Modifier.width(b)) { second() }
        Box(Modifier.weight(1f)) { third() }
    }

@Composable
private fun Grid.Head(first: String, second: String, third: String, fourth: String? = null) =
    Line(
        Modifier.padding(top = Space.s14, bottom = Space.s8),
        first = { Quiet(first) },
        second = { Quiet(second) },
        third = {
            Row {
                Quiet(third, Modifier.weight(1f))
                if (fourth != null) Quiet(fourth, Modifier.width(SPEAKS + ACTION))
            }
        },
    )

private val SPEAKS = 72.dp
private val ACTION = 76.dp

@Composable
internal fun Quiet(text: String, modifier: Modifier = Modifier, color: Color = C.fg3, lines: Int = 1) =
    Text(text, modifier, style = T.meta, color = color, maxLines = lines, overflow = TextOverflow.Ellipsis)

@Composable
internal fun Plain(text: String, modifier: Modifier = Modifier, color: Color = C.fg, lines: Int = 1) =
    Text(text, modifier, style = rowText(), color = color, maxLines = lines, overflow = TextOverflow.Ellipsis)

/** What the page's parts share: its ops, the row whose form is open, the question asked, the sessions being stopped. */
internal class DevicePage(val client: UiClient, val ops: OpRunner, edit: String?) {
    /** The key of the row whose form is open; "" for a new one. */
    var edit by mutableStateOf(edit)
    var asking by mutableStateOf<Ask?>(null)
    /** What an op left behind that the owner should know. */
    var note by mutableStateOf<String?>(null)
    private val stopping = mutableStateListOf<String>()

    fun stopping(id: String) = id in stopping

    /** Ends one session, not its task. It counts as stopping until the view no longer has it, or Clark refused. */
    fun stop(id: String) {
        if (id in stopping) return
        stopping += id
        var asked = false
        ops.run("device.session.stop", args("id" to id)) { asked = true }
            .invokeOnCompletion { if (!asked) stopping -= id }
    }
}

internal class Ask(val title: String, val body: String, val action: String, val act: () -> Unit)

@Composable
internal fun StopButton(page: DevicePage, session: JsonObject, modifier: Modifier = Modifier) {
    val id = session.str("id") ?: return
    val stopping = page.stopping(id)
    Btn(if (stopping) "Stopping…" else "Stop", { page.stop(id) }, modifier, Kind.DangerOutline, enabled = !stopping)
}

/** A field of a form: its name over it. */
@Composable
private fun Named(
    label: String,
    value: String,
    onChange: (String) -> Unit,
    modifier: Modifier = Modifier,
    placeholder: String = "",
    secret: Boolean = false,
    onEnter: () -> Unit,
) =
    Column(modifier, verticalArrangement = Arrangement.spacedBy(Space.s4)) {
        Quiet(label)
        LineField(
            label,
            value,
            onChange,
            Modifier.fillMaxWidth(),
            placeholder = placeholder,
            secret = secret,
            onEnter = onEnter,
        )
    }

/** Remove at the left of what a form ends with, Cancel and [action] at the right. */
@Composable
internal fun FormButtons(
    page: DevicePage,
    action: String,
    ready: Boolean,
    onSave: () -> Unit,
    onRemove: (() -> Unit)?,
) =
    Row(Modifier.fillMaxWidth(), Arrangement.spacedBy(Space.s6), Alignment.CenterVertically) {
        if (onRemove != null) Btn("Remove", onRemove, Modifier.flushStart(), kind = Kind.QuietDanger)
        Spacer(Modifier.weight(1f))
        Btn("Cancel", { page.edit = null })
        Btn(action, onSave, kind = Kind.Primary, enabled = ready && !page.ops.busy)
    }

@Composable
internal fun Wrong(text: String?, color: Color = C.dangerFg) {
    if (text != null) Quiet(text, color = color, lines = 2)
}

/** A list's room: a form that opens or a row that goes moves the rest. */
@Composable
internal fun Listed(content: @Composable () -> Unit) =
    Column(Modifier.fillMaxWidth().animateContentSize(Motion.spec(Motion.PANEL))) { content() }

private val FORM = Arrangement.spacedBy(Space.s12)

// ---- Places

private val Spot.key
    get() = if (home) "the home setting" else name

@Composable
internal fun Places(page: DevicePage, view: JsonObject, grid: Grid?) = Listed {
    grid?.Head("Place", "Radius", "Location", "Voice")
    spots(view).forEachIndexed { i, spot ->
        key(spot.key) {
            val here = whoIsAt(view, spot)
            val radius = spot.fence?.num("radius_m")
            val meters = radius?.let { "${if (it % 1.0 == 0.0) it.toLong().toString() else it.toString()} m" }
            val missed = "May be missed".takeIf { radius != null && radius < 100 }
            val edit: @Composable () -> Unit = {
                Btn(
                    if (spot.fence == null) "Set" else "Edit",
                    { page.edit = spot.key },
                    size = BtnSize.Row,
                    on = spot.name,
                )
            }
            val there = if (here.isEmpty()) null else hereWord(view, spot)
            Column(Modifier.fillMaxWidth().hairline(grid != null || i > 0)) {
                if (grid != null)
                    grid.Line(
                        Modifier.heightIn(min = 56.dp),
                        first = {
                            Column {
                                Plain(spot.name)
                                Quiet(
                                    if (spot.fence == null) "Not set" else hereWord(view, spot),
                                    color = if (there != null) C.ok else C.fg3,
                                )
                            }
                        },
                        second = {
                            if (meters != null)
                                Column {
                                    Plain(meters)
                                    Wrong(missed, C.warn)
                                }
                        },
                        third = {
                            Row(verticalAlignment = Alignment.CenterVertically) {
                                Plain(spot.fence?.let(::at).orEmpty(), Modifier.weight(1f), C.fg3)
                                Box(Modifier.width(SPEAKS)) {
                                    if (spot.fence != null) if (spot.home) Plain("Always") else SpeakSwitch(page, spot)
                                }
                                Box(Modifier.width(ACTION), Alignment.CenterEnd) { edit() }
                            }
                        },
                    )
                else
                    Row(
                        Modifier.fillMaxWidth().padding(vertical = Space.s10),
                        Arrangement.spacedBy(Space.s14),
                        Alignment.CenterVertically,
                    ) {
                        Column(Modifier.weight(1f)) {
                            Text(
                                buildAnnotatedString {
                                    append(spot.name)
                                    if (there != null)
                                        withStyle(SpanStyle(C.ok, T.meta.fontSize)) { append(" · $there") }
                                },
                                style = T.body,
                                color = C.fg,
                            )
                            Quiet(meters?.let { "Within $it" } ?: "Not set")
                            Wrong(missed, C.warn)
                        }
                        if (spot.fence != null)
                            if (spot.home) Quiet("Voice always on")
                            else
                                Row(
                                    horizontalArrangement = Arrangement.spacedBy(Space.s8),
                                    verticalAlignment = Alignment.CenterVertically,
                                ) {
                                    Quiet("Voice")
                                    SpeakSwitch(page, spot)
                                }
                        edit()
                    }
            }
        }
    }
}

private fun at(fence: JsonObject) = listOf("lat", "lon").joinToString { k -> fence.num(k)?.let(::degrees) ?: "?" }

/** Whether reports may be spoken at a place; written with the place as it is stored. */
@Composable
private fun SpeakSwitch(page: DevicePage, spot: Spot) {
    val fence = spot.fence ?: return
    val saved = fence.flag("speak")
    val draft = remember { Draft(saved) }
    LaunchedEffect(fence) { draft.view(saved) }
    Toggle(
        draft.shown,
        Modifier.touchTarget().semanticsLabel("Voice allowed at ${spot.name}"),
        saving = draft.saving,
    ) { on ->
        draft.write(on)
        var ok = false
        page.ops
            .run(
                "device.place.add",
                args(
                    "name" to spot.name,
                    "lat" to fence["lat"],
                    "lon" to fence["lon"],
                    "radius" to fence["radius_m"],
                    "speak" to on,
                ),
                toast = "Saved",
            ) {
                ok = true
            }
            .invokeOnCompletion { draft.done(ok) }
    }
}

/**
 * The map and form of [DevicePage.edit]: a new place, or where one there is lies and how far it reaches (boards W-40d,
 * A-40d).
 */
@Composable
internal fun PlaceEditor(page: DevicePage, view: JsonObject) {
    val edit = page.edit ?: return
    val spot = if (edit == "") null else spots(view).firstOrNull { it.key == edit }
    if (edit != "" && spot == null) {
        LaunchedEffect(Unit) { page.edit = null }
        return
    } // removed meanwhile, elsewhere
    key(edit) { PlaceForm(page, view, spot) }
}

private fun where(fence: JsonObject?): Spotted? =
    fence?.num("lat")?.let { lat -> fence.num("lon")?.let { Spotted(lat, it) } }

/** How far a place reaches, by what it is; the radius beside it takes any other number. */
private class PlaceSize(val metres: Int, val title: String, val sub: String)

private val SIZES =
    listOf(
        PlaceSize(150, "Building", "fits most places"),
        PlaceSize(400, "Block", "a campus or a mall"),
        PlaceSize(1000, "Neighbourhood", "the area around it"),
    )

@Composable
private fun PlaceForm(page: DevicePage, view: JsonObject, spot: Spot?) {
    var name by remember { mutableStateOf("") }
    var at by remember { mutableStateOf(where(spot?.fence)) } // left as it was, it goes back as it is stored
    var radius by remember { mutableStateOf(spot?.fence?.str("radius_m")?.removeSuffix(".0") ?: "150") }
    val speaks = spot?.fence?.flag("speak") ?: false
    var speak by remember { mutableStateOf(speaks) }
    var address by remember { mutableStateOf<String?>(null) } // of the pin, while it stands where the search put it
    var jump by remember { mutableStateOf<Spotted?>(null) }
    val r = radius.trim().toDoubleOrNull()?.takeIf { it.isFinite() && it > 0 }
    val taken =
        spot == null &&
            (name.trim().equals("home", ignoreCase = true) || view.rows("places").any { it.str("name") == name.trim() })
    val ready = at != null && r != null && (spot != null || name.isNotBlank()) && !taken
    fun save() {
        val to = at
        if (!ready || to == null || page.ops.busy) return
        val f = args("lat" to to.lat, "lon" to to.lon, "radius" to r)
        val (op, all) =
            if (spot?.home == true) "device.home" to f
            else
                "device.place.add" to
                    JsonObject(
                        f + args("name" to (spot?.name ?: name.trim()), "speak" to speak.takeIf { it != speaks })
                    )
        page.ops.run(op, all, toast = if (spot == null) "Added" else "Saved") { d ->
            page.note = d.str("warning")
            page.edit = null
        }
    }
    val remove: (() -> Unit)? =
        spot
            ?.takeIf { it.fence != null }
            ?.let {
                {
                    page.asking =
                        Ask(
                            "Remove ${it.name}?",
                            "Arrivals and departures are no longer detected. Triggers that name it stay and never fire.",
                            "Remove",
                        ) {
                            page.edit = null
                            if (it.home) page.ops.run("device.home.clear", toast = "Removed")
                            else
                                page.ops.run("device.place.rm", args("name" to it.name), toast = "Removed") { d ->
                                    page.note =
                                        strings(d, "orphaned_triggers")
                                            .ifEmpty { null }
                                            ?.let { t ->
                                                "${plural(t.size, "trigger")} ${if (t.size == 1) "names" else "name"} it and will never fire."
                                            }
                                }
                        }
                }
            }
    val title = spot?.name ?: "Add place"
    val phone = isPhone()
    val known = remember {
        spots(view)
            .filter { it.key != spot?.key }
            .mapNotNull { s -> where(s.fence)?.let { Marked(s.name, it, s.fence?.num("radius_m") ?: 0.0) } }
    }
    val start = remember { openAt(at, known.map { it.at }) }
    val map: @Composable (Modifier) -> Unit = { m ->
        Box(m) {
            PlaceMap(
                start,
                { at },
                r,
                known,
                {
                    at = it
                    address = null
                },
                Modifier.fillMaxSize(),
                jump,
                top = if (phone) 68.dp else 56.dp,
            )
            PlaceSearch(page.client, Modifier.fillMaxWidth().padding(Space.s12)) { found, spotted ->
                at = spotted
                address = found
                jump = spotted
            }
        }
    }
    val nameField: @Composable (Modifier) -> Unit = {
        if (spot == null) Named("Name", name, { name = it }, it, placeholder = "Gym", onEnter = ::save)
    }
    val radiusField: @Composable () -> Unit = {
        FormPart("Radius") {
            WholeField(
                "Radius in metres",
                radius,
                { radius = it },
                unit = "m",
                digits = 6,
                width = 80.dp,
                ok = r != null,
            )
        }
    }
    val sizes: @Composable () -> Unit = {
        if (phone) ChoiceChips(SIZES.map { it.metres to it.title }, r?.toInt()) { radius = "$it" }
        else
            FormPart("Size") {
                Column(verticalArrangement = Arrangement.spacedBy(Space.s8)) {
                    for (s in SIZES) ChoiceCard(s.title, "${s.metres} m · ${s.sub}", r == s.metres.toDouble()) {
                        radius = "${s.metres}"
                    }
                }
            }
    }
    val voice: @Composable () -> Unit = {
        if (spot?.home != true) // at Home it always is
            Row(Modifier.fillMaxWidth(), Arrangement.spacedBy(Space.s12), Alignment.CenterVertically) {
                Column(Modifier.weight(1f)) {
                    Plain("Voice allowed")
                    Quiet("Reports may be spoken aloud here", lines = 2)
                }
                Toggle(speak, Modifier.touchTarget().semanticsLabel("Voice allowed")) { speak = it }
            }
    }
    val location: @Composable () -> Unit = {
        FormPart(if (address != null) "Address" else "Location") {
            val shown = address
            val pin = at
            if (shown != null) Plain(shown, lines = 3)
            else if (pin != null) Text("${degrees(pin.lat)}, ${degrees(pin.lon)}", style = rowText().num, color = C.fg)
            else
                Plain(
                    "Search for the address, or ${if (phone) "tap" else "click"} the map.",
                    color = C.fg2,
                    lines = 2,
                )
        }
    }
    val wrong: @Composable () -> Unit = {
        Wrong("This name is already in use.".takeIf { taken })
        Wrong("Android detects a radius under 100 m unreliably.".takeIf { r != null && r < 100 }, C.warn)
        ProblemLine(page.ops.problem)
    }
    val buttons: @Composable () -> Unit = {
        FormButtons(page, if (spot == null) "Add place" else "Save", ready, ::save, remove)
    }
    if (phone)
        Column(Modifier.fillMaxSize()) {
            Box(Modifier.padding(horizontal = Space.s16)) { PhoneBack({ page.edit = null }) { PageHeader(title) } }
            map(Modifier.fillMaxWidth().weight(1f))
            Column(Modifier.fillMaxWidth().background(C.surface).hairline().padding(Space.s16), FORM) {
                location()
                Row(horizontalArrangement = Arrangement.spacedBy(Space.s12)) {
                    nameField(Modifier.weight(1f))
                    radiusField()
                }
                sizes()
                voice()
                wrong()
                buttons()
            }
        }
    else
        DialogPanel(title, { page.edit = null }, 960.dp) {
            Row(Modifier.fillMaxWidth().heightIn(max = 620.dp).fillMaxHeight()) {
                map(Modifier.weight(1f).fillMaxHeight())
                Box(Modifier.width(1.dp).fillMaxHeight().background(C.tint3))
                Column(Modifier.width(300.dp).fillMaxHeight().padding(Space.s24)) {
                    Text(title, style = T.title3, color = C.fg, modifier = Modifier.semantics { heading() })
                    Column(
                        Modifier.weight(1f).verticalScroll(rememberScrollState()).padding(vertical = Space.s16),
                        Arrangement.spacedBy(Space.s16),
                    ) {
                        nameField(Modifier)
                        location()
                        sizes()
                        radiusField()
                        voice()
                        wrong()
                    }
                    buttons()
                }
            }
        }
}

@Composable
internal fun Nothing(text: String) =
    Text(text, style = T.bodySm, color = C.fg3, modifier = Modifier.padding(vertical = Space.s14))

// ---- Recipes

@Composable
internal fun Recipes(page: DevicePage, view: JsonObject, top: Boolean) = Listed {
    val all = view.rows("recipes")
    if (all.isEmpty()) Nothing("No recipes. Clark records one when the steps of a finished session can be repeated.")
    all.forEachIndexed { i, r -> key(r.str("platform"), r.str("name")) { RecipeLine(page, r, top || i > 0) } }
}

@Composable
private fun RecipeLine(page: DevicePage, r: JsonObject, line: Boolean) {
    var open by remember { mutableStateOf(false) }
    val name = r.str("name").orEmpty()
    val which = args("platform" to r.str("platform"), "name" to name)
    val delete: @Composable () -> Unit = {
        Btn(
            "Delete",
            {
                page.asking =
                    Ask(
                        "Delete ${recipeTitle(name)}?",
                        "The recorded steps are deleted. The next such task works them out again.",
                        "Delete",
                    ) {
                        page.ops.run("device.recipe.rm", which, toast = "Deleted")
                    }
            },
            size = BtnSize.Row,
            on = name,
        )
    }
    Column(Modifier.fillMaxWidth().hairline(line)) {
        GlyphRow(I.recipe, recipeTitle(name), recipeLine(r), line = false) {
            StepsToggle(open) { open = !open }
            delete()
        }
        if (open) Opened(page.client, "device.recipe", which) { d -> Steps(strings(d, "steps")) }
    }
}

/** "Steps" with a chevron that says whether they are open. */
@Composable
private fun StepsToggle(open: Boolean, toggle: (() -> Unit)? = null) {
    val turn by animateFloatAsState(if (open) 180f else 0f, Motion.spec(Motion.SCRIM))
    Row(
        (if (toggle == null) Modifier
            else
                Modifier.pressRow(toggle, RoundedCornerShape(Radius.md))
                    .semantics { stateDescription = if (open) "Open" else "Closed" }
                    .heightIn(min = if (isPhone()) 48.dp else 28.dp))
            .padding(horizontal = Space.s4),
        Arrangement.spacedBy(Space.s4),
        Alignment.CenterVertically,
    ) {
        Plain("Steps", color = C.fg3)
        Icon(I.chevronDown, 12.dp, C.fg3, Modifier.rotate(turn))
    }
}

// ---- sessions

private const val PAGE = 30
private const val PAGE_MAX = 200 // ui-api's

/** The ended sessions of one device, or of all, newest first, a page at a time. */
internal class SessionPages(private val client: UiClient, private val device: String?) {
    /** null: not read yet. */
    var rows by mutableStateOf<List<JsonObject>?>(null)
        private set

    var total by mutableStateOf<Int?>(null)
        private set

    var week by mutableStateOf<Int?>(null)
        private set

    var more by mutableStateOf(false)
        private set

    var failed by mutableStateOf<String?>(null)
        private set

    private val one = Mutex() // a page follows the rows it was asked after

    /** The first page again, as long as what is shown, or the page after it. */
    suspend fun load(older: Boolean) = one.withLock {
        val shown = rows.orEmpty()
        val limit = if (older) PAGE else shown.size.coerceIn(PAGE, PAGE_MAX)
        val a =
            client.call(
                "device.sessions",
                args(
                    "device" to device,
                    "limit" to limit,
                    "before" to if (older) shown.lastOrNull()?.str("started_at") else null,
                ),
            )
        failed = if (a.ok) null else a.message ?: a.code ?: "Clark did not answer."
        if (!a.ok) return@withLock
        val data = a.data ?: EMPTY
        val page = data.rows("sessions")
        rows = if (older) (rows.orEmpty() + page).distinctBy { it.str("id") } else page
        more = page.size == limit
        if (!older) {
            total = data.int("total")
            week = data.int("week")
        }
    }
}

/** [SessionPages] read, and read again when a session [changed] or the owner asks. */
@Composable
internal fun rememberSessions(client: UiClient, device: String?, changed: Any?): Pair<SessionPages, () -> Unit> {
    val pages = remember(device) { SessionPages(client, device) }
    var again by remember { mutableStateOf(0) }
    LaunchedEffect(pages, changed, again) { pages.load(older = false) }
    return pages to { again++ }
}

/** Reads the next page when [scroll] is near its end, while [wanted]. */
@Composable
internal fun LoadOlder(pages: SessionPages, scroll: ScrollState, wanted: Boolean = true) {
    val end by remember(scroll) { derivedStateOf { scroll.value >= scroll.maxValue - 200 } }
    val size = pages.rows?.size
    LaunchedEffect(pages, end, size, wanted, pages.failed) {
        if (size != null && end && wanted && pages.more && pages.failed == null) pages.load(older = true)
    }
}

/** The rows of [pages] that [keep] lets through; [names]: the devices by id, for the list of all of them. */
@Composable
internal fun Sessions(
    client: UiClient,
    pages: SessionPages,
    retry: () -> Unit,
    grid: Grid?,
    names: Map<String, String>?,
    top: Boolean = true,
    keep: (JsonObject) -> Boolean = { true },
) {
    val rows = pages.rows?.filter { it.str("ended_at") != null && keep(it) }
    if (names != null) grid?.Head("Task", "Device", "Result")
    when {
        rows == null && pages.failed != null ->
            Notice(
                I.warning,
                "Sessions did not load",
                pages.failed,
                danger = true,
                action = "Try again",
                onAction = retry,
            )
        rows == null -> rememberBones().Rows(4, 53.dp, trail = 42.dp)
        rows.isEmpty() ->
            Box(Modifier.fillMaxWidth().hairline(top)) {
                Nothing(
                    when {
                        pages.total != 0 ->
                            if (names == null) "No finished session in the last 7 days." else "No finished session yet."
                        names == null -> "No sessions on this device yet."
                        else -> "No sessions yet."
                    }
                )
            }
        else -> {
            rows.forEachIndexed { i, s ->
                key(s.str("id")) {
                    SessionLine(
                        client,
                        s,
                        grid.takeIf { names != null },
                        names?.get(s.str("device")).takeIf { names != null },
                        top || i > 0,
                    )
                }
            }
            if (pages.failed != null)
                Row(
                    Modifier.fillMaxWidth().hairline().padding(vertical = Space.s8),
                    Arrangement.SpaceBetween,
                    Alignment.CenterVertically,
                ) {
                    Quiet("Not all sessions loaded")
                    Btn("Try again", retry, size = BtnSize.Row)
                }
        }
    }
}

/** One ended session; it opens to its result, its steps and the recipe it followed. */
@Composable
private fun SessionLine(client: UiClient, s: JsonObject, grid: Grid?, device: String?, line: Boolean) {
    var open by remember { mutableStateOf(false) }
    val goal = s.str("goal").orEmpty()
    val outcome = outcomeWord(s)
    val done = outcome == "Done"
    val press = Modifier.pressRow({ open = !open }).semantics { stateDescription = if (open) "Open" else "Closed" }
    Column(Modifier.fillMaxWidth().hairline(line).animateContentSize(Motion.spec(Motion.PANEL))) {
        if (grid != null)
            grid.Line(
                press.heightIn(min = 56.dp),
                first = {
                    Column {
                        Plain(goal)
                        Quiet(
                            "${s.str("agent") ?: "A removed agent"} · ${spent(s.str("started_at"), s.str("ended_at"))}"
                        )
                    }
                },
                second = { Plain(device.orEmpty()) },
                third = {
                    Row(verticalAlignment = Alignment.CenterVertically) {
                        Column(Modifier.weight(1f)) {
                            Plain(outcome, color = outcomeColor(s))
                            Quiet(whenWord(s.str("started_at")))
                        }
                        StepsToggle(open)
                    }
                },
            )
        else
            GlyphRow(
                if (done) I.check else I.close,
                goal,
                sessionLine(s, device),
                line = false,
                press,
            ) {
                StepsToggle(open)
            }
        if (open)
            Opened(client, "device.session", args("id" to s.str("id").orEmpty())) { d ->
                d.str("result")?.takeIf { it.isNotBlank() }?.let { Text(it, style = T.bodySm, color = C.fg2) }
                Steps(strings(d, "steps"))
                d.str("recipe")?.let { Quiet("Recipe: ${recipeTitle(it)}", lines = 2) }
            }
    }
}

/** What a row holds, read when it opens. */
@Composable
private fun Opened(client: UiClient, op: String, args: JsonObject, content: @Composable (JsonObject) -> Unit) {
    var read by remember { mutableStateOf<JsonObject?>(null) }
    var failed by remember { mutableStateOf<String?>(null) }
    var again by remember { mutableStateOf(0) }
    LaunchedEffect(again) {
        failed = null
        val a = client.call(op, args)
        if (a.ok) read = a.data ?: EMPTY else failed = a.message ?: a.code ?: "Clark did not answer."
    }
    Column(
        Modifier.fillMaxWidth().padding(start = 30.dp, top = Space.s2, bottom = Space.s14),
        verticalArrangement = Arrangement.spacedBy(Space.s8),
    ) {
        val d = read
        val why = failed
        if (why != null)
            Row(Modifier.fillMaxWidth(), Arrangement.spacedBy(Space.s8), Alignment.CenterVertically) {
                Quiet(why, Modifier.weight(1f), C.dangerFg, lines = 2)
                Btn("Try again", { again++ })
            }
        else if (d == null)
            rememberBones().let {
                it.Line(220.dp, 20.dp)
                it.Line(150.dp, 20.dp)
            }
        else content(d)
    }
}

@Composable
private fun Steps(steps: List<String>) {
    if (steps.isEmpty()) Quiet("No steps were recorded.")
    Column(verticalArrangement = Arrangement.spacedBy(Space.s2)) {
        steps.forEachIndexed { i, step ->
            Row(horizontalArrangement = Arrangement.spacedBy(Space.s10)) {
                Text(
                    "${i + 1}",
                    Modifier.width(if (steps.size > 99) 22.dp else 14.dp),
                    style = T.meta.num,
                    color = C.fg4,
                    textAlign = TextAlign.End,
                )
                Quiet(step, lines = 3)
            }
        }
    }
}
