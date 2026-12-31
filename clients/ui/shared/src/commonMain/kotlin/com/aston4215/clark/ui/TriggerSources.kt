package com.aston4215.clark.ui

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.shape.RoundedCornerShape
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
import androidx.compose.ui.unit.dp
import kotlinx.serialization.json.JsonObject

// The forms of the triggers that read a device, a folder, a service or a request (TriggerForms.kt has the others).

@Composable
internal fun DeviceForm(f: FormEnv, old: JsonObject?, fill: (Filled) -> Unit) {
    var field by remember {
        mutableStateOf(DeviceField.entries.firstOrNull { it.key == old?.str("field") } ?: DeviceField.Battery)
    }
    var device by remember { mutableStateOf(old?.str("device")) }
    var below by remember { mutableStateOf(old?.str("above") == null) }
    var percent by remember { mutableStateOf((old?.str("below") ?: old?.str("above"))?.toIntOrNull() ?: 20) }
    var value by remember { mutableStateOf(old?.str("value")) } // null: any change
    DevicePart(f, device) { device = it }
    FormPart("State") {
        ChoiceChips(DeviceField.entries.map { it to it.label }, field) {
            field = it
            value = if (it == DeviceField.Network) "wifi" else if (it.yes.isNotEmpty()) "true" else null
        }
    }
    val any = null to "Any change"
    when (field) {
        DeviceField.Battery ->
            FormPart("Level") {
                Row(
                    verticalAlignment = Alignment.CenterVertically,
                    horizontalArrangement = Arrangement.spacedBy(Space.s10),
                ) {
                    Segmented(listOf("Below", "Above"), if (below) 0 else 1, { below = it == 0 })
                    Whole("Battery level", percent, 1..99, 2, "%") { percent = it }
                }
            }
        DeviceField.App ->
            FormPart("App", help = "The package name on a phone, the process name on a PC, such as excel.exe.") {
                Column(verticalArrangement = Arrangement.spacedBy(Space.s8)) {
                    ChoiceChips(listOf(false to "Any change", true to "One app"), value != null) {
                        value = if (it) "" else null
                    }
                    value?.let { Input(it, { v -> value = v }, placeholder = "com.example.app", mono = true) }
                }
            }
        DeviceField.Network -> FormPart("Changes to") { ChoiceChips(NETWORKS, value) { value = it } }
        DeviceField.Unlock ->
            FormPart("Changes to", help = "Whether Clark can unlock the phone by itself.") {
                ChoiceChips(listOf(any) + UNLOCKS, value) { value = it }
            }
        else ->
            FormPart("Changes to") {
                ChoiceChips(listOf("true" to field.yes, "false" to field.no, any), value) { value = it }
            }
    }
    val set = value
    Tell(
        when {
            field == DeviceField.Battery ->
                if (percent !in 1..99) null
                else args("field" to field.key, "device" to device, (if (below) "below" else "above") to percent)
            set?.isBlank() == true -> null
            else ->
                args(
                    "field" to field.key,
                    "device" to device,
                    "value" to if (field.yes.isNotEmpty() && set != null) set == "true" else set?.trim(),
                )
        },
        fill,
    )
}

