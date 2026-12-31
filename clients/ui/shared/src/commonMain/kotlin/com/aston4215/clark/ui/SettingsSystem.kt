package com.aston4215.clark.ui

import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.horizontalScroll
import androidx.compose.foundation.interaction.MutableInteractionSource
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.RowScope
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.selection.toggleable
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.selection.SelectionContainer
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
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.input.pointer.PointerIcon
import androidx.compose.ui.input.pointer.pointerHoverIcon
import androidx.compose.ui.platform.LocalClipboardManager
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.text.AnnotatedString
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import java.time.ZoneId
import java.time.ZonedDateTime
import java.time.format.DateTimeFormatter
import kotlinx.serialization.json.JsonArray
import kotlinx.serialization.json.JsonNull
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.contentOrNull

// --- Calls and alerts

@Composable
internal fun CallsPage(client: UiClient, v: SettingValues) =
    PageFrame(SettingsPage.Calls, v.ops.problem) {
        val shell = LocalShell.current
        val alert = rememberOps(client)
        var choosing by remember { mutableStateOf(false) }
        Loaded(v.values, client, "settings", skeleton = { SettingRows(4, 3) }) { values ->
            Part("Important reports") {
                Step(I.bell, "Notification", "On every device", first = true) { Word("Right away") }
                Step(I.speak, "Voice report", "Where Clark may speak up. Anywhere else it calls") {
                    Word("after")
                    SpanControl(v, "notify.ladder_seconds", "Voice report after")
                }
                Step(I.callPhone, "Call", "Then it counts as missed") {
                    Word("rings for")
                    SpanControl(v, "call.ring_seconds", "Ring for")
                }
                Step(I.retry, "Repeated call", "Until you answer or decline") {
                    Word("after")
                    SpanControl(v, "call.retry_seconds", "Call again after")
                }
            }
            Part("Exceptions") {
                val quiet = values.obj("notify.quiet_hours")
                SettingRow(
                    "Quiet hours",
                    "No voice reports or calls about reports. Notifications and critical alerts still arrive",
                    first = true,
                ) {
                    Toggle(quiet != null, Modifier.semanticsLabel("Quiet hours")) { on ->
                        v.save("notify.quiet_hours", if (on) quietHours("23:00", "07:00") else JsonNull)
                    }
                }
                if (quiet != null) QuietHours(v, quiet.str("from").orEmpty(), quiet.str("to").orEmpty())
                SettingRow("During calendar events", "Clark calls instead of speaking up", under = true) {
                    Btn("Choose calendars", { choosing = true })
                }
                // The voice gate opens at home and at the places the owner opened (kernel/voice_gate.py).
                SettingRow("Places for voice reports", "Home and the places switched on in Devices", under = true) {
                    Btn("Open Devices", { shell.go(Page.Devices) })
                }
                SettingRow("Test alert", "A critical alert that sounds on every device now", under = true) {
                    Btn(
                        if (alert.busy) "Sending…" else "Send test alert",
                        { alert.run("alert.test", toast = "Test alert sent") },
                        enabled = !alert.busy,
                    )
                }
            }
            PageFold("Advanced") {
                NumberRow(
                    v,
                    "call.connect_seconds",
                    "Connection timeout of a call",
                    "sec",
                    "The call then counts as dropped and rings again",
                    first = true,
                    decimals = true,
                )
                NumberRow(
                    v,
                    "call.silence_seconds",
                    "Silence in a call",
                    "sec",
                    "Clark speaks after this long without a word",
                    decimals = true,
                )
            }
        }
        if (choosing) CalendarsDialog(client) { choosing = false }
    }

/** `notify.quiet_hours` as the setting holds it. */
internal fun quietHours(from: String, to: String): JsonObject = args("from" to from, "to" to to)

/** The two times of the quiet hours, one setting: saved when both are left. */
@Composable
private fun QuietHours(v: SettingValues, from: String, to: String) =
    SettingRow("From, to", "In the time zone set on Tasks", under = true) {
        SavedOnLeave(from to to, { (a, b), refused -> v.save("notify.quiet_hours", quietHours(a, b), refused) }) {
            _,
            m,
            change ->
            var start by remember { mutableStateOf<String?>(from) }
            var end by remember { mutableStateOf<String?>(to) }
            fun told() {
                val a = start
                val b = end
                change(if (a == null || b == null || a == b) null else a to b)
            }
            Row(
                m,
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(Space.s10),
            ) {
                ClockField("Quiet hours from", from) {
                    start = it
                    told()
                }
                Word("to")
                ClockField("Quiet hours to", to) {
                    end = it
                    told()
                }
            }
        }
    }

@Composable private fun Word(text: String) = Text(text, style = rowText(), color = C.fg3, maxLines = 1)

/** One step of the escalation: its icon in a ring, then a row as every setting has it. */
@Composable
private fun Step(
    icon: Glyph,
    label: String,
    help: String,
    first: Boolean = false,
    control: @Composable RowScope.() -> Unit,
) =
    Row(
        Modifier.fillMaxWidth().hairline(!first),
        verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.spacedBy(Space.s14),
    ) {
        Box(Modifier.size(28.dp).border(1.dp, C.tint4, CircleShape), contentAlignment = Alignment.Center) {
            Icon(icon, 14.dp, C.fg3)
        }
        Box(Modifier.weight(1f)) { SettingRow(label, help, first = true, under = true, control = control) }
    }

