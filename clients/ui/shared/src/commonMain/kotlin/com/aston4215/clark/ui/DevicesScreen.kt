package com.aston4215.clark.ui

import androidx.compose.foundation.ScrollState
import androidx.compose.foundation.horizontalScroll
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.BoxWithConstraints
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxHeight
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.ExperimentalComposeUiApi
import androidx.compose.ui.Modifier
import androidx.compose.ui.backhandler.BackHandler
import androidx.compose.ui.unit.Dp
import androidx.compose.ui.unit.dp
import kotlin.time.Clock
import kotlin.time.ExperimentalTime
import kotlinx.coroutines.delay
import kotlinx.serialization.json.JsonObject

/** What the Devices page shows: the picked device, or one of the lists every device shares. */
enum class DeviceTab(internal val title: String) {
    Device("Device"),
    Places("Places"),
    Credentials("Credentials"),
    Recipes("Recipes"),
    Sessions("Sessions"),
}

/**
 * The Devices page (boards W-40b, A-40b): each device drawn as what it is with what Clark does on it, and under it the
 * picked device or a shared list. View `devices`, ops `device.*` and `cred.*`. [edit]: the row whose form is open, ""
 * for a new one.
 */
@OptIn(ExperimentalComposeUiApi::class, ExperimentalTime::class)
@Composable
fun DevicesScreen(client: UiClient, device: String? = null, tab: DeviceTab = DeviceTab.Device, edit: String? = null) {
    var asked by remember { mutableStateOf(device) }
    var tab by remember { mutableStateOf(tab) }
    val view = watched(client, "devices") { it }
    val page = rememberOps(client).let { ops -> remember { DevicePage(client, ops, edit) } }
    val devices = view?.rows("devices").orEmpty()
    // the one asked for, else the one Clark uses, else the first; kept from then on, so a session that starts moves
    // nothing
    val picked =
        devices.firstOrNull { it.str("id") == asked }
            ?: devices.firstOrNull { it.obj("session") != null }
            ?: devices.firstOrNull()
    val id = picked?.str("id")
    LaunchedEffect(id) { if (id != null) asked = id }
    val errors by client.viewErrors.collectAsState()
    val current = "devices" !in errors // false once the link closed or the view failed: running times stand still
    var now by remember { mutableStateOf(Clock.System.now().toString()) }
    LaunchedEffect(current) {
        while (current) {
            now = Clock.System.now().toString()
            delay(15_000)
        }
    }
    val changed =
        devices.map { it.obj("session")?.str("id") to it.obj("last")?.str("ended_at") }.takeIf { view != null }
    val (all, readAll) = rememberSessions(client, null, changed)
    val open: (DeviceTab) -> Unit = {
        tab = it
        page.edit = null
        page.note = null
    }
    var adding by remember { mutableStateOf(false) }
    val shown = DevicesShown(page, view, devices, picked, now, current, all, readAll, changed) { adding = true }

    if (isPhone()) {
        BackHandler(enabled = tab != DeviceTab.Device || page.edit != null) {
            if (page.edit != null) page.edit = null else open(DeviceTab.Device)
        }
        val edits = tab == DeviceTab.Places || tab == DeviceTab.Credentials
        FadeSwap(tab to (edits && page.edit != null), Modifier.fillMaxSize()) { (t, editing) ->
            if (editing && view != null)
                if (t == DeviceTab.Places) PlaceEditor(page, view) else CredentialEditor(page, view)
            else if (t == DeviceTab.Device) PhoneDevice(shown, { asked = it }, open)
            else PhoneList(shown, t) { open(DeviceTab.Device) }
        }
    } else {
        val list = if (view != null && picked == null && tab == DeviceTab.Device) DeviceTab.Places else tab
        WideDevices(
            shown,
            list,
            {
                asked = it
                open(DeviceTab.Device)
            },
            open,
        )
        if (view != null && list == DeviceTab.Places) PlaceEditor(page, view)
        if (view != null && list == DeviceTab.Credentials) CredentialEditor(page, view)
    }

    page.asking?.let { a -> ConfirmDialog(a.title, a.body, a.action, a.act) { page.asking = null } }
    if (adding) AddDeviceDialog(client, devices) { adding = false }
}