@Composable
internal fun NotificationForm(f: FormEnv, old: JsonObject?, fill: (Filled) -> Unit) {
    var app by remember { mutableStateOf(old?.str("app") ?: "*") }
    var apps by remember { mutableStateOf<List<JsonObject>>(emptyList()) }
    val carried = f.devices.filter { it.str("platform") in HANDHELD }
    val may = carried.any { it.str("id") in f.allowed("devices") }
    LaunchedEffect(may) {
        apps = f.client.call("trigger.apps", args("slug" to f.slug)).data?.rows("apps").orEmpty()
    }
    if (f.devicesView != null && !may) {
        if (carried.isEmpty()) Missing("No phone or watch is paired. Pair one on the Devices page.")
        for (d in carried) {
            val id = d.str("id").orEmpty()
            Missing("${f.name} has no access to ${f.deviceNames[id]}.", "Allow", !f.ops.busy) { f.allow("devices", id) }
        }
    }
    FormPart("App", help = "Apps with notifications in the last 3 days come first.".takeIf { apps.isNotEmpty() }) {
        Column(verticalArrangement = Arrangement.spacedBy(Space.s8)) {
            for (a in apps.take(APPS_SHOWN)) {
                val name = a.str("package").orEmpty()
                ChoiceCard(a.str("app").orEmpty(), plural(a.int("count"), "recent notification"), app == name) {
                    app = name
                }
            }
            ChoiceCard("Any app", "Every notification of the allowed devices", app == "*") { app = "*" }
        }
    }
    Fold("Advanced", open = app != "*" && old != null) {
        Input(
            if (app == "*") "" else app,
            { app = it.trim().ifEmpty { "*" } },
            label = "Package name",
            placeholder = "com.kakao.talk",
            mono = true,
        )
    }
    val name = apps.firstOrNull { it.str("package") == app }?.str("app")
    Tell(args("app" to app), fill, may, name?.let { "$it on the allowed devices" })
}

private const val APPS_SHOWN = 6 // the rest are typed under Advanced

private const val OTHER_FOLDER = "\u0000other" // no folder has this name

@Composable
internal fun FileForm(f: FormEnv, old: JsonObject?, fill: (Filled) -> Unit) {
    val allowed = f.allowed("paths")
    var picked by remember { mutableStateOf(old?.str("folder")) }
    var picking by remember { mutableStateOf(false) }
    val folder = picked ?: allowed.firstOrNull().orEmpty()
    var glob by remember { mutableStateOf(old?.str("glob") ?: "*") }
    var on by remember {
        mutableStateOf(
            if (old == null) setOf("created")
            else strings(old, "on").toSet().ifEmpty { setOf("created", "changed", "removed") }
        )
    }
    val at = folder.trim()
    val may = at.isNotEmpty() && insideAny(at, allowed)
    FormPart("Folder", help = "Subfolders are included.") {
        SelectField(
            folder,
            (allowed + folder).filter { it.isNotEmpty() }.distinct().map { it to it } +
                (OTHER_FOLDER to "Another folder…"),
            { if (it == OTHER_FOLDER) picking = true else picked = it },
            placeholder = "Select a folder",
            fit = true,
        )
    }
    if (picking)
        FolderPicker(
            f.client,
            {
                picking = false
                picked = it
            },
        ) {
            picking = false
        }
    if (at.isNotEmpty() && !may)
        Missing("${f.name} has no access to this folder.", "Allow", !f.ops.busy) { f.allow("paths", at) }
    val types = typesOf(glob)
    FormPart("File type") {
        ChoiceSet(
            listOf<Pair<FileType?, String>>(null to "Any file") + FileType.entries.map { it to it.label },
            types?.ifEmpty { setOf(null) }.orEmpty(),
        ) { now ->
            // "Any file" and the types put each other out
            glob = globOf(if (null in now && types?.isEmpty() != true) emptySet() else now.filterNotNull().toSet())
        }
    }
    FormPart("Runs when a file is") {
        ChoiceSet(listOf("created" to "Added", "changed" to "Changed", "removed" to "Deleted"), on) { on = it }
    }
    Fold("Advanced", open = types == null) {
        Input(
            glob,
            { glob = it },
            label = "File name pattern",
            placeholder = "invoice-*.pdf | *.xlsx",
            mono = true,
        )
    }
    Tell(
        if (at.isEmpty() || on.isEmpty()) null
        else
            args(
                "folder" to at,
                "glob" to glob.trim().ifEmpty { "*" },
                "on" to if (on.size == 3) null else list(listOf("created", "changed", "removed").filter { it in on }),
            ),
        fill,
        may,
    )
}