/** The calendars whose events keep Clark from speaking up (`notify.busy_calendars`). */
@Composable
private fun CalendarsDialog(client: UiClient, onDismiss: () -> Unit) {
    val ops = rememberOps(client)
    var list by remember { mutableStateOf<List<JsonObject>?>(null) }
    var failed by remember { mutableStateOf<List<String>>(emptyList()) } // why, for each account that was not read
    var chosen by remember { mutableStateOf<Set<Int>>(emptySet()) }
    fun load() =
        ops.run("calendar.list") { d ->
            val rows = d.rows("calendars")
            chosen = rows.indices.filter { rows[it].flag("on") }.toSet()
            failed =
                strings(d, "signed_out").map { "Sign in to $it again on Connections to see its calendars." } +
                    strings(d, "failed").map { "The calendars of $it could not be read." }
            list = rows
        }
    LaunchedEffect(Unit) { load() }
    val rows = list
    Dialog(
        "Calendars for events",
        onDismiss,
        420.dp,
        buttons = {
            Btn("Cancel", onDismiss)
            Btn(
                "Save",
                {
                    val picked =
                        rows
                            .orEmpty()
                            .filterIndexed { i, _ -> i in chosen }
                            .map { args("account" to it.str("account"), "calendar" to it.str("calendar")) }
                    ops.run(
                        "settings.set",
                        args("key" to "notify.busy_calendars", "value" to JsonArray(picked)),
                        toast = "Saved",
                    ) {
                        onDismiss()
                    }
                },
                kind = Kind.Primary,
                enabled = !rows.isNullOrEmpty() && !ops.busy,
            )
        },
    ) {
        DialogText(
            "While an event on these calendars is in progress, an important report rings as a call instead of being spoken."
        )
        if (rows == null && ops.problem != null && !ops.busy)
            return@Dialog LoadProblem("The calendars", ops.problem.orEmpty()) { load() }
        if (rows == null) return@Dialog Column(Modifier.fillMaxWidth()) { rememberBones().Rows(3, 40.dp, sub = false) }
        if (rows.isEmpty() && failed.isEmpty())
            DialogText("No Google account is connected. Connect one on Connections.")
        Column {
            rows.forEachIndexed { i, c ->
                CheckRow(c.str("name").orEmpty(), c.str("account").orEmpty(), i in chosen, i == 0) {
                    chosen = if (it) chosen + i else chosen - i
                }
            }
        }
        if (rows.isNotEmpty() && chosen.isEmpty()) DialogText("With none chosen, Clark uses your main calendar.")
        for (why in failed) NoteLine(why)
        ProblemLine(ops.problem)
    }
}

@Composable
private fun CheckRow(name: String, sub: String, on: Boolean, first: Boolean, onChange: (Boolean) -> Unit) {
    val source = remember { MutableInteractionSource() }
    val box = RoundedCornerShape(Radius.sm)
    Row(
        Modifier.fillMaxWidth()
            .hairline(!first)
            .toggleable(on, source, null, role = Role.Checkbox, onValueChange = onChange)
            .pointerHoverIcon(PointerIcon.Hand)
            .heightIn(min = if (isPhone()) 48.dp else 40.dp),
        verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.spacedBy(Space.s12),
    ) {
        Box(
            Modifier.size(20.dp)
                .focusRing(source, RoundedCornerShape(Radius.md))
                .padding(Space.s2)
                .background(fade(if (on) C.fg else C.field), box)
                .border(1.dp, fade(if (on) C.fg else C.tint5), box),
            contentAlignment = Alignment.Center,
        ) {
            if (on) Icon(I.check, 12.dp, C.black)
        }
        Text(
            name,
            style = rowText(),
            color = C.fg,
            maxLines = 1,
            overflow = TextOverflow.Ellipsis,
            modifier = Modifier.weight(1f),
        )
        Text(sub, style = T.meta, color = C.fg3, maxLines = 1, overflow = TextOverflow.Ellipsis)
    }
}

// --- Memory

/** A context size (E-77): the five numbers of `memory.bundle` under one name; Standard is what Clark installs with. */
internal enum class ContextSize(val label: String, val bundle: Map<String, Int>) {
    Compact("Compact", bundleOf(3, 15, 20, 10, 5)),
    Standard("Standard", bundleOf(7, 30, 40, 20, 10)),
    Extended("Extended", bundleOf(14, 60, 80, 40, 20)),
}

private fun bundleOf(days: Int, episodes: Int, facts: Int, entities: Int, contradictions: Int) =
    mapOf(
        "days" to days,
        "episodes" to episodes,
        "facts" to facts,
        "entities" to entities,
        "contradictions" to contradictions,
    )

/** The size whose five numbers [bundle] holds; null: the owner's own numbers. */
internal fun contextSize(bundle: JsonObject?): ContextSize? =
    ContextSize.entries.firstOrNull { size -> size.bundle.all { (k, n) -> bundle?.int(k) == n } }

/** What a session starts with, in words. */
internal fun bundleWords(bundle: Map<String, Int>): String =
    "Up to ${bundle["episodes"]} episodes of the last ${plural(bundle["days"] ?: 0, "day")}, ${bundle["facts"]} facts, " +
        "${bundle["entities"]} entities"

