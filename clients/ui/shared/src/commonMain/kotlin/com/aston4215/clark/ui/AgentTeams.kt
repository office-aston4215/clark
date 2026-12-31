package com.aston4215.clark.ui

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.key
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.unit.dp
import kotlinx.serialization.json.JsonObject

// The teams (Core's groups): each with its manager and members; add, edit, remove (E-18).

/** "3 agents · 1 team", the page's and an Agent's subtitle. */
internal fun agentCounts(view: JsonObject) =
    "${plural(view.rows("agents").size, "agent")} · ${plural(view.rows("groups").size, "team")}"

internal fun teamOptions(view: JsonObject) =
    listOf("" to "None") + view.rows("groups").map { it.str("name").orEmpty() to it.str("name").orEmpty() }

private fun agentNames(view: JsonObject) =
    view.rows("agents").map { it.str("slug").orEmpty() to it.str("name").orEmpty() }

@Composable
internal fun TeamsDialog(client: UiClient, view: JsonObject, onDismiss: () -> Unit) {
    var editing by remember { mutableStateOf<JsonObject?>(null) } // EMPTY: a new one
    val names = agentNames(view).toMap()
    val about = view.rows("agents").associate { it.str("slug") to it.str("description") }
    val teams = view.rows("groups")
    Dialog("Teams", onDismiss, width = 560.dp, buttons = { Btn("Done", onDismiss, kind = Kind.Primary) }) {
        DialogText("A team groups agents under a shared duty. Its manager coordinates the work.")
        for (g in teams) key(g.str("name")) {
            val manager = g.str("manager")
            val members = strings(g, "members")
            Glass(Modifier.fillMaxWidth()) {
                Row(
                    verticalAlignment = Alignment.CenterVertically,
                    horizontalArrangement = Arrangement.spacedBy(Space.s10),
                ) {
                    Text(g.str("name").orEmpty(), style = T.label, color = C.fg)
                    Text(plural(members.size, "agent"), style = T.meta, color = C.fg3)
                    Spacer(Modifier.weight(1f))
                    Btn("Edit", { editing = g })
                }
                g.str("duty")?.ifBlank { null }?.let { Text(it, style = T.meta, color = C.fg3) }
                Column(Modifier.padding(top = Space.s6)) {
                    // the manager first; it need not be a member
                    val shown = (listOfNotNull(manager) + members).distinct()
                    shown.forEachIndexed { i, s ->
                        PermLine(names[s] ?: s, about[s]?.ifBlank { null }, first = i == 0) {
                            if (s == manager) Tag("Manager")
                        }
                    }
                    if (shown.isEmpty()) Empty("No agents in this team.")
                }
            }
        }
        if (teams.isEmpty()) Empty("There are no teams.")
        Btn("New team", { editing = EMPTY }, icon = I.plus)
    }
    editing?.let { TeamDialog(client, view, it) { editing = null } }
}

/** One team's name, duty, manager and members; [team] is empty for a new one. */
@Composable
private fun TeamDialog(client: UiClient, view: JsonObject, team: JsonObject, onDone: () -> Unit) {
    val ops = rememberOps(client)
    var old by remember { mutableStateOf(team.str("name")) } // as Core has it now, so that Save can be tried again
    val had = remember { strings(team, "members").toSet() }
    var name by remember { mutableStateOf(old.orEmpty()) }
    var duty by remember { mutableStateOf(team.str("duty").orEmpty()) }
    var manager by remember { mutableStateOf(team.str("manager").orEmpty()) }
    var members by remember { mutableStateOf(had) }
    var removing by remember { mutableStateOf(false) }

    /** An Agent is in one team: joining this one leaves its other. One write after the other, stopping at a refusal. */
    fun move(rest: List<Pair<String, String>>) {
        val (slug, to) = rest.firstOrNull() ?: return onDone()
        ops.run("agent.edit", args("slug" to slug, "values" to args("group" to to))) { move(rest.drop(1)) }
    }
    fun save() {
        val now = name.trim()
        val before = old
        val moves = (members - had).map { it to now } + (had - members).map { it to "" }
        if (before == null)
            ops.run("group.add", args("name" to now, "duty" to duty, "manager" to manager.ifEmpty { null })) {
                old = now
                move(moves)
            }
        else
            ops.run(
                "group.edit",
                args(
                    "name" to before,
                    "new_name" to now.takeIf { it != before },
                    "duty" to duty,
                    "manager" to manager,
                ),
            ) {
                old = now
                move(moves)
            }
    }
    Dialog(
        old ?: "New team",
        onDone,
        width = 520.dp,
        buttons = {
            if (old != null) Btn("Remove team", { removing = true }, Modifier.flushStart(), kind = Kind.QuietDanger)
            Spacer(Modifier.weight(1f))
            Btn("Cancel", onDone)
            Btn(
                if (old == null) "Create team" else "Save",
                ::save,
                kind = Kind.Primary,
                enabled = !ops.busy && name.isNotBlank(),
            )
        },
    ) {
        Input(name, { name = it }, label = "Name")
        Input(duty, { duty = it }, label = "Duty", placeholder = "Handles email and scheduling")
        SelectField(
            manager,
            listOf("" to "None") + agentNames(view),
            { manager = it },
            label = "Manager",
            placeholder = "None",
        )
        FormPart("Members", help = "An agent belongs to one team.") {
            ChoiceSet(agentNames(view), members) { members = it }
        }
        ProblemLine(ops.problem)
    }
    if (removing)
        ConfirmDialog(
            "Remove the $old team?",
            if (had.isEmpty()) "The team has no agents."
            else "Its ${plural(had.size, "agent")} remain, without a team.",
            "Remove team",
            {
                removing = false
                ops.run("group.rm", args("name" to old), toast = "Team removed") { onDone() }
            },
        ) {
            removing = false
        }
}