@Composable
internal fun HealthForm(f: FormEnv, old: JsonObject?, fill: (Filled) -> Unit) {
    var metric by remember {
        mutableStateOf(Metric.entries.firstOrNull { it.key == old?.str("kind") } ?: Metric.HeartRate)
    }
    var above by remember { mutableStateOf(old?.str("below") == null) }
    var value by remember { mutableStateOf(old?.str("above") ?: old?.str("below") ?: "") }
    var minutes by remember { mutableStateOf(old?.str("for_minutes") ?: if (old == null) "10" else "0") }
    var asleep by remember { mutableStateOf(old?.str("value") != "awake") }
    val may = f.perms?.flag("health") == true
    if (!may)
        Missing(
            "${f.name} has no access to health data. What it reads goes to its model's provider.",
            "Allow",
            !f.ops.busy,
        ) {
            f.permit(args(*f.perms.orEmpty().toList().toTypedArray(), "health" to true))
        }
    FormPart("Metric") {
        ChoiceChips(Metric.entries.map { it to it.label }, metric) {
            if (it != metric) value = ""
            metric = it
        }
    }
    val rises = metric == Metric.Steps // a day's count only grows
    if (metric == Metric.Sleep)
        FormPart("Changes to") { ChoiceChips(listOf(true to "Asleep", false to "Awake"), asleep) { asleep = it } }
    else
        FormPart(
            "Limit",
            help =
                when (metric) {
                    Metric.BloodPressure -> "Compared with the systolic value."
                    Metric.Steps -> "Runs once a day, when the count passes this number."
                    else -> null
                },
        ) {
            Row(
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(Space.s10),
            ) {
                if (!rises) Segmented(listOf("Above", "Below"), if (above) 0 else 1, { above = it == 0 })
                WholeField(
                    metric.label,
                    value,
                    { value = it },
                    unit = metric.unit,
                    digits = 6,
                    ok = value.isEmpty() || positive(value) != null,
                )
            }
        }
    // an empty span, or 0, is none
    val span = if (minutes.isEmpty() || minutes.toDoubleOrNull() == 0.0) null else positive(minutes)
    if (metric == Metric.HeartRate)
        FormPart("Minimum duration", help = "0 runs at once.") {
            WholeField(
                "Minimum duration",
                minutes,
                { minutes = it },
                unit = "minutes",
                ok = (minutes.toDoubleOrNull() ?: 0.0) <= DAY_MINUTES,
            )
        }
    val limit = positive(value)
    Tell(
        when {
            metric == Metric.Sleep -> args("kind" to metric.key, "value" to if (asleep) "asleep" else "awake")
            limit == null || (minutes.toDoubleOrNull() ?: 0.0) > DAY_MINUTES -> null
            else ->
                args(
                    "kind" to metric.key,
                    (if (above || rises) "above" else "below") to limit,
                    "for_minutes" to span.takeIf { metric == Metric.HeartRate },
                )
        },
        fill,
        may,
    )
}

private const val DAY_MINUTES = 1440