@Composable
internal fun MemoryPage(client: UiClient, v: SettingValues) =
    PageFrame(SettingsPage.Memory, v.ops.problem) {
        val catalog = watched(client, "catalog") { it }
        Loaded(v.values, client, "settings", skeleton = { SettingRows(3, 1) }) { values ->
            val model = values.obj("memory.model")
            val name = model?.let { "${it.str("provider")}/${it.str("model")}" }.orEmpty()
            val bundle = values.obj("memory.bundle")
            val size = contextSize(bundle)
            Part("Context size", "What each session starts with") {
                Column(Modifier.padding(top = Space.s8), verticalArrangement = Arrangement.spacedBy(Space.s8)) {
                    for (s in ContextSize.entries) ChoiceCard(
                        s.label,
                        bundleWords(s.bundle),
                        s == size,
                        tail = if (s == ContextSize.Standard) ({ Tag("Recommended") }) else null,
                    ) {
                        if (s != size) v.saveBundle(JsonObject(s.bundle.mapValues { JsonPrimitive(it.value) }))
                    }
                    if (size == null && bundle != null)
                        ChoiceCard(
                            "Custom",
                            bundleWords(bundle.keys.associateWith { bundle.int(it) }),
                            true,
                            tail = { Tag("Set under Advanced") },
                        ) {}
                    Text(
                        "A larger context recalls more and uses more input tokens in every session.",
                        style = T.meta,
                        color = C.fg3,
                    )
                }
            }
            Part("Learning") {
                SettingRow(
                    "Extraction model",
                    "Finds facts, people and relations in new text",
                    first = true,
                    under = true,
                ) {
                    PickOrType(
                        "Extraction model",
                        name,
                        listOf("" to "Same as Clark") + modelChoices(catalog) + (name to listedName(catalog, name)),
                        "Other model…",
                        "provider/model",
                    ) { text, refused ->
                        val pair = modelPair(text)
                        if (text.isNotEmpty() && pair == null) {
                            Toast.show("Not saved · write it as provider/model", bad = true)
                            refused()
                        } else v.save("memory.model", pair ?: JsonNull, refused)
                    }
                }
                ListsNotRead(catalog, v.ops)
            }
            PageFold("Advanced") {
                val rows =
                    listOf(
                        "days" to "Episodes from the last",
                        "episodes" to "Episodes in context",
                        "facts" to "Facts in context",
                        "entities" to "Entities in context",
                        "contradictions" to "Contradictions in context",
                    )
                rows.forEachIndexed { i, (part, label) ->
                    NumberRow(
                        v,
                        "memory.bundle",
                        label,
                        if (part == "days") "days" else "at most",
                        first = i == 0,
                        min = if (part == "days") 1 else 0,
                        part = part,
                        onSave = { n, refused -> v.saveBundle(part, n, refused) },
                    )
                }
                NumberRow(
                    v,
                    "mem.rate_per_minute",
                    "Request limit for connected apps",
                    "per min",
                    "Memory requests each app may make",
                )
            }
        }
    }

// --- Tasks

/** The zones the picker shows before anything is searched. */
internal val ZONES =
    listOf(
        "Asia/Seoul",
        "Asia/Tokyo",
        "Europe/London",
        "Europe/Berlin",
        "America/New_York",
        "America/Los_Angeles",
        "UTC",
    )

/** "New York" for "America/New_York". */
internal fun cityOf(zone: String): String = zone.substringAfterLast('/').replace('_', ' ')

/** The IANA zones whose city or region has every word of [query]; the usual ones while nothing is typed. */
internal fun findZones(query: String): List<String> {
    val words = query.lowercase().split(' ', '/', '_').filter(String::isNotEmpty)
    if (words.isEmpty()) return ZONES
    return ZoneId.getAvailableZoneIds()
        .filter { z -> ('/' in z && OLD_ZONES.none(z::startsWith)) || z == "UTC" }
        .filter { z -> z.lowercase().replace('_', ' ').let { name -> words.all(name::contains) } }
        .sortedWith(compareBy({ !cityOf(it).lowercase().startsWith(words.first()) }, ::cityOf))
}

// other names of the same zones, by country or offset
private val OLD_ZONES = listOf("Etc/", "SystemV/", "US/", "Canada/", "Brazil/", "Mexico/", "Chile/")

/** The time now in [zone]; null for a zone this device does not know. */
private fun timeIn(zone: String): String? = runCatching {
    ZonedDateTime.now(ZoneId.of(zone)).format(DateTimeFormatter.ofPattern("HH:mm"))
}
    .getOrNull()

@Composable
internal fun TasksPage(client: UiClient, v: SettingValues) =
    PageFrame(SettingsPage.Tasks, v.ops.problem) {
        var searching by remember { mutableStateOf(false) }
        Loaded(v.values, client, "settings", skeleton = { SettingRows(2, 1) }) {
            val limit = v.text("tasks.report_after_restarts")?.toIntOrNull() ?: 0
            Part("When a task stalls", "Clark restarts it in either case") {
                Column(Modifier.padding(top = Space.s8), verticalArrangement = Arrangement.spacedBy(Space.s8)) {
                    fun reportAfter(n: Int) {
                        if (n != limit) v.save("tasks.report_after_restarts", JsonPrimitive(n))
                    }
                    ChoiceCard(
                        "Restart, and report a task that keeps stalling",
                        "Clark is told once the restart limit is reached and decides what to do",
                        limit > 1,
                        tail = { Tag("Recommended") },
                    ) {
                        if (limit <= 1) reportAfter(3)
                    }
                    ChoiceCard(
                        "Report at the first restart",
                        "Clark is told each time a task first stalls",
                        limit == 1,
                    ) {
                        reportAfter(1)
                    }
                }
                if (limit > 1) {
                    Spacer(Modifier.height(Space.s8))
                    NumberRow(
                        v,
                        "tasks.report_after_restarts",
                        "Restart limit",
                        "restarts",
                        "Restarts before Clark is told. The task is still retried",
                        first = true,
                    )
                }
            }
            Part("Time zone") {
                val zone = v.text("schedules.default_timezone").orEmpty()
                ticking(20_000)
                SettingRow(
                    cityOf(zone),
                    listOfNotNull(zone, timeIn(zone)?.let { "$it now" }).joinToString(" · "),
                    first = true,
                ) {
                    Btn("Change city", { searching = true })
                }
                Text(
                    "Used for schedules without a time zone of their own, for quiet hours and for the days on Home.",
                    style = T.meta,
                    color = C.fg3,
                )
            }
            PageFold("Advanced") {
                NumberRow(
                    v,
                    "tasks.stall_seconds",
                    "Stall timeout",
                    "sec",
                    "A task without a heartbeat for this long is restarted. Under 120 sec, slow but healthy work may be too",
                    first = true,
                )
                NumberRow(
                    v,
                    "agents.loop_report_after",
                    "Report a long exchange after",
                    "messages",
                    "Agents that keep messaging each other",
                )
                SettingRow("Webhook URL", "The public address other services call", under = true) {
                    SavedField(
                        "Webhook URL",
                        v.text("hooks.public_url"),
                        if (isPhone()) Modifier.weight(1f) else Modifier.width(260.dp),
                        placeholder = "https://example.com/hooks",
                    ) { text, refused ->
                        v.save("hooks.public_url", JsonPrimitive(text.trimEnd('/')), refused)
                    }
                }
            }
        }
        if (searching)
            CityDialog(v.text("schedules.default_timezone").orEmpty(), { searching = false }) {
                searching = false
                v.save("schedules.default_timezone", JsonPrimitive(it))
            }
    }

