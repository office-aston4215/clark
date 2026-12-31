package com.aston4215.clark.ui

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.unit.dp
import kotlinx.serialization.json.JsonArray
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive

// A new Agent in two steps (E-16, E-17): what it is for, which Core turns into a draft (`agent.draft`), then every
// field of it to check. Nothing is created before the second step's button.

private class Template(val icon: Glyph, val title: String, val sub: String, val text: String)

private val TEMPLATES =
    listOf(
        Template(
            I.mail,
            "Email",
            "Sorts new mail and drafts replies",
            "Reads each new email, labels newsletters, tells me about important ones, and drafts replies. Every reply " +
                "waits for my approval before it is sent.",
        ),
        Template(
            I.calendar,
            "Calendar",
            "Finds times and prepares meetings",
            "Every morning at 08:00, prepares the day’s meetings from my calendar, reports conflicts, and proposes " +
                "times for requests. Changes to events wait for my approval.",
        ),
        Template(
            I.search,
            "Research",
            "Searches the web and summarizes",
            "Researches topics on the web, compares sources, and writes a one-page summary with links.",
        ),
        Template(
            I.folder,
            "Files",
            "Names and sorts files",
            "Sorts new files in my Downloads folder into folders by type and project, and gives them clear names. " +
                "Deleting waits for my approval.",
        ),
        Template(
            I.heart,
            "Health",
            "Reports unusual values",
            "Every morning at 08:00, reads my health data of the last day and reports values outside my usual range.",
        ),
        Template(I.plus, "Custom", "Described in your own words", ""),
    )

/** The permissions a trigger's kind reads through: Core refuses the trigger of an Agent that lacks them. */
internal fun triggerNeeds(base: JsonObject?, triggers: List<JsonObject>): JsonObject? {
    var out = base
    for (t in triggers) {
        val s = t.obj("spec") ?: continue
        fun need(key: String, field: String) = s.str(field)?.let { out = listPerm(out, key, it, true) }
        when (t.str("kind")) {
            "gmail",
            "calendar" -> need("google_accounts", "account")
            "file_watch" -> need("paths", "folder")
            "monitor" -> need("mcp", "server")
            "health" -> out = withPerm(out, "health", JsonPrimitive(true))
        }
    }
    return out
}

/**
 * What [trigger] still needs from [perms], or Core refuses it; null when nothing is missing. A notification trigger
 * reads through whichever phone the Agent may use, so the owner chooses it.
 */
internal fun triggerLacks(perms: JsonObject, trigger: JsonObject): String? =
    when {
        trigger.str("kind") == "notification" && strings(perms, "devices").isEmpty() ->
            "Requires a phone under Device use"
        triggerNeeds(perms, listOf(trigger)) != perms -> "Requires a permission that is not selected below"
        else -> null
    }

/** Clark's own model, as the pair a field holds: what a new Agent starts with, since one without a model never runs. */
internal fun clarksModel(view: JsonObject): String =
    view.rows("agents").firstOrNull { it.flag("core") }?.str("model").orEmpty()

@Composable
internal fun NewAgentDialog(client: UiClient, view: JsonObject, onDismiss: () -> Unit, onMade: (String) -> Unit) {
    var picked by remember { mutableStateOf(TEMPLATES.last()) }
    var text by remember { mutableStateOf("") }
    var draft by remember { mutableStateOf<JsonObject?>(null) } // EMPTY: the form by hand
    val ops = rememberOps(client)
    val shown = draft
    if (shown != null) return ReviewDialog(client, view, shown, ops.problem, { draft = null }, onDismiss, onMade)
    Dialog(
        "New agent",
        onDismiss,
        width = 640.dp,
        buttons = {
            Btn(
                "Enter manually",
                {
                    ops.problem = null
                    draft = EMPTY
                },
                Modifier.flushStart(),
                kind = Kind.Quiet,
                enabled = !ops.busy,
            )
            Spacer(Modifier.weight(1f))
            Btn("Cancel", onDismiss)
            Btn(
                if (ops.busy) "Preparing…" else "Next",
                {
                    // without a draft the form still opens, with the words as the instructions and why it is empty
                    ops.run("agent.draft", args("text" to text.trim())) { draft = it }
                        .invokeOnCompletion {
                            if (ops.problem != null) draft = args("instructions" to text.trim())
                        }
                },
                kind = Kind.Primary,
                enabled = text.isNotBlank() && !ops.busy,
            )
        },
    ) {
        for (row in TEMPLATES.chunked(if (isPhone()) 1 else 2)) Row(
            horizontalArrangement = Arrangement.spacedBy(Space.s8)
        ) {
            for (t in row) ChoiceCard(
                t.title,
                t.sub,
                t === picked,
                Modifier.weight(1f),
                lead = { Icon(t.icon, 16.dp, C.fg3) },
            ) {
                // words the owner wrote stay: only an untouched template's are replaced
                if (text.isBlank() || TEMPLATES.any { it.text == text }) text = t.text
                picked = t
            }
        }
        Input(
            text,
            { text = it },
            label = "Description",
            lines = 4,
            placeholder = "Every Monday at 09:00, collects news about competitors and writes a one-page summary",
        )
        DialogText(
            "Clark drafts the settings from the description. You review them before the agent is created.",
            C.fg4,
        )
    }
}

