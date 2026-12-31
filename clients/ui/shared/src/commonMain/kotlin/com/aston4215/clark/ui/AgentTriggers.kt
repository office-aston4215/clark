package com.aston4215.clark.ui

import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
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
import androidx.compose.ui.platform.LocalClipboardManager
import androidx.compose.ui.text.AnnotatedString
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import kotlinx.serialization.json.JsonArray
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.contentOrNull

// An Agent's Triggers tab on both widths: what starts its work, each said in words (TriggerSpecs.kt).

/** Each kind by its name, as a task says what started it. */
internal val KIND_NAMES = TriggerKind.entries.filter { it != TriggerKind.Location }.associate { it.kind to it.title }

/** On or off, as it is or as the owner just switched it. */
@Composable
private fun triggerDraft(t: JsonObject): Draft<Boolean> {
    val enabled = remember { Draft(t.flag("enabled")) }
    LaunchedEffect(t) { enabled.view(t.flag("enabled")) }
    return enabled
}

/** Which dialog is up: the kinds, the form of a new trigger, or that of a stored one. */
private sealed interface Editing {
    data object Kinds : Editing

    data class New(val form: TriggerKind) : Editing

    data class Stored(val t: JsonObject, val form: TriggerKind) : Editing
}

@Composable
internal fun TriggersTab(client: UiClient, ops: OpRunner, slug: String, v: JsonObject) {
    var editing by remember { mutableStateOf<Editing?>(null) }
    var secret by remember { mutableStateOf<Triple<String?, String, String?>?>(null) } // the URL, the secret, `auth`
    var removing by remember { mutableStateOf<JsonObject?>(null) }
    val triggers = v.rows("triggers")
    val devicesView = watched(client, "devices") { it }
    val agent = v.obj("agent")
    val f =
        FormEnv(
            client,
            ops,
            slug,
            agent?.str("name") ?: slug,
            agent?.obj("permissions"),
            watchedAs<ConnectionsView>(client, "connections"),
            devicesView,
        )
    fun show(id: String, url: String?, auth: String?) =
        ops.sealed("trigger.secret", args("id" to id)) { secret = Triple(url, it, auth) }
    fun close() {
        ops.problem = null
        editing = null
    }
    TriggerList(
        ops,
        triggers,
        f.deviceNames,
        { editing = Editing.Kinds },
        { editing = Editing.New(TriggerKind.Manual) },
    ) {
        formOf(it.str("kind"), it.obj("spec") ?: EMPTY)?.let { form -> editing = Editing.Stored(it, form) }
    }
    when (val e = editing) {
        null -> {}
        Editing.Kinds -> AddTriggerDialog(::close) { editing = Editing.New(it) }
        is Editing.New ->
            TriggerDialog(
                f,
                e.form,
                null,
                ::close,
                {
                    ops.problem = null
                    editing = Editing.Kinds
                },
                ::show,
                {},
            )
        is Editing.Stored ->
            TriggerDialog(f, e.form, e.t, ::close, null, ::show) {
                close()
                removing = e.t
            }
    }
    secret?.let { (url, value, auth) -> SecretDialog(url, value, auth) { secret = null } }
    removing?.let { t ->
        Dialog(
            "Remove this trigger?",
            { removing = null },
            buttons = {
                Btn("Cancel", { removing = null })
                Btn(
                    "Remove trigger",
                    {
                        removing = null
                        ops.run("trigger.rm", args("id" to t.str("id")), toast = "Trigger removed")
                    },
                    kind = Kind.Danger,
                    enabled = !ops.busy,
                )
            },
        ) {
            DialogText(
                "“${triggerWords(t, f.deviceNames).first}” no longer starts this Agent's work." +
                    if (t.str("kind") == "webhook") " Its URL stops answering and its secret is deleted." else ""
            )
        }
    }
}

@Composable
private fun SecretDialog(url: String?, value: String, auth: String?, onDone: () -> Unit) =
    Dialog(
        "Webhook secret",
        onDone,
        buttons = {
            CopyBtn("Copy secret", value, "Secret copied")
            Btn("Done", onDone, kind = Kind.Primary)
        },
    ) {
        DialogText(listOfNotNull(url?.let { "The webhook's URL is $it." }, secretText(auth)).joinToString(" "))
        Boxed(value)
    }

/** A value to copy, in a field's box. */
@Composable
internal fun Boxed(value: String, modifier: Modifier = Modifier) =
    Text(
        value,
        style = T.mono,
        color = C.fg,
        modifier =
            modifier
                .fillMaxWidth()
                .clip(RoundedCornerShape(Radius.xl))
                .background(C.field)
                .padding(horizontal = Space.s12, vertical = Space.s8),
    )