/** A time zone, picked by its city from the IANA zones. */
@Composable
internal fun CityDialog(chosen: String, onDismiss: () -> Unit, onPick: (String) -> Unit) {
    var query by remember { mutableStateOf("") }
    val found = remember(query) { findZones(query) }
    Dialog("Time zone", onDismiss, 420.dp, buttons = { Btn("Cancel", onDismiss) }) {
        SearchField(
            query,
            { query = it },
            "Search a city or region",
            Modifier.fillMaxWidth(),
            onSearch = { found.firstOrNull()?.let(onPick) },
        )
        Column(Modifier.fillMaxWidth().height(300.dp).verticalScroll(rememberScrollState())) {
            if (found.isEmpty())
                Text(
                    "No time zone has that name. Search the largest city nearby.",
                    style = T.bodySm,
                    color = C.fg3,
                    modifier = Modifier.padding(vertical = Space.s10),
                )
            found.take(40).forEachIndexed { i, zone ->
                Row(
                    Modifier.fillMaxWidth()
                        .hairline(i > 0)
                        .pressRow({ onPick(zone) })
                        .heightIn(min = if (isPhone()) 52.dp else 42.dp),
                    verticalAlignment = Alignment.CenterVertically,
                    horizontalArrangement = Arrangement.spacedBy(Space.s12),
                ) {
                    Column(Modifier.weight(1f)) {
                        Text(cityOf(zone), style = rowText(), color = C.fg)
                        Text(zone, style = T.meta, color = C.fg3)
                    }
                    timeIn(zone)?.let { Text(it, style = rowText().num, color = C.fg3) }
                    Box(Modifier.size(14.dp)) { if (zone == chosen) Icon(I.check, 14.dp, C.fg) }
                }
            }
        }
    }
}

// --- History

/** The History chips: a name and the audit actions it shows, by how they begin. */
internal val HISTORY =
    listOf(
        "All" to emptyList(),
        "Approvals" to listOf("approval."),
        "Devices" to listOf("device."),
        "Accounts" to
            listOf("key.", "cred.", "credential.", "backup.export_key", "backup.import_key", "trigger.secret"),
        "System" to
            listOf("setting.", "alert.", "backup.", "estop.", "mcp.", "mem.", "agent.", "group.", "route.", "trigger."),
    )

private val ACTIONS =
    mapOf(
        "approval.request" to "Requested an approval",
        "approval.approved" to "Approved an action",
        "approval.denied" to "Declined an action",
        "approval.executing" to "Started an approved action",
        "approval.executed" to "Ran an approved action",
        "approval.failed" to "An approved action failed",
        "approval.outcome_unknown" to "The result of an action is unknown",
        "approval.voice_refused" to "Refused a spoken approval",
        "device.session.start" to "Started a device session",
        "device.session.end" to "Ended a device session",
        "device.rm" to "Removed a device",
        "health.clear" to "Deleted all health data",
        "device.hold" to "Took control of a device back",
        "device.look" to "Looked at a screen",
        "device.open_link" to "Opened a link",
        "device.takeover" to "Took control of a device",
        "credential.use" to "Used a credential",
        "cred.add" to "Added a credential",
        "cred.edit" to "Changed a credential",
        "cred.rm" to "Removed a credential",
        "key.add" to "Added a key",
        "key.move" to "Reordered keys",
        "key.budget" to "Changed a key's budget",
        "key.replace" to "Replaced a key",
        "key.rm" to "Removed a key",
        "trigger.add" to "Added a trigger",
        "trigger.rm" to "Removed a trigger",
        "trigger.secret" to "Read a trigger's secret",
        "agent.add" to "Added an Agent",
        "agent.edit" to "Changed an Agent",
        "agent.rm" to "Removed an Agent",
        "group.add" to "Added a group",
        "group.edit" to "Changed a group",
        "group.rm" to "Removed a group",
        "route.add" to "Added a route",
        "route.rm" to "Removed a route",
        "mcp.add" to "Added an MCP server",
        "mcp.edit" to "Changed an MCP server",
        "mcp.rm" to "Removed an MCP server",
        "mem.grant" to "Granted an app memory access",
        "mem.revoke" to "Revoked memory access of an app",
        "mem.client_rights" to "Changed memory rights of an app",
        "mem.call" to "An app used memory",
        "memory.rm" to "Removed a memory",
        "memory.confirm" to "Confirmed a memory",
        "memory.resolve" to "Resolved a contradiction",
        "memory.retry" to "Retried a memory extraction",
        "memory.dismiss" to "Dismissed a suggestion",
        "memory.outdated" to "Marked a memory out of date",
        "entity.edit" to "Changed an entity",
        "entity.rm" to "Removed an entity",
        "relation.add" to "Added a relation",
        "relation.rm" to "Removed a relation",
        "document.rm" to "Removed a document",
        "ingest.add" to "Added a watched folder",
        "ingest.rm" to "Removed a watched folder",
        "ingest.rescan" to "Rescanned a watched folder",
        "task.cancel" to "Cancelled a task",
        "task.note" to "Added a note to a task",
        "event.retry" to "Retried an event",
        "event.drop" to "Dropped an event",
        "setting.set" to "Changed a setting",
        "estop.set" to "Pressed the emergency stop",
        "estop.clear" to "Resumed Clark after an emergency stop",
        "alert.test" to "Sent a test alert",
        "tool.call" to "Used a tool",
        "web.fetch" to "Read a web page",
        "web.search" to "Searched the web",
        "file.delete" to "Deleted a file",
        "monitor.call" to "Checked a monitor",
        "backup.run" to "Made a backup",
        "backup.restore" to "Restored a backup",
        "backup.restore.start" to "Started a restore",
        "backup.import_key" to "Imported a recovery key",
        "backup.export_key" to "Exported the recovery key",
    )