/** What both widths draw. */
private class DevicesShown(
    val page: DevicePage,
    val view: JsonObject?,
    val devices: List<JsonObject>,
    val picked: JsonObject?,
    val now: String,
    val current: Boolean,
    val all: SessionPages,
    val readAll: () -> Unit,
    val changed: Any?,
    val add: () -> Unit,
) {
    val names
        get() = devices.associate { it.str("id").orEmpty() to it.str("name").orEmpty() }

    fun remove(d: JsonObject) {
        page.asking =
            Ask(
                "Remove ${d.str("name")}?",
                "It is signed out and can no longer reach Clark. Its sessions are deleted. It can join again by signing in." +
                    (if (d.obj("session") != null) " Its running session stops." else "") +
                    if (d.str("platform") == "windows") ""
                    else " Notification triggers of an agent with no other phone or watch stop.",
                "Remove",
            ) {
                page.ops.run("device.rm", args("id" to d.str("id")), toast = "Removed")
            }
    }

    fun clearHealth() {
        page.asking =
            Ask(
                "Delete all health data?",
                "Every stored value is deleted from Clark. What an agent already read stays in its conversation, and Samsung Health keeps its own. Backups made before keep them until they are replaced.",
                "Delete",
            ) {
                page.ops.run("health.clear", toast = "Deleted")
            }
    }
}

/** Its ended sessions of the last 7 days: a running one is on its screen. */
private fun weekOf(pages: SessionPages, d: JsonObject) =
    pages.week?.let { "Sessions · ${(it - if (d.obj("session") != null) 1 else 0).coerceAtLeast(0)} this week" }
        ?: "Sessions this week"

private fun recent(s: JsonObject) = within(s.str("started_at"), 7)

@Composable
private fun NoDevices(modifier: Modifier) =
    Notice(I.devices, "No devices yet", "A device joins when it signs in to Clark.", modifier)

// ---- Windows

private const val BOARD = 944f // the three columns of the board's stage and their gaps
private val PANEL_HIGH = 376.dp

@Composable
private fun WideDevices(s: DevicesShown, tab: DeviceTab, pick: (String) -> Unit, open: (DeviceTab) -> Unit) =
    BoxWithConstraints(Modifier.fillMaxSize()) {
        val wide = maxWidth.value - 56
        val room = maxHeight - 44.dp
        val scroll = rememberScrollState()
        Column(Modifier.fillMaxSize().verticalScroll(scroll).padding(horizontal = Space.s28, vertical = Space.s22)) {
            val view = s.view
            PageHeader(
                "Devices",
                view?.let { plural(s.devices.size, "device") },
                if (view == null) emptyList()
                else
                    listOfNotNull(
                        Stat("${s.devices.count(::online)}", "online"),
                        Stat("${s.devices.count { it.obj("session") != null }}", "in use by Clark"),
                        s.all.week?.let { Stat("$it", if (it == 1) "session this week" else "sessions this week") },
                    ),
                bones = loadingBones(view, s.page.client, "devices"),
            ) {
                if (view != null) Btn("Add device", s.add, icon = I.plus)
            }
            Column(Modifier.heightIn(min = 26.dp)) {
                Stale(s.page.client, "devices")
                ProblemLine(s.page.ops.problem)
                NoteLine(s.page.note)
            }
            val columns = (wide / BOARD).coerceIn(0.7f, 1f)
            if (view == null) {
                Loaded(
                    view,
                    s.page.client,
                    "devices",
                    modifier = Modifier.weight(1f),
                    skeleton = { DevicesPage(columns) },
                ) {}
                return@Column
            }
            val fits = wide / stageWidth(s.devices).coerceAtLeast(1f)
            // a stage that fits does not scroll: scrolling cuts the dark behind the last name off at the edge
            val scale = fits.coerceIn(0.7f, 1f)
            val stageHigh = (266 * scale).dp + 56.dp + 22.dp
            if (s.devices.isEmpty()) NoDevices(Modifier.height(stageHigh))
            else
                Stage(
                    s.devices,
                    s.picked?.str("id"),
                    s.now,
                    s.current,
                    false,
                    scale,
                    (if (fits < 0.7f) Modifier.horizontalScroll(rememberScrollState()) else Modifier).padding(
                        bottom = Space.s22
                    ),
                    pick,
                ) { d, m ->
                    d.obj("session")?.let { StopButton(s.page, it, m) }
                }
            // a window taller than the board's gives the panel the rest
            Panel(s, view, tab, Grid(columns), maxOf(PANEL_HIGH, room - PAGE_HEAD - 26.dp - stageHigh), open)
        }
    }