@Composable
internal fun MonitorForm(f: FormEnv, old: JsonObject?, fill: (Filled) -> Unit) {
    val known = f.connections?.mcp?.filter { it.enabled }
    val allowed = f.allowed("mcp")
    var picked by remember { mutableStateOf(old?.str("server")) }
    val server =
        picked ?: known?.map { it.name }?.let { n -> n.firstOrNull { it in allowed } ?: n.firstOrNull() }.orEmpty()
    var words by remember { mutableStateOf("") }
    var tool by remember { mutableStateOf(old?.str("tool").orEmpty()) }
    var given by remember { mutableStateOf(old?.obj("args")?.toString() ?: "{}") }
    var found by remember { mutableStateOf<JsonObject?>(null) } // what Clark chose for the words
    var every by remember {
        mutableStateOf<Int?>(old?.num("every")?.toInt()?.coerceAtLeast(1) ?: 300)
    }
    if (known != null && known.isEmpty() && server.isEmpty()) {
        Missing("No MCP server is connected. Add one on the Connections page.")
        Tell(null, fill)
        return
    }
    FormPart("Service") {
        SelectField(
            server,
            (known.orEmpty().map { it.name } + server).filter { it.isNotEmpty() }.distinct().map { it to it },
            {
                if (it != server) {
                    tool = ""
                    given = "{}"
                    found = null
                }
                picked = it
            },
            fit = true,
        )
    }
    val may = server in allowed
    if (server.isNotEmpty() && !may)
        Missing("${f.name} has no access to $server.", "Allow", !f.ops.busy) { f.allow("mcp", server) }
    FormPart("Condition", help = "Clark selects the tool and its arguments from this description.") {
        Column(verticalArrangement = Arrangement.spacedBy(Space.s8)) {
            Input(words, { words = it }, placeholder = "A new issue assigned to me", lines = 2)
            Row(
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(Space.s12),
            ) {
                Btn(
                    if (f.ops.busy && words.isNotBlank()) "Selecting…" else "Select tool",
                    {
                        f.ops.run(
                            "trigger.draft_monitor",
                            args("agent" to f.slug, "server" to server, "text" to words.trim()),
                        ) {
                            found = it
                            tool = it.str("tool").orEmpty()
                            given = (it.obj("args") ?: EMPTY).toString()
                        }
                    },
                    enabled = may && words.isNotBlank() && !f.ops.busy,
                    size = BtnSize.Row,
                )
                found?.let {
                    Text(
                        it.str("summary").orEmpty().ifEmpty { it.str("tool").orEmpty() } +
                            if (it.flag("read_only")) "" else " This tool may change data: check it under Advanced.",
                        style = T.meta,
                        color = C.fg3,
                        modifier = Modifier.weight(1f),
                    )
                }
            }
        }
    }
    FormPart("Check every") {
        SpanField("Check every", every, TimeUnit.entries, 1..365 * 86400) { every = it }
    }
    val asks = "mcp.$server.$tool" in f.allowed("approval")
    val sent = jsonObject(given)
    Fold("Advanced", open = old != null) {
        Column(verticalArrangement = Arrangement.spacedBy(Space.s14)) {
            val tools = known?.firstOrNull { it.name == server }?.tools.orEmpty()
            FormPart("Tool", help = tools.firstOrNull { it.name == tool }?.about) {
                SelectField(
                    tool,
                    tools.map { it.name to it.name },
                    { tool = it },
                    placeholder = "Choose a tool",
                    fit = true,
                )
            }
            Input(given, { given = it }, label = "Arguments (JSON)", mono = true, lines = 3)
            if (sent == null) Text("The arguments are not a JSON object.", style = T.meta, color = C.dangerFg)
        }
    }
    if (asks) Missing("$tool needs approval, so a monitor cannot call it. Choose another tool.")
    Tell(
        if (server.isEmpty() || tool.isEmpty() || sent == null) null
        else every?.let { args("server" to server, "tool" to tool, "args" to sent, "every" to it) },
        fill,
        may && !asks,
    )
}

@Composable
internal fun WebhookForm(old: JsonObject?, url: String?, fill: (Filled) -> Unit, onShow: () -> Unit) {
    var auth by remember { mutableStateOf(old?.str("auth") ?: "hmac") }
    if (url != null) {
        FormPart("Address") {
            Row(
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(Space.s8),
            ) {
                Boxed(url, Modifier.weight(1f))
                CopyBtn("Copy", url, "Address copied")
            }
        }
        FormPart("Secret") {
            Row(
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(Space.s8),
            ) {
                Boxed("••••••••••••••••", Modifier.weight(1f))
                Btn("Show", onShow)
            }
        }
    } else DialogText("The address and its secret are shown once the trigger is added.")
    FormPart("Authentication") {
        Column(Modifier.fillMaxWidth(), verticalArrangement = Arrangement.spacedBy(Space.s8)) {
            ChoiceCard("Signature", "HMAC-SHA256 of the body in X-Clark-Signature", auth == "hmac") { auth = "hmac" }
            ChoiceCard("Token", "The secret itself in X-Clark-Token", auth == "token") { auth = "token" }
        }
    }
    Tell(args("auth" to auth), fill)
}

// --- location

private const val HOME = "" // Home among the places; no saved place has an empty name