/** An audit action in words; one this app does not know, as it is. */
fun auditAction(action: String, result: String? = null): String =
    when {
        action == "backup.run" && result == "failed" -> "A backup failed"
        action == "backup.restore" && result == "failed" -> "A restore failed"
        action == "backup.restore" && result == "refused" -> "Refused a restore"
        else -> ACTIONS[action] ?: action
    }

/** What only the owner does; the row does not say it was the owner, so it names nobody instead of Clark. */
private val OWNERS =
    listOf(
        "key.",
        "trigger.",
        "agent.",
        "group.",
        "route.",
        "mcp.",
        "cred.",
        "setting.",
        "estop.",
        "alert.",
        "event.",
        "ingest.",
        "entity.",
        "relation.",
        "memory.",
        "document.",
        "task.",
        "mem.client_rights",
        "mem.grant",
        "mem.revoke",
        "device.rm",
        "device.hold",
        "backup.restore",
        "backup.import_key",
        "backup.export_key",
    )

/** Who an audit row is from: the device's name, else the part of Clark that wrote it. */
fun auditWho(row: JsonObject, devices: JsonObject?): String {
    row.obj("details")
        ?.str("device")
        ?.let { devices?.str(it) }
        ?.let {
            return it
        }
    val actor = row.str("actor").orEmpty()
    return when {
        actor == "system" -> if (OWNERS.any(row.str("action").orEmpty()::startsWith)) "" else "Clark"
        actor == "owner" -> "Setup"
        else -> actor.removePrefix("agent:")
    }
}

/** The settings of these pages by the name their row has, for the History. */
private val SETTING_NAMES =
    mapOf(
        "tasks.stall_seconds" to "Stall timeout",
        "tasks.report_after_restarts" to "Restart limit",
        "agents.loop_report_after" to "Report a long exchange after",
        "backup.at" to "Backup time",
        "backup.keep" to "Backups to keep",
        "memory.bundle" to "Context size",
        "memory.model" to "Extraction model",
        "mem.rate_per_minute" to "Request limit for connected apps",
        "notify.ladder_seconds" to "Voice report after",
        "notify.busy_calendars" to "Calendars for events",
        "notify.quiet_hours" to "Quiet hours",
        "home.setup_hidden" to "Setup list hidden",
        "call.ring_seconds" to "Ring for",
        "call.retry_seconds" to "Call again after",
        "call.silence_seconds" to "Silence in a call",
        "call.connect_seconds" to "Connection timeout of a call",
        "web.search_model" to "Model that searches the web",
        "schedules.default_timezone" to "Time zone",
        "hooks.public_url" to "Webhook URL",
    )

/** What an audit row is about, in the words its page uses. */
fun auditWhat(row: JsonObject, devices: JsonObject? = null): String {
    val target = row.str("target").orEmpty()
    val d = row.obj("details") ?: EMPTY
    val action = row.str("action").orEmpty()
    val parts =
        when {
            action.startsWith("key.") -> listOf(providerName(d.str("provider")), d.str("label"))
            action == "setting.set" ->
                listOf(SETTING_NAMES[target] ?: target, (d["new"] as? JsonPrimitive)?.contentOrNull)
            action.startsWith("approval.") -> listOf(d.str("agent"), d.str("tool") ?: d.str("reason"))
            action.startsWith("device.session") -> listOf(devices?.str(d.str("device_id").orEmpty()), d.str("outcome"))
            action.startsWith("device.") -> listOf(devices?.str(target), d.str("agent"), d.str("host"))
            action == "mem.call" -> listOf(d.str("name"), d.str("outcome")?.takeIf { it != "ok" })
            action.startsWith("backup.") -> listOf(target.removeSuffix(".dump.enc"), d.str("error"))
            action == "tool.call" -> listOf(target, d.str("agent"))
            action.startsWith("trigger.") -> emptyList() // its target is a bare id
            else -> listOf(target)
        }
    return parts.filterNot { it.isNullOrBlank() }.joinToString(" · ")
}

/** An audit row as one sentence: what was done, and to what. */
internal fun auditSentence(row: JsonObject, devices: JsonObject?): String {
    val action = auditAction(row.str("action").orEmpty(), row.obj("details")?.str("result"))
    val what = auditWhat(row, devices)
    return if (what.isEmpty()) action else "$action: $what"
}

/** Where or by whom it was done: "On Pixel 9", "By research"; null when the row does not say. */
internal fun auditBy(row: JsonObject, devices: JsonObject?): String? {
    val who =
        auditWho(row, devices).ifEmpty {
            return null
        }
    return if (row.obj("details")?.str("device")?.let { devices?.str(it) } != null) "On $who" else "By $who"
}

/** Whether a loaded row has [query] in its sentence, in who did it, or in its raw action. */
internal fun auditHas(row: JsonObject, devices: JsonObject?, query: String): Boolean =
    listOf(auditSentence(row, devices), auditBy(row, devices).orEmpty(), row.str("action").orEmpty()).any {
        it.contains(query.trim(), ignoreCase = true)
    }