@Composable
private fun Panel(s: DevicesShown, view: JsonObject, tab: DeviceTab, grid: Grid, high: Dp, open: (DeviceTab) -> Unit) =
    Glass(Modifier.fillMaxWidth().height(high), PaddingValues(horizontal = 21.dp)) {
        val tabs = DeviceTab.entries.filter { it != DeviceTab.Device || s.picked != null }
        Box(Modifier.fillMaxWidth().height(48.dp), Alignment.BottomStart) {
            Tabs(
                tabs.map { if (it == DeviceTab.Device) s.picked?.str("name").orEmpty() else it.title },
                tabs.indexOf(tab),
                { open(tabs[it]) },
                halo = false,
                under = 14.dp, // the words in the middle of the 48, as the button is
            )
            Box(Modifier.align(Alignment.CenterEnd)) {
                when (tab) {
                    DeviceTab.Device -> s.picked?.let { d -> DangerPill("Remove device", { s.remove(d) }) }
                    DeviceTab.Places -> Btn("Add place", { s.page.edit = "" }, icon = I.plus)
                    DeviceTab.Credentials -> Btn("Add credential", { s.page.edit = "" }, icon = I.plus)
                    else -> {}
                }
            }
        }
        FadeSwap(tab, Modifier.fillMaxWidth().weight(1f)) { t ->
            if (t == DeviceTab.Device) s.picked?.let { DeviceColumns(s, it, grid) }
            else {
                val scroll = rememberScrollState()
                Column(Modifier.fillMaxSize().verticalScroll(scroll).padding(bottom = Space.s14)) {
                    SharedList(s, view, t, grid)
                    if (t == DeviceTab.Sessions) LoadOlder(s.all, scroll)
                }
            }
        }
    }

@Composable
private fun SharedList(s: DevicesShown, view: JsonObject, tab: DeviceTab, grid: Grid?) =
    when (tab) {
        DeviceTab.Places -> Places(s.page, view, grid)
        DeviceTab.Credentials -> Credentials(s.page, view, top = false)
        DeviceTab.Recipes -> Recipes(s.page, view, top = false)
        else -> Sessions(s.page.client, s.all, s.readAll, grid, s.names, top = grid != null)
    }

/** The picked device: its sessions, and beside them what it reports and what it permits. */
@Composable
private fun DeviceColumns(s: DevicesShown, d: JsonObject, grid: Grid) {
    val id = d.str("id").orEmpty()
    val (mine, read) = rememberSessions(s.page.client, id, s.changed)
    Row(Modifier.fillMaxSize(), Arrangement.spacedBy(grid.gap)) {
        val scroll = remember(id) { ScrollState(0) }
        Column(Modifier.weight(1.25f).fillMaxHeight().verticalScroll(scroll).padding(bottom = Space.s14)) {
            Caption(weekOf(mine, d))
            Sessions(s.page.client, mine, read, null, null, keep = ::recent)
            LoadOlder(mine, scroll, wanted = mine.rows?.lastOrNull()?.let(::recent) == true)
        }
        Column(Modifier.weight(1f).fillMaxHeight().verticalScroll(rememberScrollState()).padding(bottom = Space.s14)) {
            Caption(statusTitle(d))
            Status(d)
            Spacer(Modifier.height(Space.s10))
            Caption("Permissions")
            Permits(d)
            WhoMay(d, "Change", "Agents with access")
            if (showsHealth(d, s.devices)) {
                Spacer(Modifier.height(Space.s10))
                Caption("Health data")
                HealthData(s, 46.dp, "From all devices")
            }
        }
    }
}

@Composable private fun Caption(text: String) = Quiet(text, Modifier.padding(top = Space.s14, bottom = Space.s8))

