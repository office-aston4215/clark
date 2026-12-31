package com.aston4215.clark.ui

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.ExperimentalLayoutApi
import androidx.compose.foundation.layout.FlowRow
import androidx.compose.foundation.layout.Row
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
import kotlinx.serialization.json.JsonArray
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive

// The forms of the triggers that read a Google account (TriggerForms.kt has the dialog around them).

/** The account, with those the Agent may not read yet; gives whether it may read the chosen one. */
@Composable
private fun AccountPart(f: FormEnv, account: String, onPick: (String) -> Unit): Boolean {
    val connected = f.connections?.google?.map { it.email }
    val all = (connected.orEmpty() + account).filter { it.isNotEmpty() }.distinct()
    if (connected != null && all.isEmpty()) {
        Missing("No Google account is connected. Connect one on the Connections page.")
        return false
    }
    FormPart("Account") { SelectField(account, all.map { it to it }, onPick, fit = true) }
    if (account.isEmpty() || account in f.allowed("google_accounts")) return account.isNotEmpty()
    Missing("${f.name} has no access to $account.", "Allow", !f.ops.busy) { f.allow("google_accounts", account) }
    return false
}

/** The stored account, else the first the Agent may read, else the first connected. */
@Composable
private fun rememberAccount(f: FormEnv, old: JsonObject?): Pair<String, (String) -> Unit> {
    var picked by remember { mutableStateOf(old?.str("account")) }
    val connected = f.connections?.google?.map { it.email }.orEmpty()
    val account =
        picked ?: connected.firstOrNull { it in f.allowed("google_accounts") } ?: connected.firstOrNull().orEmpty()
    return account to { picked = it }
}

private val SENDER = Regex("""[^@\s<>]*@[^@\s<>]+""")

@OptIn(ExperimentalLayoutApi::class)
@Composable
internal fun MailForm(f: FormEnv, old: JsonObject?, fill: (Filled) -> Unit) {
    val (account, pick) = rememberAccount(f, old)
    var chosen by remember { mutableStateOf(old != null && "from" in old) }
    var senders by remember { mutableStateOf(old?.let { strings(it, "from") }.orEmpty()) }
    var typed by remember { mutableStateOf("") }
    var label by remember { mutableStateOf(old?.str("label") ?: "INBOX") }
    val shown = GMAIL_LABELS.map { it.first }
    var other by remember { mutableStateOf(label !in shown) }
    var labels by remember { mutableStateOf<List<Pair<String, String>>?>(null) }
    LaunchedEffect(account) {
        labels = null
        if (account.isNotEmpty())
            labels =
                f.client.call("trigger.labels", args("account" to account)).data?.rows("labels")?.map {
                    it.str("id").orEmpty() to it.str("name").orEmpty()
                }
    }
    val sender = typed.trim().lowercase()
    fun add() {
        if (!SENDER.matches(sender)) return
        senders = (senders + sender).distinct()
        typed = ""
    }
    val may = AccountPart(f, account, pick)
    FormPart("From", help = "An address, or @domain for everyone there.".takeIf { chosen }) {
        Column(verticalArrangement = Arrangement.spacedBy(Space.s8)) {
            ChoiceChips(listOf(false to "Anyone", true to "Chosen senders"), chosen) { chosen = it }
            if (chosen) {
                if (senders.isNotEmpty())
                    FlowRow(
                        horizontalArrangement = Arrangement.spacedBy(Space.s6),
                        verticalArrangement = Arrangement.spacedBy(Space.s6),
                    ) {
                        for (s in senders) Tag("$s  ×", C.fg2, onClick = { senders = senders - s })
                    }
                Row(
                    verticalAlignment = Alignment.CenterVertically,
                    horizontalArrangement = Arrangement.spacedBy(Space.s8),
                ) {
                    Input(
                        typed,
                        { typed = it },
                        Modifier.weight(1f),
                        placeholder = "name@example.com",
                        field = Field.Email,
                        onSubmit = ::add,
                    )
                    Btn("Add sender", ::add, enabled = SENDER.matches(sender))
                }
            }
        }
    }
    FormPart("Label") {
        Column(verticalArrangement = Arrangement.spacedBy(Space.s8)) {
            ChoiceChips(GMAIL_LABELS + ("" to "Another label"), if (other) "" else label) {
                other = it.isEmpty()
                label = it
            }
            if (other)
                SelectField(
                    label,
                    labels.orEmpty(),
                    { label = it },
                    placeholder =
                        if (labels == null) "The labels are not read yet"
                        else if (labels.orEmpty().isEmpty()) "This account has no labels" else "Choose a label",
                    fit = true,
                )
        }
    }
    Fold("Advanced") {
        Input(
            label,
            {
                label = it.trim()
                other = label !in shown
            },
            label = "Label ID",
            placeholder = "INBOX",
            mono = true,
        )
    }
    val name = labels?.firstOrNull { it.first == label }?.second
    Tell(
        if (account.isEmpty() || label.isEmpty() || (chosen && senders.isEmpty())) null
        else args("account" to account, "label" to label, "from" to if (chosen) list(senders) else null),
        fill,
        may,
        name?.let { "$it of $account" },
    )
}