@Composable
internal fun HistoryPage(client: UiClient) {
    val ops = rememberOps(client)
    var kind by remember { mutableStateOf(0) }
    var rows by remember { mutableStateOf<List<JsonObject>?>(null) }
    var devices by remember { mutableStateOf(EMPTY) }
    var more by remember { mutableStateOf(false) }
    var query by remember { mutableStateOf("") }
    val phone = isPhone()
    fun load(older: Boolean) {
        if (older && ops.busy) return // a second click on Show older would append the same page twice
        val of = kind
        val before = if (older) rows?.lastOrNull()?.long("id") else null
        ops.run(
            "audit.page",
            args("before" to before, "action" to JsonArray(HISTORY[of].second.map(::JsonPrimitive))),
        ) { d ->
            if (of != kind) return@run // another chip was chosen meanwhile
            rows = (if (older) rows.orEmpty() else emptyList()) + d.rows("rows")
            devices = JsonObject(devices + (d.obj("devices") ?: EMPTY))
            more = d.flag("more")
        }
    }
    val on = connected(client)
    LaunchedEffect(on, kind) { if (on) load(false) } // again after a reconnect: a read made while away failed
    PageFrame(SettingsPage.History, ops.problem.takeIf { rows != null }) {
        SearchField(query, { query = it }, "Search the entries below", Modifier.fillMaxWidth())
        Row(
            Modifier.then(if (phone) Modifier.horizontalScroll(rememberScrollState()) else Modifier),
            horizontalArrangement = Arrangement.spacedBy(Space.s2),
        ) {
            HISTORY.forEachIndexed { i, (label, _) ->
                SegItem(label, i == kind) {
                    if (i != kind) {
                        rows = null
                        more = false
                        kind = i
                    }
                }
            }
        }
        val shown = rows
        if (shown == null) {
            val problem = ops.problem.takeIf { !ops.busy }
            if (problem != null) LoadProblem("The history", problem) { load(false) }
            else if (phone)
                Column(Modifier.fillMaxWidth().glass().padding(Space.s16, Space.s14)) { rememberBones().HistoryRows() }
            else Column { rememberBones().HistoryRows() }
            return@PageFrame
        }
        val found = shown.filter { auditHas(it, devices, query) }
        if (shown.isEmpty()) EmptyState(I.clock, "No entries yet", "Changes, approvals and actions appear here.")
        else if (found.isEmpty())
            EmptyState(I.search, "No entry matches", "Searched the ${shown.size} entries loaded so far.")
        for ((day, list) in found.groupBy { dayLabel(it.str("at").orEmpty()) }) Part(day) {
            list.forEachIndexed { i, r -> key(r.long("id")) { HistoryRow(r, devices, i == 0) } }
        }
        if (more) Row { Btn(if (ops.busy) "Loading…" else "Load older entries", { load(true) }, enabled = !ops.busy) }
    }
}

/** One entry as a sentence; a press unfolds the raw row under it. */
@Composable
private fun HistoryRow(r: JsonObject, devices: JsonObject, first: Boolean) {
    var open by remember { mutableStateOf(false) }
    Column(Modifier.fillMaxWidth().hairline(!first)) {
        Row(
            Modifier.fillMaxWidth()
                .pressRow({ open = !open })
                .heightIn(min = if (isPhone()) 56.dp else 46.dp)
                .padding(vertical = Space.s6),
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(Space.s16),
        ) {
            Column(Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(1.dp)) {
                Text(
                    auditSentence(r, devices),
                    style = rowText(),
                    color = C.fg,
                    maxLines = if (isPhone()) 2 else 1,
                    overflow = TextOverflow.Ellipsis,
                )
                auditBy(r, devices)?.let {
                    Text(it, style = T.meta, color = C.fg3, maxLines = 1, overflow = TextOverflow.Ellipsis)
                }
            }
            Text(clockTime(r.str("at").orEmpty()), style = T.meta.num, color = C.fg3)
        }
        if (open)
            SelectionContainer(Modifier.padding(bottom = Space.s10)) {
                Text(
                    listOfNotNull(
                            r.str("action"),
                            r.str("target")?.takeIf(String::isNotEmpty),
                            r.obj("details")?.takeIf { it.isNotEmpty() }?.toString(),
                        )
                        .joinToString("\n"),
                    style = T.mono,
                    color = C.fg3,
                )
            }
    }
}

// --- Backup

/** When a backup was made; its file's name when it cannot be read. */
internal fun whenMade(f: JsonObject): String = f.str("created_at")?.let(::dayAndTime) ?: f.str("name").orEmpty()

/**
 * The restore test's result in words; [made]: when the tested backup was made. A backup from before Clark kept row
 * counts only shows that it loads.
 */
fun drillWords(d: JsonObject, made: String): String {
    val missing = strings(d, "differs")
    return when {
        missing.isNotEmpty() -> "The backup of $made lacks rows in ${missing.joinToString()}"
        d.flag("counted") -> "The backup of $made passed"
        else -> "The backup of $made loads. It is too old to say how many rows it should have"
    }
}

/**
 * What a restore does, row by row, as `backup/restore.py` does it: the archive holds the whole database and the
 * keyring's entries (`backup/dump.py`).
 */
internal fun restoreRows(file: JsonObject, mode: String?): List<Triple<Glyph, String, String>> =
    listOfNotNull(
        Triple(
            I.retry,
            "Replaced",
            "The whole database and the saved keys, passwords and tokens go back to this backup",
        ),
        Triple(I.warning, "Lost", "Everything Clark stored since ${atWhen(file.str("created_at").orEmpty())}"),
        Triple(I.lock, "Kept", "Saved keys the backup does not contain, and the sign-in of the Main PC"),
        Triple(I.clock, "Downtime", "Clark pauses until the restore ends. This app reconnects by itself"),
        Triple(I.settings, "Afterwards", "Run setup to apply database updates newer than the backup").takeIf {
            mode == "hosted"
        },
    )

/** How the last restore ended: a title and, for one that did not end well, why; null when there was none. */
fun lastRestore(r: JsonObject?): Pair<String, String?>? = r?.let {
    val at = dayAndTime(it.str("at").orEmpty())
    when (it.str("result")) {
        "ok" -> "Last restore · $at" to null
        "started" -> "Restore started · $at" to "It has not said how it ended"
        "refused" -> "Restore refused · $at" to it.str("error")
        else -> "Restore failed · $at" to it.str("error")
    }
}