private fun statusTitle(d: JsonObject) = if (online(d)) "Status" else "Last known status"

/** What the device reports, a line each: "Active app: Excel". */
@Composable
private fun Status(d: JsonObject) {
    for ((k, v) in facts(d)) Row(
        Modifier.fillMaxWidth().hairline().heightIn(min = if (isPhone()) 44.dp else 34.dp),
        Arrangement.spacedBy(Space.s14),
        Alignment.CenterVertically,
    ) {
        val glyph =
            when (k) {
                "Active app" -> I.devices
                "Network" -> I.web
                "Place" -> I.pin
                "Screen" -> I.eye
                "Battery",
                "Last battery level" -> I.power
                "Worn" -> I.watch
                "Paired" -> I.check
                else -> I.clock
            }
        Icon(glyph, 14.dp, C.fg3)
        Plain("$k: $v", color = if (online(d)) C.fg else C.fg3, lines = 2)
    }
}

/** What the device lets Clark do: reported by it, and changed only there. */
@Composable
private fun Permits(d: JsonObject) {
    for ((k, v) in can(d)) Row(
        Modifier.fillMaxWidth().hairline().heightIn(min = 46.dp).padding(vertical = Space.s6),
        Arrangement.spacedBy(Space.s12),
        Alignment.CenterVertically,
    ) {
        Column(Modifier.weight(1f)) {
            Plain(k)
            if (carried(d)) Quiet("Set on the device")
        }
        Plain(v, color = if (online(d)) C.fg2 else C.fg4)
    }
}

/** The Agents that may use a device or a credential: set on the Agent's page only. */
@Composable
internal fun WhoMay(o: JsonObject, change: String, title: String? = null) {
    val shell = LocalShell.current
    Row(
        Modifier.fillMaxWidth()
            .hairline(title != null)
            .heightIn(min = if (title != null) 46.dp else 0.dp)
            .padding(vertical = if (title != null) Space.s6 else 0.dp),
        Arrangement.spacedBy(Space.s12),
        Alignment.CenterVertically,
    ) {
        Column(Modifier.weight(1f)) {
            if (title != null) Plain(title)
            val names = namesWord(strings(o, "agents"))
            if (title != null) Quiet(names, lines = 3) else Plain(names, lines = 3)
        }
        Btn(change, { shell.go(Page.Agents) }, size = BtnSize.Row, on = "agents with access")
    }
}

/** What the watch and the phone's Health Connect gave: one store, whichever device is picked. */
@Composable
private fun HealthData(s: DevicesShown, high: Dp, whose: String) =
    Row(
        Modifier.fillMaxWidth().hairline().heightIn(min = high),
        Arrangement.spacedBy(Space.s12),
        Alignment.CenterVertically,
    ) {
        Plain(whose, Modifier.weight(1f))
        DangerPill("Delete all health data", s::clearHealth)
    }

// ---- the phone

