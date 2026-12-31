package com.aston4215.clark.ui

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.unit.dp
import kotlinx.serialization.json.JsonArray
import kotlinx.serialization.json.JsonNull
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive

// One Agent's Settings on both widths (E-13, E-113): two columns on Windows, one on the phone.

@Composable
internal fun SettingsBoard(client: UiClient, ops: OpRunner, slug: String, v: JsonObject, list: JsonObject?) {
    val a = v.obj("agent") ?: EMPTY
    val name = a.str("name").orEmpty()
    val saved = a.obj("permissions")
    val draft = remember(slug) { Draft(saved) } // one for the whole object: each write sends all of it
    LaunchedEffect(draft, saved) { draft.view(saved) }
    fun save(next: JsonObject) =
        ops.save(
            draft,
            next,
            "agent.edit",
            args("slug" to slug, "values" to args("permissions" to next)),
            toast = "Saved",
        )
    val tools = rememberTools(ops, slug, saved)
    val first: @Composable () -> Unit = {
        Instructions(ops, slug, a)
        TeamAndDelegation(ops, slug, name, v, list)
        Column(Modifier.onAurora()) {
            Fold("Advanced") {
                Glass(Modifier.fillMaxWidth()) {
                    Workspace(client, ops, slug, a.str("workspace"))
                    PermRow(
                        "Terminal",
                        draft.shown?.flag("bash") == true,
                        draft.saving,
                        "Runs any command on the Main PC, beyond the folders and limits above.",
                    ) {
                        save(withPerm(draft.shown, "bash", JsonPrimitive(it)))
                    }
                }
            }
        }
    }
    val second: @Composable () -> Unit = {
        Section("Permissions", meta = "Saved immediately") {
            PermissionsPanel(client, name, draft, a.flag("human_channel"), ::save)
        }
        Section("Approval policy", meta = "Requires approval") {
            Column(Modifier.padding(top = Space.s4)) {
                ApprovalPolicy(tools, draft.shown?.let { strings(it, "approval") }.orEmpty()) {
                    save(withPerm(draft.shown, "approval", JsonArray(it.map(::JsonPrimitive))))
                }
            }
        }
    }
    if (isPhone()) {
        first()
        second()
    } else
        Row(Modifier.fillMaxSize(), horizontalArrangement = Arrangement.spacedBy(Space.s12)) {
            for (half in listOf(first, second)) Column(
                Modifier.weight(1f).verticalScroll(rememberScrollState()),
                verticalArrangement = Arrangement.spacedBy(Space.s12),
            ) {
                half()
            }
        }
}

@Composable
private fun Instructions(ops: OpRunner, slug: String, a: JsonObject) {
    // The draft resets only when its own saved value changes: the rest of the view must not wipe what the owner types.
    val saved = a.str("system_prompt").orEmpty()
    var text by remember(slug, saved) { mutableStateOf(saved) }
    Section(
        "Instructions",
        Modifier.fillMaxWidth(),
        meta = if (a.str("created_by") == "owner") "Written by you" else "Written by Clark",
    ) {
        Input(text, { text = it }, lines = if (isPhone()) 7 else 9)
        Row(
            Modifier.fillMaxWidth().padding(top = Space.s12),
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(Space.s8),
        ) {
            Text(
                if (text != saved) "Unsaved changes" else "",
                style = T.meta,
                color = C.fg4,
                modifier = Modifier.weight(1f),
            )
            Btn("Cancel", { text = saved }, enabled = text != saved)
            Btn(
                "Save",
                {
                    ops.run(
                        "agent.edit",
                        args("slug" to slug, "values" to args("system_prompt" to text)),
                        toast = "Saved",
                    )
                },
                enabled = text != saved && !ops.busy,
                kind = Kind.Primary,
            )
        }
    }
}

/** The team, and the Agents it delegates to and receives tasks from (Core's routes). */
@Composable
private fun TeamAndDelegation(ops: OpRunner, slug: String, name: String, v: JsonObject, list: JsonObject?) {
    val savedTeam = v.obj("agent")?.str("group").orEmpty()
    val team = remember(slug) { Draft(savedTeam) }
    LaunchedEffect(team, savedTeam) { team.view(savedTeam) }
    var changing by remember { mutableStateOf<Boolean?>(null) } // true: delegates to, false: receives from
    val agents = list?.rows("agents").orEmpty().associate { it.str("slug").orEmpty() to it.str("name").orEmpty() }
    val to = strings(v, "routes_to")
    val from = strings(v, "routes_from")
    fun names(slugs: List<String>) = granted(slugs.map { agents[it] ?: it })
    val manager = list?.rows("groups")?.firstOrNull { it.str("name") == team.shown }?.str("manager")
    Section("Team and delegation", Modifier.fillMaxWidth()) {
        PermLine(
            "Team",
            when {
                team.shown.isEmpty() -> "No team"
                manager == null -> "No manager"
                manager == slug -> "$name is the manager"
                else -> "Manager: ${agents[manager] ?: manager}"
            },
            first = true,
        ) {
            SelectField(
                team.shown,
                list?.let(::teamOptions).orEmpty(),
                {
                    ops.save(
                        team,
                        it,
                        "agent.edit",
                        args("slug" to slug, "values" to args("group" to it)),
                        toast = "Saved",
                    )
                },
                Modifier.width(160.dp),
                placeholder = "None",
            )
        }
        PermLine("Delegates to", names(to)) { Btn("Change", { changing = true }) }
        PermLine("Receives tasks from", names(from)) { Btn("Change", { changing = false }) }
    }
    changing?.let { out ->
        val now = if (out) to else from
        Dialog(
            if (out) "Delegates to" else "Receives tasks from",
            { changing = null },
            width = 520.dp,
            buttons = { Btn("Done", { changing = null }, kind = Kind.Primary) },
        ) {
            DialogText(
                (if (out) "$name can give tasks to the selected agents."
                else "The selected agents can give tasks to $name.") +
                    " Its superior and the agents under it are always included."
            )
            Column {
                val others = agents.filterKeys { it != slug }.toList()
                if (others.isEmpty()) Empty("There is no other agent.")
                others.forEachIndexed { i, (s, n) ->
                    PermRow(n, s in now, first = i == 0) { on ->
                        ops.run(
                            if (on) "route.add" else "route.rm",
                            args("from_slug" to if (out) slug else s, "to_slug" to if (out) s else slug),
                            toast = "Saved",
                            inOrder = true,
                        )
                    }
                }
            }
            ProblemLine(ops.problem)
        }
    }
}

/** The folder on the Main PC the Agent works in; empty: Clark's own for it. */
@Composable
private fun Workspace(client: UiClient, ops: OpRunner, slug: String, saved: String?) {
    var picking by remember { mutableStateOf(false) }
    fun set(path: String?) =
        ops.run(
            "agent.edit",
            args("slug" to slug, "values" to args("workspace" to (path ?: JsonNull))),
            toast = "Saved",
        )
    PermLine("Workspace", saved ?: "Clark’s own folder for this agent", first = true) {
        if (saved != null) Btn("Reset", { set(null) }, enabled = !ops.busy)
        Btn("Change", { picking = true })
    }
    if (picking)
        FolderPicker(
            client,
            {
                picking = false
                set(it)
            },
        ) {
            picking = false
        }
}