@Composable
internal fun BackupPage(client: UiClient, v: SettingValues) {
    val ops = rememberOps(client)
    val view = watched(client, "backup") { it }
    val files = view?.rows("backups")
    var doing by remember { mutableStateOf<String?>(null) } // the last op asked for: its button says so while ops.busy
    var drill by remember { mutableStateOf<JsonObject?>(null) }
    var restoring by remember { mutableStateOf<JsonObject?>(null) }
    var key by remember { mutableStateOf<String?>(null) }
    var importing by remember { mutableStateOf(false) }
    val phone = isPhone()
    fun busyWith(op: String) = ops.busy && doing == op
    fun act(op: String, args: JsonObject = EMPTY, toast: String? = null, then: (JsonObject) -> Unit = {}) {
        if (ops.busy) return
        doing = op
        ops.run(op, args, toast, then = then)
    }
    LaunchedEffect(restoring, importing) {
        ops.problem = null
    } // a dialog opens, or closes, without the last one's refusal
    // else the dialog shows it
    PageFrame(
        SettingsPage.Backup,
        (ops.problem.takeIf { restoring == null && !importing }) ?: v.ops.problem,
        { m ->
            Btn(
                if (busyWith("backup.now")) "Backing up…" else "Back up now",
                { act("backup.now", toast = "Backed up") },
                m,
                Kind.Primary,
                enabled = !ops.busy,
            )
        },
    ) {
        Loaded(v.values, client, "settings", skeleton = { SettingRows(2) }) {
            files?.firstOrNull()?.let { LastBackup(it) }
            Part("Schedule") {
                SettingRow("Daily backup at", "By the clock of the Main PC", first = true) {
                    SavedOnLeave(
                        v.text("backup.at"),
                        { text, refused -> v.save("backup.at", JsonPrimitive(text), refused) },
                    ) { at, m, change ->
                        ClockField("Backup time", at, m, change)
                    }
                }
                NumberRow(
                    v,
                    "backup.keep",
                    "Backups to keep",
                    "backups",
                    "The oldest is deleted when a new one is made",
                )
            }
        }
        if (view != null)
            RecoveryKey(view.flag("has_key"), view.flag("key_exported"), !ops.busy) {
                doing = "backup.export_key"
                ops.sealed("backup.export_key", args("id" to "backup")) { key = it }
            }
        Part("Backups") {
            val shown =
                files ?: return@Part Loaded(files, client, "backup", "The backups", skeleton = { BackupRows() }) {}
            view.obj("last_restore")?.let { r ->
                lastRestore(r)?.let { (title, why) -> RestoreEnd(title, why, r.str("result")) }
            }
            if (shown.isEmpty())
                EmptyState(I.archive, "No backups yet", "The first one is made at the time set above, or now.")
            shown.forEachIndexed { i, f ->
                val bad = if (f.flag("unreadable") || f.str("failed_check") != null) "Damaged" else null
                Row(
                    Modifier.fillMaxWidth()
                        .hairline(i > 0 || view.obj("last_restore") != null)
                        .heightIn(min = if (phone) 54.dp else 44.dp),
                    verticalAlignment = Alignment.CenterVertically,
                    horizontalArrangement = Arrangement.spacedBy(Space.s16),
                ) {
                    Column(
                        Modifier.weight(1f).padding(vertical = Space.s6),
                        verticalArrangement = Arrangement.spacedBy(Space.s2),
                    ) {
                        Text(
                            whenMade(f),
                            style = rowText().num,
                            color = C.fg,
                            maxLines = 1,
                            overflow = TextOverflow.Ellipsis,
                        )
                        f.str("failed_check")?.let {
                            Text(it, style = T.meta, color = C.fg3, maxLines = 2, overflow = TextOverflow.Ellipsis)
                        }
                    }
                    Text(size(f.long("bytes") ?: 0), style = rowText().num, color = C.fg3)
                    if (bad != null) StateTag(bad, C.danger, C.danger)
                    else Btn("Restore", { restoring = f }, enabled = !ops.busy)
                }
            }
        }
        PageFold("Advanced") {
            SettingRow("Import a recovery key", "To restore backups made with another key", first = true) {
                Btn("Import key", { importing = true }, enabled = !ops.busy)
            }
            val last = drill?.let { d ->
                val name = d.str("name").orEmpty()
                drillWords(d, files?.firstOrNull { it.str("name") == name }?.str("created_at")?.let(::atWhen) ?: name)
            }
            if (view?.str("mode") == "hosted")
                SettingRow("Test a restore", "Available only for a database on the Main PC. This one is hosted") {}
            else
                SettingRow(
                    "Test a restore",
                    last ?: "Loads the newest backup into a separate database and compares the row counts",
                ) {
                    Btn(
                        if (busyWith("backup.drill")) "Testing…" else "Run test",
                        {
                            act("backup.drill") { drill = it }
                        },
                        enabled = !ops.busy,
                    )
                }
        }
    }
    restoring?.let { f ->
        // The dialog stays up, its button saying so, until Clark answers; a refusal shows in it.
        RestoreDialog(f, view?.str("mode"), { restoring = null }, busyWith("backup.restore"), ops.problem) { first ->
            act("backup.restore", args("name" to f.str("name"), "backup_first" to first)) {
                restoring = null
                Toast.show("Restore started. Clark pauses now and this app reconnects by itself.")
            }
        }
    }
    key?.let { text ->
        val clipboard = LocalClipboardManager.current
        Dialog(
            "Recovery key",
            { key = null },
            buttons = {
                Btn("Copy key", { clipboard.setText(AnnotatedString(text)) }, icon = I.copy)
                Btn("Close", { key = null }, kind = Kind.Primary)
            },
        ) {
            LocalPrivate.current() // inside the dialog: on Android it is a window of its own
            DialogText("Store this copy off the Main PC. Anyone with the key and a backup can read the backup.")
            Box(
                Modifier.fillMaxWidth()
                    .background(C.field, RoundedCornerShape(Radius.x2))
                    .border(1.dp, C.tint3, RoundedCornerShape(Radius.x2))
                    .padding(Space.s14)
            ) {
                SelectionContainer { Text(text, style = T.mono, color = C.fg) }
            }
        }
    }
    if (importing) {
        var text by remember { mutableStateOf("") }
        val replaces = view?.flag("has_key") == true
        val doImport = {
            if (text.isNotBlank() && !ops.busy)
                ops.secret(text)?.let { s ->
                    act("backup.import_key", args("key" to s, "replace" to replaces), toast = "Recovery key stored") {
                        importing = false
                    }
                }
        }
        Dialog(
            "Import a recovery key",
            { importing = false },
            520.dp,
            buttons = {
                Btn("Cancel", { importing = false })
                Btn(
                    if (busyWith("backup.import_key")) "Importing…" else if (replaces) "Replace key" else "Import",
                    { doImport() },
                    kind = if (replaces) Kind.Danger else Kind.Primary,
                    enabled = text.isNotBlank() && !ops.busy,
                )
            },
        ) {
            if (replaces)
                DialogText(
                    "This replaces the current recovery key. Backups made with the current key can then only be restored with " +
                        "a copy of it: export it first."
                )
            Secret("Recovery key", text, { doImport() }) { text = it }
            SealedNote(
                "Sealed on this device and stored in the Main PC's keyring. Backups made with it can then be restored."
            )
            ProblemLine(ops.problem)
        }
    }
}