@Composable
private fun PhoneDevice(s: DevicesShown, pick: (String) -> Unit, open: (DeviceTab) -> Unit) = PageColumn {
    PageHeader("Devices") {
        if (s.view != null) IconBtn(I.plus, "Add device", s.add, size = 44.dp, iconSize = 18.dp, color = C.fg3)
    }
    Stale(s.page.client, "devices")
    ProblemLine(s.page.ops.problem)
    val view = s.view
    if (view == null) {
        Loaded(view, s.page.client, "devices", modifier = Modifier.weight(1f), skeleton = { DevicesPage(1f) }) {}
        return@PageColumn
    }
    val d = s.picked
    if (d == null) NoDevices(Modifier)
    else {
        Stage(
            s.devices,
            d.str("id"),
            s.now,
            s.current,
            true,
            1f,
            Modifier.horizontalScroll(rememberScrollState()),
            pick,
        )
        Row(
            Modifier.fillMaxWidth().heightIn(min = 44.dp),
            Arrangement.spacedBy(Space.s12),
            Alignment.CenterVertically,
        ) {
            Column(Modifier.weight(1f).onAurora()) {
                Text(d.str("name").orEmpty(), style = T.title3, color = C.fg)
                val state =
                    if (stateWord(d) == "Offline") "Offline since ${whenWord(d.str("seen_at"))}" else stateWord(d)
                Text("$state · ${platformWord(d.str("platform"))}", style = T.bodySm, color = C.fg3)
            }
            d.obj("session")?.let { StopButton(s.page, it) }
        }
        Section(statusTitle(d), Modifier.fillMaxWidth()) { Status(d) }
        val (mine, read) = rememberSessions(s.page.client, d.str("id"), s.changed)
        Section(weekOf(mine, d), Modifier.fillMaxWidth()) {
            Sessions(s.page.client, mine, read, null, null, keep = ::recent)
            if (mine.more && mine.rows?.lastOrNull()?.let(::recent) == true) // the newest 30 of the week are here
                Row(
                    Modifier.fillMaxWidth().hairline().pressRow({ open(DeviceTab.Sessions) }).height(48.dp),
                    verticalAlignment = Alignment.CenterVertically,
                ) {
                    Quiet("Older ones are in Sessions")
                }
        }
        Section("Permissions", Modifier.fillMaxWidth()) {
            Permits(d)
            WhoMay(d, "Change", "Agents with access")
        }
        if (showsHealth(d, s.devices))
            Section("Health data", Modifier.fillMaxWidth()) { HealthData(s, 56.dp, "From all devices") }
    }
    Section("All devices", Modifier.fillMaxWidth()) {
        for ((t, glyph, n) in
            listOf(
                Triple(DeviceTab.Places, I.pin, spots(view).count { it.fence != null }),
                Triple(DeviceTab.Credentials, I.lock, view.rows("credentials").size),
                Triple(DeviceTab.Recipes, I.recipe, view.rows("recipes").size),
                Triple(DeviceTab.Sessions, I.clock, s.all.total),
            )) Row(
            Modifier.fillMaxWidth().hairline().pressRow({ open(t) }).height(52.dp),
            Arrangement.spacedBy(Space.s14),
            Alignment.CenterVertically,
        ) {
            Icon(glyph, 18.dp, C.fg3)
            Plain(t.title, Modifier.weight(1f))
            Text(n?.toString().orEmpty(), style = T.bodySm.num, color = C.fg3)
            Icon(I.chevronRight, 14.dp, C.fg4)
        }
    }
    if (d != null) DangerPill("Remove device", { s.remove(d) }, Modifier.fillMaxWidth())
}

@Composable
private fun PhoneList(s: DevicesShown, tab: DeviceTab, back: () -> Unit) {
    val scroll = rememberScrollState()
    Column(
        Modifier.fillMaxSize().verticalScroll(scroll).padding(start = Space.s16, end = Space.s16, bottom = Space.s16),
        Arrangement.spacedBy(Space.s12),
    ) {
        PhoneBack(back) {
            PageHeader(tab.title) {
                val add =
                    when (tab) {
                        DeviceTab.Places -> "Add place"
                        DeviceTab.Credentials -> "Add credential"
                        else -> null
                    }
                if (add != null && s.page.edit != "")
                    IconBtn(I.plus, add, { s.page.edit = "" }, size = 44.dp, iconSize = 18.dp, color = C.fg3)
            }
        }
        Text(
            when (tab) {
                DeviceTab.Places ->
                    "Clark detects when your phone is at one of these. Reports are spoken aloud only where voice is allowed, and never while your calendar is busy."
                DeviceTab.Credentials ->
                    "Logins that Clark types during Device Use, only in the apps and sites they are restricted to."
                DeviceTab.Recipes ->
                    "Recorded steps of finished sessions. A repeated task follows them and runs faster."
                else -> "Every Device Use session, newest first."
            },
            style = T.bodySm,
            color = C.fg3,
            modifier = Modifier.onAurora(),
        )
        Stale(s.page.client, "devices")
        ProblemLine(s.page.ops.problem)
        NoteLine(s.page.note)
        val view = s.view
        if (view == null) Loaded(view, s.page.client, "devices", modifier = Modifier.weight(1f)) {}
        else Glass(Modifier.fillMaxWidth(), PaddingValues(Space.s16, Space.s6)) { SharedList(s, view, tab, null) }
    }
    if (tab == DeviceTab.Sessions) LoadOlder(s.all, scroll)
}
