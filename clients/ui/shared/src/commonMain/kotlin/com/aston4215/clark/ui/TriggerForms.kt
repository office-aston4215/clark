package com.aston4215.clark.ui

import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.ExperimentalLayoutApi
import androidx.compose.foundation.layout.FlowRow
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.width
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
import androidx.compose.ui.unit.dp
import kotlinx.coroutines.delay
import kotlinx.serialization.json.JsonObject

// Adding and editing a trigger: its kind first, then a form per kind. A form writes the same `spec` the server checks.

/** What a form needs of the Agent and of what is connected. */
internal class FormEnv(
    val client: UiClient,
    val ops: OpRunner,
    val slug: String,
    val name: String,
    val perms: JsonObject?,
    val connections: ConnectionsView?,
    val devicesView: JsonObject?,
) {
    val devices = devicesView?.rows("devices").orEmpty()
    val deviceNames = devices.associate { d ->
        d.str("id").orEmpty().let { it to (d.str("name")?.ifBlank { null } ?: it) }
    }

    fun allowed(key: String): List<String> = perms?.let { strings(it, key) }.orEmpty()

    /** Gives the Agent one more item of a list permission, as its Settings tab does. */
    fun allow(key: String, item: String) = permit(listPerm(perms, key, item, true))

    fun permit(next: JsonObject) =
        ops.run(
            "agent.edit",
            args("slug" to slug, "values" to args("permissions" to next)),
            toast = "Permission granted",
        )
}

/** What a form holds now: the [spec] it would save (null: something is missing), whether the Agent [may] use it. */
internal class Filled(val spec: JsonObject?, val may: Boolean = true, val line: String? = null)

/** What the Agent may not use yet, and the button that allows it (none when it is done on another page). */
@Composable
internal fun Missing(text: String, button: String? = null, enabled: Boolean = true, onClick: () -> Unit = {}) =
    Row(
        Modifier.fillMaxWidth()
            .border(1.dp, C.tint4, RoundedCornerShape(Radius.xl))
            .padding(horizontal = Space.s14, vertical = Space.s10),
        verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.spacedBy(Space.s12),
    ) {
        Icon(I.lock, 14.dp, C.fg3)
        Text(text, style = T.bodySm, color = C.fg2, modifier = Modifier.weight(1f))
        if (button != null) Btn(button, onClick, enabled = enabled, size = BtnSize.Row)
    }

/** The first step: what starts the work. */
@Composable
internal fun AddTriggerDialog(onDismiss: () -> Unit, onNext: (TriggerKind) -> Unit) {
    var kind by remember { mutableStateOf(TriggerKind.Schedule) }
    @Composable
    fun Card(k: TriggerKind, modifier: Modifier = Modifier) =
        ChoiceCard(k.title, k.sub, k == kind, modifier, lead = { Icon(k.icon, 15.dp, C.fg3) }) { kind = k }
    Dialog(
        "Add trigger",
        onDismiss,
        width = 620.dp,
        buttons = {
            Btn("Cancel", onDismiss)
            Btn("Next", { onNext(kind) }, kind = Kind.Primary)
        },
    ) {
        Column(verticalArrangement = Arrangement.spacedBy(Space.s8)) {
            for (pair in (TriggerKind.entries - TriggerKind.Webhook).chunked(if (isPhone()) 1 else 2)) Row(
                horizontalArrangement = Arrangement.spacedBy(Space.s8)
            ) {
                for (k in pair) Card(k, Modifier.weight(1f))
            }
        }
        Fold("For developers: webhook") { Card(TriggerKind.Webhook) }
    }
}