/** The newest backup, at the top of its page: when it was made and whether it can be restored. */
@Composable
private fun LastBackup(f: JsonObject) {
    val bad = f.flag("unreadable") || f.str("failed_check") != null
    Bordered(if (bad) C.danger else C.tint3) {
        Icon(if (bad) I.warning else I.check, 16.dp, if (bad) C.dangerFg else C.ok)
        Column(Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(1.dp)) {
            Text(
                if (bad) "The last backup is damaged" else "Last backup: ${whenMade(f)}",
                style = rowText(),
                color = C.fg,
            )
            Text(
                if (bad) "Made ${whenMade(f)}. Make a new one, or restore an older one"
                else "Encrypted and checked, ${size(f.long("bytes") ?: 0)}",
                style = T.meta,
                color = C.fg3,
            )
        }
    }
}

/** The recovery key: outlined in amber until a copy was exported from the app (`key_exported`, from the audit log). */
@Composable
private fun RecoveryKey(has: Boolean, exported: Boolean, enabled: Boolean, export: () -> Unit) =
    Bordered(if (exported) C.tint3 else C.warn.copy(alpha = 0.55f)) {
        Icon(I.key, 16.dp, if (exported) C.fg3 else C.warn)
        Column(Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(1.dp)) {
            Text("Recovery key", style = rowText(), color = C.fg)
            Text(
                when {
                    !has -> "Missing. Import one under Advanced, or run setup"
                    exported -> "Exported. No backup can be restored without it if the Main PC is lost"
                    else -> "Not exported yet. If the Main PC is lost, no backup can be restored without a copy"
                },
                style = T.meta,
                color = C.fg3,
            )
        }
        Btn("Export key", export, kind = if (exported) Kind.Pill else Kind.Primary, enabled = enabled && has)
    }

@Composable
private fun Bordered(color: Color, content: @Composable RowScope.() -> Unit) {
    val shape = RoundedCornerShape(Radius.xl)
    Row(
        Modifier.fillMaxWidth()
            .then(if (isPhone()) Modifier.background(C.glassSheet, shape) else Modifier)
            .border(1.dp, color, shape)
            .padding(horizontal = Space.s14, vertical = Space.s10),
        verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.spacedBy(Space.s12),
        content = content,
    )
}

/** How the last restore ended, over the backups: in the danger colour with the reason when it did not end well. */
@Composable
private fun RestoreEnd(title: String, why: String?, result: String?) {
    val bad = result != "ok" && result != "started"
    Row(
        Modifier.fillMaxWidth().padding(top = Space.s6, bottom = Space.s10),
        horizontalArrangement = Arrangement.spacedBy(Space.s10),
    ) {
        Icon(if (bad) I.warning else I.clock, 14.dp, if (bad) C.dangerFg else C.fg3, Modifier.padding(top = Space.s2))
        Column(verticalArrangement = Arrangement.spacedBy(Space.s2)) {
            Text(title, style = rowText(), color = if (bad) C.dangerFg else C.fg3)
            if (why != null) Text(why, style = T.meta, color = C.fg3)
        }
    }
}

/** What a restore replaces and what stays, confirmed by its button alone; [onRestore] gets "back up first". */
@Composable
fun RestoreDialog(
    file: JsonObject,
    mode: String?,
    onCancel: () -> Unit,
    busy: Boolean = false,
    problem: String? = null,
    onRestore: (Boolean) -> Unit,
) {
    var first by remember { mutableStateOf(true) }
    Dialog(
        "Restore the backup of ${atWhen(file.str("created_at").orEmpty())}?",
        onCancel,
        480.dp,
        buttons = {
            Btn("Cancel", onCancel)
            Btn(
                if (!busy) "Restore" else if (first) "Backing up…" else "Starting…",
                { onRestore(first) },
                kind = Kind.Danger,
                enabled = !busy,
            )
        },
    ) {
        Column(verticalArrangement = Arrangement.spacedBy(Space.s12)) {
            for ((icon, title, text) in restoreRows(file, mode)) Row(
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(Space.s14),
            ) {
                Icon(icon, 16.dp, C.fg3)
                Column(Modifier.weight(1f)) {
                    Text(title, style = rowText(), color = C.fg)
                    Text(text, style = T.meta, color = C.fg3)
                }
            }
        }
        CheckRow("Back up the current state first", "", first, first = false) { first = it }
        ProblemLine(problem)
    }
}