@Composable
internal fun LocationForm(f: FormEnv, old: JsonObject?, fill: (Filled) -> Unit) {
    val places = f.devicesView?.rows("places").orEmpty()
    val home = f.devicesView?.obj("home")
    val wasHome = old?.str("field") == "at_home"
    var picked by remember { mutableStateOf(if (wasHome) HOME else old?.str("value")) }
    val place = picked ?: if (home != null) HOME else places.firstOrNull()?.str("name")
    var enter by remember {
        mutableStateOf(old == null || if (wasHome) old.flag("value") else old.str("on") == "enter")
    }
    val hours = remember { old?.let { strings(it, "between") }?.takeIf { it.size == 2 } }
    var limited by remember { mutableStateOf(hours != null) }
    var from by remember { mutableStateOf<String?>(hours?.first() ?: "07:00") }
    var to by remember { mutableStateOf<String?>(hours?.last() ?: "10:30") }
    var device by remember { mutableStateOf(old?.str("device")) }
    val offered =
        (if (home != null || place == HOME) listOf(HOME to "Home") else emptyList()) +
            (places.mapNotNull { it.str("name") } + listOfNotNull(place?.takeIf { it != HOME })).distinct().map {
                it to it
            }
    FormPart("Place", help = "Places are added on the Devices page.") {
        if (offered.isEmpty() && f.devicesView != null) Missing("No place is saved yet.")
        else ChoiceChips(offered, place) { picked = it }
    }
    val at = if (place == HOME) home else places.firstOrNull { it.str("name") == place }
    val lat = at?.num("lat")
    val lon = at?.num("lon")
    if (lat != null && lon != null)
        key(place) {
            val spot = Spotted(lat, lon)
            PlaceMap(
                openAt(spot, emptyList()),
                { spot },
                at.num("radius_m"),
                emptyList(),
                {},
                Modifier.fillMaxWidth().height(150.dp).clip(RoundedCornerShape(Radius.xl)),
            )
        }
    FormPart("Runs on") {
        ChoiceChips(listOf(true to "Arrival", false to "Departure"), enter) { enter = it }
    }
    if (place != HOME)
        FormPart("Time of day") {
            Column(verticalArrangement = Arrangement.spacedBy(Space.s8)) {
                ChoiceChips(listOf(false to "Any time", true to "Between"), limited) { limited = it }
                if (limited)
                    Row(
                        verticalAlignment = Alignment.CenterVertically,
                        horizontalArrangement = Arrangement.spacedBy(Space.s10),
                    ) {
                        ClockField("From", from) { from = it }
                        Text("and", style = rowText(), color = C.fg3)
                        ClockField("Until", to) { to = it }
                    }
            }
        }
    Fold("Advanced", open = device != null) { DevicePart(f, device, handheld = true) { device = it } }
    val window = limited && place != HOME
    Tell(
        when {
            place == null || (window && (from == null || to == null || from == to)) -> null
            place == HOME -> args("field" to "at_home", "value" to enter, "device" to device)
            else ->
                args(
                    "field" to "place",
                    "value" to place,
                    "on" to if (enter) "enter" else "leave",
                    "device" to device,
                    "between" to if (window) list(listOfNotNull(from, to)) else null,
                    "timezone" to old?.str("timezone").takeIf { window }, // absent: the server's own
                )
        },
        fill,
    )
}

/** One device, or any. */
@Composable
internal fun DevicePart(f: FormEnv, device: String?, handheld: Boolean = false, onPick: (String?) -> Unit) =
    FormPart("Device") {
        SelectField(
            device.orEmpty(),
            listOf("" to "Any device") +
                f.devices
                    .filter { !handheld || it.str("platform") in HANDHELD }
                    .map { it.str("id").orEmpty() }
                    .map { it to f.deviceNames.getValue(it) },
            { onPick(it.ifEmpty { null }) },
            fit = true,
        )
    }

/** The devices the owner carries (contracts.HANDHELD). */
internal val HANDHELD = listOf("android", "wear")