/** The second step, and the same form for a stored trigger [old]. [onBack] leads to the kinds while adding. */
@Composable
internal fun TriggerDialog(
    f: FormEnv,
    form: TriggerKind,
    old: JsonObject?,
    onDismiss: () -> Unit,
    onBack: (() -> Unit)?,
    onSecret: (id: String, url: String?, auth: String?) -> Unit,
    onRemove: () -> Unit,
) {
    val ops = f.ops
    val was = old?.obj("spec")
    var filled by remember { mutableStateOf(Filled(was)) }
    var note by remember { mutableStateOf(old?.str("note").orEmpty()) }
    val spec = filled.spec
    fun save() {
        spec ?: return
        if (old == null)
            ops.run(
                "trigger.add",
                args("agent" to f.slug, "kind" to form.kind, "spec" to spec, "note" to note.trim().ifEmpty { null }),
                toast = "Trigger added",
            ) { data ->
                // Closed first: the trigger exists now, so a failed secret read must not leave Add to press again.
                onDismiss()
                data.str("url")?.let { onSecret(data.str("id").orEmpty(), it, spec.str("auth")) }
            }
        else
            ops.run(
                "trigger.edit",
                // the note only when it changed: an Agent's own stays that Agent's words
                args(
                    "id" to old.str("id"),
                    "spec" to spec,
                    "note" to note.trim().takeIf { it != old.str("note").orEmpty() },
                ),
                toast = "Saved",
            ) {
                onDismiss()
            }
    }
    Dialog(
        form.title,
        onDismiss,
        width = 560.dp,
        onBack = onBack,
        buttons = {
            if (old != null) {
                Btn("Remove", onRemove, Modifier.flushStart(), kind = Kind.QuietDanger)
                Spacer(Modifier.weight(1f))
            }
            Btn("Cancel", onDismiss)
            Btn(
                if (old == null) "Add" else "Save",
                ::save,
                kind = Kind.Primary,
                enabled = !ops.busy && spec != null && filled.may,
            )
        },
    ) {
        val fill: (Filled) -> Unit = { filled = it }
        when (form) {
            TriggerKind.Schedule -> ScheduleForm(f, was, fill)
            TriggerKind.Mail -> MailForm(f, was, fill)
            TriggerKind.Calendar -> CalendarForm(f, was, fill)
            TriggerKind.Location -> LocationForm(f, was, fill)
            TriggerKind.Device -> DeviceForm(f, was, fill)
            TriggerKind.Notification -> NotificationForm(f, was, fill)
            TriggerKind.File -> FileForm(f, was, fill)
            TriggerKind.Health -> HealthForm(f, was, fill)
            TriggerKind.Monitor -> MonitorForm(f, was, fill)
            TriggerKind.Manual -> DialogText("Adds a Run now button to this tab. Nothing else starts the work.")
            TriggerKind.Webhook ->
                WebhookForm(was, old?.str("url"), fill) { onSecret(old?.str("id").orEmpty(), null, was?.str("auth")) }
        }
        LaunchedEffect(Unit) { if (form == TriggerKind.Manual) filled = Filled(EMPTY) }
        Input(
            note,
            { note = it.take(NOTE_MAX) },
            label = "Instructions (optional)",
            placeholder = "What ${f.name} does each time",
            lines = 2,
        )
        if (spec != null && form != TriggerKind.Manual && form != TriggerKind.Webhook) {
            val (title, detail) = specWords(form.kind, spec, f.deviceNames)
            Row(
                Modifier.fillMaxWidth()
                    .background(C.tint2, RoundedCornerShape(Radius.xl))
                    .padding(horizontal = Space.s14, vertical = Space.s12),
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(Space.s12),
            ) {
                Icon(form.icon, 15.dp, C.fg3)
                Column(Modifier.weight(1f)) {
                    Text(title, style = T.label, color = C.fg)
                    (filled.line ?: detail).takeIf { it.isNotEmpty() }?.let { Text(it, style = T.meta, color = C.fg3) }
                }
            }
        }
        ProblemLine(ops.problem)
    }
}

private const val NOTE_MAX = 2000 // the server's own limit (store.NOTE_MAX)