@Composable
internal fun CopyBtn(text: String, value: String, toast: String) {
    @Suppress("DEPRECATION") val clipboard = LocalClipboardManager.current
    Btn(
        text,
        {
            clipboard.setText(AnnotatedString(value))
            Toast.show(toast)
        },
    )
}

@Composable
private fun TriggerList(
    ops: OpRunner,
    triggers: List<JsonObject>,
    devices: Map<String, String>,
    onAdd: () -> Unit,
    onManual: () -> Unit,
    onEdit: (JsonObject) -> Unit,
) {
    val phone = isPhone()
    Column(
        // the phone's page scrolls by itself
        if (phone) Modifier else Modifier.fillMaxSize().verticalScroll(rememberScrollState()),
        verticalArrangement = Arrangement.spacedBy(Space.s12),
    ) {
        Section(
            "Triggers",
            header = {
                Spacer(Modifier.weight(1f))
                if (phone) Text(triggers.size.toString(), style = T.bodySm, color = C.fg3)
                else Btn("Add", onAdd, kind = Kind.Primary, icon = I.plus)
            },
        ) {
            if (triggers.isEmpty()) Empty("No triggers. This Agent works only when another Agent hands it a task.")
            triggers.forEachIndexed { i, t -> key(t.str("id")) { TriggerRow(ops, t, devices, i == 0) { onEdit(t) } } }
        }
        if (phone) Btn("Add", onAdd, Modifier.fillMaxWidth(), kind = Kind.Primary, icon = I.plus)
        if (triggers.none { it.str("kind") == "manual" })
            Section("Run now", header = { Spacer(Modifier.weight(1f)) }) {
                Row(
                    verticalAlignment = Alignment.CenterVertically,
                    horizontalArrangement = Arrangement.spacedBy(Space.s12),
                ) {
                    Text(
                        "A manual trigger starts this Agent's work with one button.",
                        style = T.bodySm,
                        color = C.fg3,
                        modifier = Modifier.weight(1f),
                    )
                    Btn("Set up", onManual, size = BtnSize.Row)
                }
            }
        Text(
            "Clark also adds triggers from the chat: “Check my email every Friday at 17:00.”",
            style = T.meta,
            color = C.fg4,
        )
    }
}

@Composable
private fun TriggerRow(ops: OpRunner, t: JsonObject, devices: Map<String, String>, first: Boolean, onEdit: () -> Unit) {
    val phone = isPhone()
    val enabled = triggerDraft(t)
    val on = enabled.shown
    val (title, detail) = triggerWords(t, devices)
    val problem = t.str("problem")
    val week = (t["week"] as? JsonArray).orEmpty().sumOf { (it as? JsonPrimitive)?.contentOrNull?.toLongOrNull() ?: 0L }
    Row(
        Modifier.fillMaxWidth()
            .hairline(!first)
            .then(if (phone) Modifier.pressRow(onEdit) else Modifier)
            .heightIn(min = 52.dp)
            .padding(vertical = Space.s8),
        verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.spacedBy(Space.s12),
    ) {
        Icon((formOf(t.str("kind"), t.obj("spec") ?: EMPTY) ?: TriggerKind.Manual).icon, 15.dp, C.fg3)
        Column(Modifier.weight(1f)) {
            Text(
                title,
                style = T.body,
                color = if (on) C.fg else C.fg4,
                maxLines = 2,
                overflow = TextOverflow.Ellipsis,
            )
            Text(
                problem ?: detail,
                style = T.meta,
                color = if (problem != null) C.dangerFg else C.fg4,
                maxLines = if (problem != null) 3 else if (phone) 2 else 1,
                overflow = TextOverflow.Ellipsis,
            )
            if (phone) Text("$week this week", style = T.meta, color = C.fg4)
        }
        if (!phone) Text("$week this week", style = T.meta, color = C.fg4)
        if (t.str("kind") == "manual" && on)
            Btn(
                "Run now",
                { ops.run("trigger.fire", args("id" to t.str("id")), toast = "Started") },
                enabled = !ops.busy,
                size = BtnSize.Row,
            )
        if (!phone) Btn("Edit", onEdit, size = BtnSize.Row, on = title)
        // A refusal puts it back at once; the reason is on the page's problem line.
        Toggle(on, saving = enabled.saving) {
            ops.save(enabled, it, if (it) "trigger.enable" else "trigger.disable", args("id" to t.str("id")))
        }
        if (phone) Icon(I.chevronRight, 12.dp, C.fg4)
    }
}