internal fun list(words: List<String>) = JsonArray(words.map(::JsonPrimitive))

@OptIn(ExperimentalLayoutApi::class)
@Composable
internal fun CalendarForm(f: FormEnv, old: JsonObject?, fill: (Filled) -> Unit) {
    val (account, pick) = rememberAccount(f, old)
    var calendar by remember { mutableStateOf(old?.str("calendar") ?: "primary") }
    var on by remember { mutableStateOf(old?.let(::calendarChanges).orEmpty().toSet()) }
    var leads by remember {
        mutableStateOf(
            if (old == null) listOf(0 to (1800 as Int?))
            else
                (old["before_minutes"] as? JsonArray).orEmpty().mapIndexedNotNull { i, m ->
                    m.toString().toDoubleOrNull()?.let { i to (it * 60).toInt() }
                }
        )
    }
    var calendars by remember { mutableStateOf<JsonObject?>(null) }
    LaunchedEffect(Unit) { calendars = f.client.call("calendar.list").data }
    val may =
        AccountPart(f, account) {
            if (it != account) calendar = "primary"
            pick(it)
        }
    val offered =
        listOf("primary" to "Main calendar") +
            calendars
                ?.rows("calendars")
                .orEmpty()
                .filter { it.str("account") == account && it.str("calendar") !in listOf(account, "primary") }
                .map { it.str("calendar").orEmpty() to it.str("name").orEmpty() }
    val unread = calendars?.let { account in strings(it, "failed") + strings(it, "signed_out") } == true
    FormPart("Calendar", help = "The calendars of this account could not be read.".takeIf { unread }) {
        SelectField(calendar, offered, { calendar = it }, fit = true)
    }
    FormPart("Runs") {
        ChoiceSet(
            listOf(
                "before" to "Before an event",
                "created" to "Event added",
                "changed" to "Event changed",
                "cancelled" to "Event cancelled",
            ),
            on + if (leads.isEmpty()) emptySet() else setOf("before"),
        ) { now ->
            on = now - "before"
            if ("before" !in now) leads = emptyList() else if (leads.isEmpty()) leads = listOf(0 to 1800)
        }
    }
    if (leads.isNotEmpty())
        FormPart("Time before the start") {
            Column(verticalArrangement = Arrangement.spacedBy(Space.s8)) {
                for ((id, seconds) in leads) key(id) {
                    FlowRow(
                        itemVerticalAlignment = Alignment.CenterVertically
                    ) { // the phone has no room beside the units
                        SpanField(
                            "Time before the start",
                            seconds,
                            listOf(TimeUnit.Minutes, TimeUnit.Hours, TimeUnit.Days),
                            60..365 * 86400,
                        ) { s ->
                            leads = leads.map { if (it.first == id) id to s else it }
                        }
                        if (leads.size > 1)
                            IconBtn(
                                I.close,
                                "Remove this time",
                                { leads = leads.filter { it.first != id } },
                                size = 30.dp,
                                iconSize = 12.dp,
                            )
                    }
                }
            }
        }
    Fold("Advanced") {
        Column(verticalArrangement = Arrangement.spacedBy(Space.s14)) {
            if (leads.isNotEmpty())
                FormPart("Several reminders") {
                    Btn(
                        "Add time before",
                        { leads = leads + ((leads.maxOf { it.first } + 1) to 600) },
                        icon = I.plus,
                        size = BtnSize.Row,
                    )
                }
            Input(calendar, { calendar = it.trim() }, label = "Calendar ID", placeholder = "primary", mono = true)
        }
    }
    val minutes = leads.map { it.second?.div(60) }.distinct()
    val changes = listOf("created", "changed", "cancelled").filter { it in on }
    val name = offered.firstOrNull { it.first == calendar }?.second
    Tell(
        if (account.isEmpty() || calendar.isEmpty() || null in minutes || (minutes.isEmpty() && changes.isEmpty())) null
        else
            args(
                "account" to account,
                "calendar" to calendar,
                "before_minutes" to if (minutes.isEmpty()) null else JsonArray(minutes.map { JsonPrimitive(it) }),
                "on" to if (changes.size == 3) null else list(changes),
            ),
        fill,
        may,
        name?.let { "$it of $account" },
    )
}