/** Every field of the draft, to change; Create makes the Agent, then its triggers one by one. */
@Composable
private fun ReviewDialog(
    client: UiClient,
    view: JsonObject,
    draft: JsonObject,
    undrafted: String?,
    onBack: () -> Unit,
    onDismiss: () -> Unit,
    onMade: (String) -> Unit,
) {
    val ops = rememberOps(client)
    var name by remember { mutableStateOf(draft.str("name").orEmpty()) }
    var team by remember { mutableStateOf(draft.str("group").orEmpty()) }
    var prompt by remember { mutableStateOf(draft.str("instructions").orEmpty()) }
    var triggers by remember { mutableStateOf(draft.rows("triggers")) }
    var perms by remember {
        mutableStateOf(
            triggerNeeds(null, draft.rows("triggers"))
                .let { withPerm(it, "web", JsonPrimitive(draft.flag("web"))) }
                .let { withPerm(it, "approval", JsonArray(strings(draft, "approvals").map(::JsonPrimitive))) }
        )
    }
    var model by remember { mutableStateOf(clarksModel(view)) }
    var slug by remember { mutableStateOf(draft.str("slug")) } // null: made from the name
    var copy by remember { mutableStateOf("") }
    var on by remember { mutableStateOf(true) }
    var failed by remember { mutableStateOf<List<String>>(emptyList()) }
    var made by remember { mutableStateOf<String?>(null) }
    // The source's whole view: null while it loads, so Create waits instead of copying nothing.
    val source = if (copy.isEmpty()) null else watched(client, "agent", args("slug" to copy), fresh = true) { it }
    val catalog = watched(client, "catalog") { it }
    val connections = watchedAs<ConnectionsView>(client, "connections")
    val devices = watched(client, "devices") { it }?.rows("devices").orEmpty()
    val tools = rememberTools(ops, null, null)
    fun words(t: JsonObject) =
        specWords(
            t.str("kind"),
            t.obj("spec") ?: EMPTY,
            devices.associate { it.str("id").orEmpty() to it.str("name").orEmpty() },
        )
    val id = slug ?: slugOf(name)

    /** The rest of the triggers, one after the other; the Agent stays whatever becomes of them. */
    fun add(slug: String, rest: List<JsonObject>) {
        val t = rest.firstOrNull()
        if (t == null) {
            made = slug
            if (failed.isEmpty()) onMade(slug)
            return
        }
        ops.run("trigger.add", args("agent" to slug, "kind" to t.str("kind"), "spec" to t.obj("spec")))
            .invokeOnCompletion { thrown ->
                if (thrown == null) {
                    ops.problem?.let { failed = failed + "${words(t).first}: $it" }
                    ops.problem = null
                    add(slug, rest.drop(1))
                }
            }
    }
    fun create() =
        ops.run(
            "agent.add",
            args(
                "slug" to id,
                "values" to
                    args(
                        // off until a model is set: it could not run a task
                        "enabled" to (on && model.isNotEmpty()),
                        "name" to name.trim(),
                        "system_prompt" to prompt,
                        "model" to modelPair(model),
                        "group" to team.ifEmpty { null },
                        "permissions" to copied(source?.obj("agent")?.obj("permissions"), perms),
                    ),
            ),
        ) {
            add(id, triggers)
        }
    made?.let { slug ->
        if (failed.isNotEmpty())
            return Dialog(
                "Agent created, but not all of its triggers",
                { onMade(slug) },
                buttons = { Btn("Open agent", { onMade(slug) }, kind = Kind.Primary) },
            ) {
                DialogText("${name.trim()} does not start for the triggers below. Add them on its Triggers tab.")
                for (f in failed) Text(f, style = T.bodySm, color = C.warn)
            }
    }
    Dialog(
        "Review the new agent",
        { if (!ops.busy) onDismiss() }, // leaving now would drop the triggers still to be created
        width = 640.dp,
        buttons = {
            Btn("Back", onBack, enabled = !ops.busy)
            Btn(
                if (on && model.isNotEmpty()) "Create and turn on" else "Create agent",
                { create() },
                kind = Kind.Primary,
                enabled = !ops.busy && name.isNotBlank() && id.isNotEmpty() && (copy.isEmpty() || source != null),
            )
        },
    ) {
        if (undrafted != null)
            DialogText("No draft was created: ${undrafted.trimEnd('.')}. Enter the settings below.", C.warn)
        val phone = isPhone()
        val nameField = @Composable { m: Modifier -> Input(name, { name = it }, m, label = "Name") }
        val teamField =
            @Composable { m: Modifier ->
                SelectField(team, teamOptions(view), { team = it }, m, label = "Team", placeholder = "None")
            }
        if (phone) {
            nameField(Modifier)
            teamField(Modifier)
        } else
            Row(horizontalArrangement = Arrangement.spacedBy(Space.s12)) {
                nameField(Modifier.weight(1f))
                teamField(Modifier.weight(1f))
            }
        Input(prompt, { prompt = it }, label = "Instructions", lines = 5)
        FormPart("Triggers", help = "More triggers can be added on the agent’s Triggers tab.") {
            Column(Modifier.fillMaxWidth()) {
                triggers.forEachIndexed { i, t ->
                    val (what, sub) = words(t)
                    PermLine(what, triggerLacks(perms, t) ?: sub.ifBlank { null }, I.clock, first = i == 0) {
                        Btn(
                            "Remove",
                            { triggers = triggers - t },
                            Modifier.flushEnd(),
                            kind = Kind.QuietDanger,
                            size = BtnSize.Row,
                        )
                    }
                }
                if (triggers.isEmpty())
                    Text("None: it starts when you or another agent gives it a task.", style = T.bodySm, color = C.fg4)
            }
        }
        FormPart("Permissions") {
            Column(Modifier.fillMaxWidth(), verticalArrangement = Arrangement.spacedBy(Space.s10)) {
                PermRow("Web search", perms.flag("web"), note = "Searches the web and reads pages.", first = true) {
                    perms = withPerm(perms, "web", JsonPrimitive(it))
                }
                @Composable
                fun pills(key: String, title: String, all: List<Pair<String, String>>) {
                    if (all.isEmpty()) return
                    FormPart(title) {
                        ChoiceSet(all, strings(perms, key).toSet()) {
                            perms = withPerm(perms, key, JsonArray(it.map(::JsonPrimitive)))
                        }
                    }
                }
                val needs = triggerNeeds(null, triggers) ?: EMPTY // listed also when deselected, to select again
                fun all(key: String, known: List<Pair<String, String>>) =
                    known +
                        ((strings(needs, key) + strings(perms, key)).distinct() - known.map { it.first }.toSet()).map {
                            it to it
                        }
                pills(
                    "google_accounts",
                    "Google accounts",
                    all("google_accounts", connections?.google.orEmpty().map { it.email to it.email }),
                )
                pills(
                    "devices",
                    "Device use",
                    all("devices", devices.map { it.str("id").orEmpty() to it.str("name").orEmpty() }),
                )
                pills("mcp", "MCP servers", all("mcp", connections?.mcp.orEmpty().map { it.name to it.name }))
                // from a file trigger; other folders are added on the Agent's page
                pills("paths", "Folders", all("paths", emptyList()))
                if (perms.flag("health") || needs.flag("health"))
                    PermRow(
                        "Health data",
                        perms.flag("health"),
                        note = "The data is sent to the provider of its model.",
                    ) {
                        perms = withPerm(perms, "health", JsonPrimitive(it))
                    }
            }
        }
        FormPart("Approval policy", help = "A selected action waits for your approval each time.") {
            ApprovalPolicy(tools, strings(perms, "approval"), anyway = true) {
                perms = withPerm(perms, "approval", JsonArray(it.map(::JsonPrimitive)))
            }
        }
        SelectField(
            model,
            (listOf("" to "No model") +
                    listOfNotNull(model.takeIf(String::isNotEmpty)?.let { it to listedName(catalog, it) }) +
                    modelChoices(catalog))
                .distinctBy { it.first },
            { model = it },
            label = if (model.isNotEmpty() && model == clarksModel(view)) "Model (same as Clark)" else "Model",
            placeholder = "No model",
        )
        PermRow(
            "Turn on after creation",
            on && model.isNotEmpty(),
            note = if (model.isEmpty()) "An agent without a model cannot run." else null,
        ) {
            on = it
        }
        Fold("Advanced", open = name.isNotBlank() && id.isEmpty()) {
            Column(verticalArrangement = Arrangement.spacedBy(Space.s12)) {
                Input(
                    id,
                    { slug = it.ifEmpty { null } },
                    label = "Identifier (lowercase letters, digits and hyphens; permanent)",
                    mono = true,
                )
                SelectField(
                    copy,
                    listOf("" to "None") +
                        view.rows("agents").map { it.str("slug").orEmpty() to it.str("name").orEmpty() },
                    { copy = it },
                    label = "Copy permissions from",
                    placeholder = "None",
                )
            }
        }
        if (name.isNotBlank() && id.isEmpty())
            DialogText("The name has no Latin letter or digit: enter an identifier under Advanced.", C.warn)
        ProblemLine(ops.problem)
    }
}

/** The permissions of the Agent copied from, with the form's own added: a list is joined, a switch or a level wins. */
internal fun copied(from: JsonObject?, form: JsonObject): JsonObject {
    if (from == null) return form
    val out = from.toMutableMap()
    for ((k, v) in form) out[k] =
        if (v is JsonArray) JsonArray(((from[k] as? JsonArray).orEmpty() + v).distinct()) else v
    return JsonObject(out)
}
