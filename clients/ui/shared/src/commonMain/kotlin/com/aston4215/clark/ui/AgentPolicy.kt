package com.aston4215.clark.ui

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.unit.dp
import kotlinx.serialization.json.JsonObject

// The approval policy: the actions an Agent asks for before it takes them (E-13, E-15). Core knows them as tool names;
// the list comes from Core (`agent.tools`), so only tools that exist are offered.

/** The actions most Agents ask for, offered as pills when the Agent has them; the dialog has the rest. */
private val COMMON =
    listOf(
        "gmail_send",
        "calendar_create",
        "calendar_delete",
        "file_write",
        "file_delete",
        "drive_delete",
        "bash",
        "device_task",
        "message_send",
    )

/** The tools an approval can be required for; null until they are read. [slug]: and which of them the Agent has. */
@Composable
internal fun rememberTools(ops: OpRunner, slug: String?, permissions: JsonObject?): List<JsonObject>? {
    val own = remember(slug) { ops.aside() } // an older Core has no such list: the policy still works by tool name
    var tools by remember(slug) { mutableStateOf<List<JsonObject>?>(null) }
    LaunchedEffect(slug, permissions) { own.run("agent.tools", args("slug" to slug)) { tools = it.rows("tools") } }
    return tools
}

/** The pills: the common actions the Agent has, then whatever else is required; [anyway]: also those it has not. */
internal fun policyPills(tools: List<JsonObject>, required: List<String>, anyway: Boolean = false): List<String> {
    val has = tools.filter { anyway || it.flag("held") }.mapNotNull { it.str("name") }.toSet()
    return COMMON.filter { it in has || it in required } + required.filter { it !in COMMON }
}

/** One group of the dialog: a service and its tools. */
internal fun policyGroups(tools: List<JsonObject>, query: String): List<Pair<String, List<JsonObject>>> {
    val q = query.trim().lowercase()
    return tools
        .filter { t ->
            val name = t.str("name").orEmpty()
            q.isEmpty() || q in "$name ${toolAction(name)} ${toolService(name)}".lowercase()
        }
        .groupBy { toolService(it.str("name").orEmpty()) }
        .toList()
}

/** The policy as pills, and "More…" for all actions. [onChange] gets the whole new list. */
@Composable
internal fun ApprovalPolicy(
    tools: List<JsonObject>?,
    required: List<String>,
    anyway: Boolean = false,
    onChange: (List<String>) -> Unit,
) {
    var all by remember { mutableStateOf(false) }
    val pills = policyPills(tools.orEmpty(), required, anyway)
    Column(verticalArrangement = Arrangement.spacedBy(Space.s10)) {
        if (pills.isNotEmpty())
            ChoiceSet(pills.map { it to toolAction(it) }, required.toSet()) { now ->
                onChange(required.filter { it in now } + (now - required.toSet()))
            }
        else Text("No action requires approval.", style = T.bodySm, color = C.fg4)
        Btn("All actions…", { all = true })
    }
    if (all)
        PolicyDialog(tools, required, anyway, { all = false }) {
            all = false
            if (it != required) onChange(it)
        }
}

/** Every action by service, each required or not; written once, by Save (E-15). */
@Composable
private fun PolicyDialog(
    tools: List<JsonObject>?,
    required: List<String>,
    anyway: Boolean,
    onDismiss: () -> Unit,
    onSave: (List<String>) -> Unit,
) {
    var chosen by remember { mutableStateOf(required) }
    var query by remember { mutableStateOf("") }
    var typed by remember { mutableStateOf("") }
    fun set(name: String, on: Boolean) {
        chosen = if (on) (chosen + name).distinct() else chosen - name
    }
    fun add() {
        if (typed.isNotBlank()) set(typed.trim(), true)
        typed = ""
    }
    val known = tools.orEmpty()
    // The actions with an effect that the Agent has come first; reading, and what it has no permission for, is
    // Advanced.
    val (main, rest) =
        known.partition { it.flag("effect") && (anyway || it.flag("held")) || it.str("name") in required }
    val gone = chosen - known.mapNotNull { it.str("name") }.toSet() // no longer there, or typed here
    Dialog(
        "Approval policy",
        onDismiss,
        width = 560.dp,
        buttons = {
            Btn("Cancel", onDismiss)
            Btn("Save", { onSave(chosen) }, kind = Kind.Primary)
        },
    ) {
        DialogText("A selected action waits for your approval each time. Everything else runs without asking.")
        Input(query, { query = it }, placeholder = "Search actions", field = Field.Search)
        @Composable
        fun groups(list: List<JsonObject>, raw: Boolean) {
            for ((service, rows) in policyGroups(list, query)) Column {
                Text(service, style = T.label, color = C.fg, modifier = Modifier.padding(bottom = Space.s2))
                rows.forEachIndexed { i, t ->
                    val name = t.str("name").orEmpty()
                    PermRow(
                        toolAction(name),
                        name in chosen,
                        // an MCP tool's words are its server's: they stand under Clark's name for it
                        note = if (raw) name else t.str("about").takeIf { t.str("server") != null },
                        first = i == 0,
                    ) {
                        set(name, it)
                    }
                }
            }
        }
        if (tools != null && policyGroups(main, query).isEmpty())
            Empty(if (query.isBlank()) "This agent has no action to approve." else "No action matches.")
        groups(main, raw = false)
        Fold(
            "Advanced",
            open = tools == null || query.isNotBlank() && policyGroups(main, query).isEmpty(),
        ) {
            Column(Modifier.fillMaxWidth(), verticalArrangement = Arrangement.spacedBy(Space.s14)) {
                Text(
                    "Actions that only read, and actions this agent has no permission for, by tool name.",
                    style = T.meta,
                    color = C.fg4,
                )
                groups(rest, raw = true)
                if (gone.isNotEmpty())
                    Column {
                        Text("Not available now", style = T.label, color = C.fg)
                        gone.forEachIndexed { i, n -> PermRow(n, true, first = i == 0) { set(n, false) } }
                    }
                Input(
                    typed,
                    { typed = it },
                    label = "Tool name",
                    placeholder = "mcp.<server>.<tool>",
                    mono = true,
                    onSubmit = ::add,
                )
                Btn("Add tool", ::add, enabled = typed.isNotBlank())
            }
        }
    }
}