/** Tells the dialog what the form holds, after each change. */
@Composable
internal fun Tell(spec: JsonObject?, fill: (Filled) -> Unit, may: Boolean = true, line: String? = null) =
    LaunchedEffect(spec, may, line) { fill(Filled(spec, may, line)) }

// --- schedule

@OptIn(ExperimentalLayoutApi::class)
@Composable
private fun ScheduleForm(f: FormEnv, old: JsonObject?, fill: (Filled) -> Unit) {
    val cron = old?.str("cron")
    val once = remember { old?.str("at")?.let { onceParts(it, old.str("timezone")) } }
    val start = remember {
        if (once != null) Plan(Often.Once) else if (cron == null) Plan(Often.Daily) else planOf(cron)
    }
    var plan by remember { mutableStateOf(start ?: Plan(Often.Daily)) }
    // each time has a number, so that a field keeps its own text when another is taken away
    var times by remember { mutableStateOf(plan.times.mapIndexed { i, t -> i to (t as String?) }) }
    var raw by remember { mutableStateOf(if (start == null) cron else null) } // typed cron: it replaces the controls
    var zone by remember { mutableStateOf(old?.str("timezone")) }
    var date by remember { mutableStateOf(once?.first ?: tomorrow(zone)) }
    var time by remember { mutableStateOf<String?>(once?.second ?: "09:00") }
    var usual by remember { mutableStateOf<String?>(null) } // the time zone of a schedule that names none
    var seen by remember { mutableStateOf<Outcome?>(null) }

    val whole = times.mapNotNull { it.second }.takeIf { it.size == times.size }
    val made = whole?.let { cronOf(plan.copy(times = it)) }
    val spec =
        when {
            raw != null -> raw?.trim()?.ifEmpty { null }?.let { args("cron" to it, "timezone" to zone) }
            plan.often == Often.Once -> onceAt(date, time)?.let { args("at" to it, "timezone" to zone) }
            // what says the same as the stored line leaves it as it was written
            else ->
                made?.let {
                    args("cron" to (cron?.takeIf { c -> planOf(c)?.let(::cronOf) == it } ?: it), "timezone" to zone)
                }
        }
    LaunchedEffect(spec) {
        seen = null
        if (spec == null) return@LaunchedEffect
        delay(250) // the owner is still typing
        val answer = f.client.call("trigger.preview", args("spec" to spec))
        if (zone == null) answer.data?.str("timezone")?.let { usual = it }
        seen = answer
    }
    val next = seen?.data?.let { strings(it, "next") }
    val shownZone = zone ?: usual
    val same =
        spec != null && raw == null && plan.often == Often.Once && once == date to time && zone == old?.str("timezone")
    val past = plan.often == Often.Once && raw == null && next?.isEmpty() == true && !same
    val line =
        when {
            seen?.ok == false -> seen?.message
            past -> "This time has passed. Choose a time to come."
            next.isNullOrEmpty() -> "Next: …".takeIf { seen == null }
            else -> "Next: " + next.joinToString("  ·  ") { nextWhen(it, shownZone) }
        }
    Tell(spec, fill, may = seen?.ok != false && !past, line = line)

    FormPart("Frequency") {
        ChoiceChips(Often.entries.map { it to it.label }, plan.often.takeIf { raw == null }) {
            raw = null
            plan = plan.copy(often = it, every = if (it == Often.Minutes) 15 else 1)
        }
    }
    if (raw == null) {
        if (plan.often == Often.Days)
            FormPart("Days") {
                ChoiceSet(listOf(1, 2, 3, 4, 5, 6, 0).map { it to DAY_NAMES[it].take(3) }, plan.days) {
                    plan = plan.copy(days = it)
                }
            }
        if (plan.often == Often.Monthly)
            FormPart("Day of the month", help = "A month without this day is skipped.".takeIf { plan.monthDay > 28 }) {
                Whole("Day of the month", plan.monthDay, 1..31, 2) { plan = plan.copy(monthDay = it) }
            }
        if (plan.often == Often.Hours || plan.often == Often.Minutes)
            key(plan.often) {
                val hours = plan.often == Often.Hours
                FormPart("Interval") {
                    FlowRow(
                        horizontalArrangement = Arrangement.spacedBy(Space.s12),
                        verticalArrangement = Arrangement.spacedBy(Space.s8),
                        itemVerticalAlignment = Alignment.CenterVertically,
                    ) {
                        Whole(
                            "Interval",
                            plan.every,
                            if (hours) 1..23 else 1..59,
                            2,
                            if (hours) "hours" else "minutes",
                        ) {
                            plan = plan.copy(every = it)
                        }
                        if (hours)
                            Whole("Minute of the hour", plan.minute, 0..59, 2, "minutes past the hour") {
                                plan = plan.copy(minute = it)
                            }
                    }
                }
            }
        if (plan.often == Often.Once)
            FormPart("Date") {
                Input(date, { date = it }, Modifier.width(wideControl()), placeholder = "2026-12-31")
            }
        if (plan.often != Often.Hours && plan.often != Often.Minutes)
            FormPart("Time") {
                Column(verticalArrangement = Arrangement.spacedBy(Space.s8)) {
                    if (plan.often == Often.Once) TimeRow(time, shownZone) { time = it }
                    else
                        times.forEachIndexed { i, (id, t) ->
                            key(id) {
                                TimeRow(
                                    t,
                                    shownZone.takeIf { i == 0 },
                                    if (times.size > 1) ({ times = times.filter { it.first != id } }) else null,
                                ) { now ->
                                    times = times.map { if (it.first == id) id to now else it }
                                }
                            }
                        }
                    if (
                        plan.often != Often.Once &&
                            whole != null &&
                            whole.distinct().size > 1 &&
                            made == null &&
                            plan.days.isNotEmpty() == (plan.often == Often.Days)
                    )
                        Text(
                            "One schedule needs the same minutes at every hour. Add another trigger for the other time.",
                            style = T.meta,
                            color = C.dangerFg,
                        )
                }
            }
    }
    Fold("Advanced", open = start == null) {
        Column(verticalArrangement = Arrangement.spacedBy(Space.s14)) {
            if (raw == null && plan.often !in listOf(Often.Hours, Often.Minutes, Often.Once))
                FormPart("Several times a day") {
                    Btn(
                        "Add time",
                        { times = times + ((times.maxOf { it.first } + 1) to "18:00") },
                        icon = I.plus,
                        size = BtnSize.Row,
                    )
                }
            FormPart("Time zone") {
                PickOrType("Time zone", shownZone, ZONES.map { it to it }, "Other time zone…", "Asia/Seoul") { text, _
                    ->
                    zone = text
                }
            }
            if (plan.often != Often.Once || raw != null)
                Input(
                    raw ?: made.orEmpty(),
                    { raw = it },
                    label = "Cron expression",
                    placeholder = "0 9 * * 1-5",
                    mono = true,
                )
        }
    }
}

/** A whole number typed in [range]; a wrong one is outlined and gives [onChange] a number outside it. */
@Composable
internal fun Whole(
    label: String,
    value: Int,
    range: IntRange,
    digits: Int,
    unit: String? = null,
    onChange: (Int) -> Unit,
) {
    var text by remember { mutableStateOf("$value") }
    val n = text.toIntOrNull() ?: -1
    WholeField(
        label,
        text,
        {
            text = it
            onChange(it.toIntOrNull() ?: -1)
        },
        unit = unit,
        digits = digits,
        ok = n in range,
    )
}

@Composable
private fun TimeRow(time: String?, zone: String?, onRemove: (() -> Unit)? = null, onChange: (String?) -> Unit) =
    Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(Space.s10)) {
        ClockField("Time", time, onChange = onChange)
        if (zone != null) Text(zoneWords(zone), style = T.meta, color = C.fg3)
        if (onRemove != null) IconBtn(I.close, "Remove this time", onRemove, size = 30.dp, iconSize = 12.dp)
    }
