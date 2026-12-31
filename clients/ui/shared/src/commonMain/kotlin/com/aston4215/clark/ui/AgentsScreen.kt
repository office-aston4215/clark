package com.aston4215.clark.ui

import androidx.compose.animation.AnimatedContent
import androidx.compose.animation.AnimatedVisibility
import androidx.compose.animation.expandVertically
import androidx.compose.animation.fadeIn
import androidx.compose.animation.fadeOut
import androidx.compose.animation.shrinkVertically
import androidx.compose.animation.togetherWith
import androidx.compose.foundation.background
import androidx.compose.foundation.horizontalScroll
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.RowScope
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.offset
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.relocation.BringIntoViewRequester
import androidx.compose.foundation.relocation.bringIntoViewRequester
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.runtime.withFrameNanos
import androidx.compose.ui.Alignment
import androidx.compose.ui.ExperimentalComposeUiApi
import androidx.compose.ui.Modifier
import androidx.compose.ui.backhandler.BackHandler
import androidx.compose.ui.draw.clip
import androidx.compose.ui.draw.drawBehind
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.text.SpanStyle
import androidx.compose.ui.text.buildAnnotatedString
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.text.withStyle
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.em
import kotlinx.serialization.json.JsonObject

/** `provider/model` as the pair agent.edit takes; null when the text is not one (the server checks the provider). */
fun modelPair(text: String): JsonObject? {
    val (provider, model) =
        text.trim().split("/", limit = 2).takeIf { it.size == 2 && it.all(String::isNotBlank) } ?: return null
    return args("provider" to provider, "model" to model)
}

/** The agents view's Agents by group name ("" = ungrouped first, then the groups by name). */
fun byGroup(view: JsonObject): List<Pair<String, List<JsonObject>>> =
    view.rows("agents").groupBy { it.str("group").orEmpty() }.toSortedMap().toList()

/** A slug from a name the owner typed: lowercase letters, digits, - and _. */
fun slugOf(name: String): String = name.trim().lowercase().replace(Regex("[^a-z0-9_-]+"), "-").trim('-')

/** What an Agent does now or did last; while an approval waits it is that request, in words. */
internal fun activityWords(a: JsonObject): String =
    a.str("activity").orEmpty().let {
        if (a.str("state") == "needs_you") "Waiting for approval: ${summarySentence(it)}" else it
    }

/** "now" within a minute, else "14:04" today or "Dec 19". */
fun lastLabel(iso: String?): String =
    when {
        iso == null -> "—"
        (secondsSince(iso) ?: Long.MAX_VALUE) < 60 -> "now"
        else -> shortWhen(iso)
    }

private enum class Tab(val label: String) {
    Tasks("Tasks"),
    Approvals("Approvals"),
    Usage("Usage"),
    Triggers("Triggers"),
    Model("Model"),
    Settings("Settings"),
    Sessions("Sessions"), // the phone's
}

/** An open detail: the Agent, the tab to start on and the task picked in it. */
private data class At(val slug: String, val tab: Tab? = null, val task: String? = null)

private val WIDE_TABS = Tab.entries - Tab.Sessions
private val PHONE_TABS: List<Tab> = Tab.entries // Windows' order, then Sessions

/**
 * The Agents page (Windows: boards W-20e and d1 to d9; the phone: AgentsPhone, AgentDetailPhone): the Agents, one
 * Agent's tabs. [openSlug] and [openTab] (the tab's index in Tasks, Approvals, Usage, Triggers, Model, Settings, then
 * the phone's Sessions) open a detail at once; [newAgent] opens the New agent dialog.
 */
@Composable
fun AgentsScreen(client: UiClient, openSlug: String? = null, openTab: Int? = null, newAgent: Boolean = false) {
    // Windows: the aurora is faint behind the orbs. Pages crossfade: put back only this
    // page's value.
    if (!isPhone())
        DisposableEffect(Unit) {
            stripLight.value = BEHIND_ORBS
            onDispose { if (stripLight.value == BEHIND_ORBS) stripLight.value = 1f }
        }
    var open by remember { mutableStateOf(openSlug?.let { At(it, openTab?.let(Tab.entries::get)) }) }
    AnimatedContent(
        open,
        transitionSpec = { fadeIn(Motion.spec(Motion.PANEL)) togetherWith fadeOut(Motion.spec(Motion.PAGE)) },
    ) { shown ->
        if (shown != null) AgentDetail(client, shown, { open = null }) { open = it }
        else AgentList(client, newAgent) { open = At(it) }
    }
}

// ---- the list

@Composable
private fun AgentList(client: UiClient, newAgent: Boolean, onOpen: (String) -> Unit) {
    val view = watched(client, "agents") { it }
    val phone = isPhone()
    val bones = loadingBones(view, client, "agents")
    var adding by remember { mutableStateOf(newAgent) }
    var teams by remember { mutableStateOf(false) }
    var searching by remember { mutableStateOf(false) }
    var query by remember { mutableStateOf("") }
    val agents = view?.rows("agents").orEmpty()
    val stats =
        if (view == null) emptyList()
        else
            listOf(
                Stat(agents.count { it.str("state") == "running" }.toString(), "running"),
                Stat(agents.count { it.str("state") == "needs_you" }.toString(), "needs you", C.warn),
                Stat(agents.sumOf { it.int("today") }.toString(), "tasks today"),
            )
    val subtitle = view?.let(::agentCounts)
    // Windows (W-20e, D-FQ): the orbs; the card grid when they cannot be placed. Searching is the phone's.
    if (!phone && (agents.isNotEmpty() || bones != null))
        Box(Modifier.fillMaxSize()) {
            val drawn =
                if (view != null) AgentOrbs(view, onOpen)
                else {
                    bones?.AgentOrbs()
                    true
                }
            // No scroll over the orbs: what lies under the column stays clickable.
            Column(Modifier.fillMaxSize().padding(start = Space.s28, end = Space.s28, top = Space.s22)) {
                PageHeader("Agents", subtitle, stats, bones = bones) {
                    Btn("New agent", { adding = true })
                    Btn("Teams", { teams = true })
                }
                Stale(client, "agents")
                if (view != null && !drawn)
                    Column(Modifier.weight(1f).verticalScroll(rememberScrollState())) {
                        WideList(byGroup(view), onOpen) { adding = true }
                    }
            }
        }
    else
        PageColumn {
            PageHeader("Agents", subtitle, stats, bones = bones) {
                Btn("Teams", { teams = true })
                if (phone)
                    IconBtn(
                        I.search,
                        "Search",
                        {
                            searching = !searching
                            query = ""
                        },
                        size = 44.dp,
                        color = C.fg3,
                    )
            }
            Stale(client, "agents")
            AnimatedVisibility(
                searching,
                enter = expandVertically(Motion.spec(Motion.PANEL)) + fadeIn(Motion.spec(Motion.PANEL)),
                exit = shrinkVertically(Motion.spec(Motion.PAGE)) + fadeOut(Motion.spec(Motion.PAGE)),
            ) {
                Input(query, { query = it }, placeholder = "Search agents", field = Field.Search)
            }
            Loaded(view, client, "agents", skeleton = { AgentPhoneList() }) { v ->
                val q = query.trim().lowercase()
                val shown =
                    byGroup(v)
                        .map { (g, list) ->
                            g to
                                list.filter {
                                    q.isEmpty() ||
                                        "${it.str("name")} ${it.str("slug")} ${it.str("description")}"
                                            .lowercase()
                                            .contains(q)
                                }
                        }
                        .filter { it.second.isNotEmpty() || q.isEmpty() }
                if (q.isNotEmpty() && shown.isEmpty()) Empty("No agent matches \"${query.trim()}\".")
                else if (phone) PhoneList(shown, onOpen) { adding = true }
                else WideList(shown, onOpen) { adding = true }
            }
        }
    if (adding && view != null)
        NewAgentDialog(client, view, { adding = false }) {
            adding = false
            onOpen(it)
        }
    if (teams && view != null) TeamsDialog(client, view) { teams = false }
}

private fun groupTitle(name: String) = name.ifEmpty { "No team" }

/** Windows (W-20): a caps label and count per group over a 4-column grid of 176-high cards; New agent last. */
@Composable
private fun WideList(groups: List<Pair<String, List<JsonObject>>>, onOpen: (String) -> Unit, onNew: () -> Unit) {
    Column(Modifier.padding(top = Space.s14), verticalArrangement = Arrangement.spacedBy(Space.s24)) {
        if (groups.isEmpty()) NewCard(onNew)
        groups.forEachIndexed { gi, (name, list) ->
            Column(verticalArrangement = Arrangement.spacedBy(Space.s10)) {
                Row(
                    Modifier.onAurora(),
                    horizontalArrangement = Arrangement.spacedBy(Space.s8),
                    verticalAlignment = Alignment.Bottom,
                ) {
                    Text(
                        groupTitle(name).uppercase(),
                        style = T.meta.copy(fontWeight = FontWeight.Medium, letterSpacing = 0.06.em),
                        color = C.fg3,
                    )
                    Text(list.size.toString(), style = T.meta, color = C.fg4)
                }
                val cells: List<JsonObject?> =
                    list + if (gi == groups.lastIndex) listOf(null) else emptyList() // null: New agent
                for (row in cells.chunked(4)) Row(horizontalArrangement = Arrangement.spacedBy(Space.s14)) {
                    for (a in row) Box(Modifier.weight(1f)) {
                        if (a == null) NewCard(onNew) else AgentCard(a) { onOpen(a.str("slug").orEmpty()) }
                    }
                    repeat(4 - row.size) { Spacer(Modifier.weight(1f)) }
                }
            }
        }
    }
}

@Composable
private fun AgentCard(a: JsonObject, onClick: () -> Unit) {
    val problems = strings(a, "problems")
    val look = agentLook(a.str("state"), problems.isNotEmpty(), a.str("until"))
    Column(
        Modifier.fillMaxWidth()
            .height(176.dp)
            .glass()
            .pressRow(onClick, RoundedCornerShape(Radius.card))
            .padding(horizontal = Space.s18, vertical = Space.s16)
    ) {
        Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(Space.s8)) {
            Dot(look.dot, halo = look.halo)
            Text(
                a.str("name").orEmpty(),
                style = T.label,
                color = C.fg,
                maxLines = 1,
                overflow = TextOverflow.Ellipsis,
                modifier = Modifier.weight(1f),
            )
            Text(look.word, style = T.meta, color = look.color, maxLines = 1)
        }
        Text(
            a.str("description").orEmpty(),
            style = T.meta,
            color = C.fg4,
            maxLines = 1,
            overflow = TextOverflow.Ellipsis,
            modifier = Modifier.padding(top = Space.s4),
        )
        Text(
            problems.joinToString(" · ").ifEmpty { activityWords(a) },
            style = T.bodySm,
            color = C.fg,
            maxLines = 2,
            overflow = TextOverflow.Ellipsis,
            modifier = Modifier.padding(top = Space.s12),
        )
        Spacer(Modifier.weight(1f))
        Row(
            Modifier.fillMaxWidth().hairline().padding(top = Space.s10),
            horizontalArrangement = Arrangement.spacedBy(Space.s8),
        ) {
            CardFact("Model", modelName(a.str("model"), short = true), 1.35f)
            CardFact("Today", plural(a.int("today"), "task"), 1f)
            ticking(
                30_000
            ) // "now" keeps time (read here, in the scope that draws it: a card with the same data is skipped)
            CardFact("Last", lastLabel(a.str("last")), 0.8f)
        }
    }
}

@Composable
private fun RowScope.CardFact(label: String, value: String, weight: Float) {
    Column(Modifier.weight(weight)) {
        Text(label, style = T.meta, color = C.fg4)
        Text(value, style = T.meta, color = C.fg, maxLines = 1, overflow = TextOverflow.Ellipsis)
    }
}

@Composable
private fun NewCard(onClick: () -> Unit) {
    Column(
        Modifier.fillMaxWidth()
            .height(176.dp)
            .clip(RoundedCornerShape(Radius.card))
            .background(Color.Black.copy(alpha = 0.35f))
            .dashed(Radius.card)
            .pressRow(onClick, RoundedCornerShape(Radius.card)),
        horizontalAlignment = Alignment.CenterHorizontally,
        verticalArrangement = Arrangement.spacedBy(Space.s8, Alignment.CenterVertically),
    ) {
        Icon(I.plus, 16.dp, C.fg3)
        Text("New agent", style = T.bodySm, color = C.fg3)
    }
}

/** The phone (AgentsPhone): a glass section per group, 52-high rows with a chevron; New agent under them. */
@Composable
private fun PhoneList(groups: List<Pair<String, List<JsonObject>>>, onOpen: (String) -> Unit, onNew: () -> Unit) {
    Column(verticalArrangement = Arrangement.spacedBy(Space.s12)) {
        for ((name, list) in groups) Section(groupTitle(name), meta = list.size.toString()) {
            list.forEachIndexed { i, a ->
                val problems = strings(a, "problems")
                val look = agentLook(a.str("state"), problems.isNotEmpty(), a.str("until"))
                val sub =
                    listOf(
                            a.str("description").orEmpty(),
                            problems.joinToString(" · ").ifEmpty { activityWords(a) },
                        )
                        .filter(String::isNotBlank)
                        .joinToString(" · ")
                ListRow(
                    a.str("name").orEmpty(),
                    sub,
                    look.dot,
                    first = i == 0,
                    minHeight = 52.dp,
                    onClick = { onOpen(a.str("slug").orEmpty()) },
                ) {
                    Trail(look.word, look.color)
                }
            }
        }
        Btn("New agent", onNew, icon = I.plus)
    }
}

// ---- one Agent

/** Turns an Agent on and off; Core has none. It says what was sent until Clark answers, and goes back when refused. */
@Composable
private fun OnOff(ops: OpRunner, slug: String, a: JsonObject) {
    if (a.flag("human_channel")) return
    val enabled = remember(slug) { Draft(a.flag("enabled")) }
    LaunchedEffect(a) { enabled.view(a.flag("enabled")) }
    val on = enabled.shown
    Btn(
        if (enabled.saving) (if (on) "Turning on…" else "Turning off…") else if (on) "Turn off" else "Turn on",
        enabled = !enabled.saving,
        onClick = {
            ops.save(
                enabled,
                !on,
                "agent.edit",
                args("slug" to slug, "values" to args("enabled" to !on)),
                toast = if (on) "Turned off" else "Turned on",
            )
        },
    )
}

@OptIn(ExperimentalComposeUiApi::class)
@Composable
private fun AgentDetail(client: UiClient, at: At, onBack: () -> Unit, onOpen: (At) -> Unit) {
    val slug = at.slug
    BackHandler(onBack = onBack) // the phone's Back leaves the detail for the list, not the page
    val view = watched(client, "agent", args("slug" to slug)) { it }
    val ops = rememberOps(client)
    val phone = isPhone()
    var tab by remember { mutableStateOf(at.tab ?: Tab.Tasks) }
    fun pick(t: Tab) {
        tab = t
        ops.problem = null
    } // a refusal belongs to the tab it came from
    var removing by remember { mutableStateOf(false) }
    val a = view?.obj("agent")
    val bones = loadingBones(view, client, "agent")
    val name = a?.str("name") ?: slug
    val problems = a?.let { strings(it, "problems") }.orEmpty()
    val look = agentLook(a?.str("state"), problems.isNotEmpty(), a?.str("until"))
    val problem = ops.problem ?: problems.joinToString(" · ").ifEmpty { null }
    val open = taskTree(view?.rows("tasks").orEmpty()).count { (t, depth) -> depth == 0 && t.str("closed_at") == null }
    if (phone)
        Column(Modifier.fillMaxSize()) {
            Row(
                Modifier.height(56.dp).padding(start = Space.s6, end = Space.s10),
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(Space.s4),
            ) {
                IconBtn(I.back, "Back", onBack, size = 44.dp, color = C.fg3)
                Column(Modifier.weight(1f).onAurora()) {
                    Text(name, style = T.pageTitle, color = C.fg, maxLines = 1, overflow = TextOverflow.Ellipsis)
                    if (bones != null) bones.Line(96.dp, modifier = Modifier.semanticsLabel("Loading"))
                    else
                        Text(
                            listOfNotNull(a?.str("group"), plural(open, "task")).joinToString(" · "),
                            style = T.meta,
                            color = C.fg4,
                        )
                }
                if (a != null && look.halo) Tag(look.word, look.color, border = look.color.copy(alpha = 0.4f))
                if (a != null) OnOff(ops, slug, a)
            }
            // a problem is said under the tabs
            if (bones != null) bones.Line(240.dp, 16.dp, Modifier.padding(start = Space.s16, bottom = Space.s10))
            else if (a != null && problems.isEmpty())
                Text(
                    activityWords(a).ifEmpty { a.str("description").orEmpty() },
                    style = T.bodySm,
                    color = C.fg3,
                    maxLines = 1,
                    overflow = TextOverflow.Ellipsis,
                    modifier = Modifier.padding(start = Space.s16, end = Space.s16, bottom = Space.s10).onAurora(0.dp),
                )
            PhoneTabs(tab, a?.int("asks") ?: 0, ::pick)
            Column(
                Modifier.weight(1f)
                    .verticalScroll(rememberScrollState())
                    .padding(start = Space.s16, end = Space.s16, top = Space.s12, bottom = Space.s16),
                verticalArrangement = Arrangement.spacedBy(Space.s12),
            ) {
                ProblemLine(problem)
                Stale(client, "agent")
                Loaded(view, client, "agent", skeleton = { TabBones(tab, phone) }) { v ->
                    TabContent(tab) { t ->
                        Column(verticalArrangement = Arrangement.spacedBy(Space.s12)) {
                            TabBody(t, client, ops, slug, v) { removing = true }
                        }
                    }
                }
            }
        }
    else DetailWide(client, ops, at, view, tab, ::pick, onBack, onOpen) { removing = true }
    if (removing)
        Dialog(
            "Remove $name?",
            { removing = false },
            buttons = {
                Btn("Cancel", { removing = false })
                Btn(
                    "Remove agent",
                    {
                        removing = false
                        ops.run("agent.rm", args("slug" to slug), toast = "Agent removed") { onBack() }
                    },
                    kind = Kind.Danger,
                    enabled = !ops.busy,
                )
            },
        ) {
            DialogText(
                "$name and its triggers are removed, with the triggers' secrets, and no Agent routes to it any more. This cannot be undone."
            )
        }
}

/** One Agent on Windows (boards d1 to d9): its orb, what it does now, its tabs. */
@Composable
private fun DetailWide(
    client: UiClient,
    ops: OpRunner,
    at: At,
    view: JsonObject?,
    tab: Tab,
    pick: (Tab) -> Unit,
    onBack: () -> Unit,
    onOpen: (At) -> Unit,
    onRemove: () -> Unit,
) {
    val shell = LocalShell.current
    val list = watched(client, "agents") { it }
    val lists = rememberOps(client)
    val a = view?.obj("agent")
    val problems = a?.let { strings(it, "problems") }.orEmpty()
    val bones = loadingBones(view, client, "agent")
    val asks = a?.int("asks") ?: 0
    val stamp: Any = view?.let(::workStamp) ?: Unit
    var task by remember(at) { mutableStateOf(at.task) }
    Column(Modifier.fillMaxSize().padding(start = Space.s28, end = Space.s28, top = Space.s22, bottom = Space.s28)) {
        Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(Space.s12)) {
            Row(
                Modifier.press(onClick = onBack).onAurora(),
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(Space.s6),
            ) {
                Icon(I.back, 14.dp, C.fg)
                Text("Agents", style = T.pageTitle, color = C.fg)
            }
            Text(list?.let(::agentCounts).orEmpty(), style = T.bodySm, color = C.fg4)
        }
        Row(
            Modifier.padding(top = Space.s12),
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(Space.s20),
        ) {
            val still = shellState().first || Motion.reduced.value
            Orb(orbState(a?.str("state"), problems.isNotEmpty()), 96.dp, rememberClock(still))
            Column(Modifier.weight(1f).onAurora()) {
                Row(verticalAlignment = Alignment.Bottom, horizontalArrangement = Arrangement.spacedBy(Space.s12)) {
                    Text(
                        a?.str("name") ?: at.slug,
                        style = T.display1,
                        color = C.fg,
                        maxLines = 1,
                        overflow = TextOverflow.Ellipsis,
                        modifier = Modifier.weight(1f, fill = false).alignByBaseline(),
                    )
                    val look = agentLook(a?.str("state"), problems.isNotEmpty(), a?.str("until"))
                    if (a != null)
                        Text(
                            look.word,
                            style = T.bodySm,
                            color = look.color,
                            modifier = Modifier.alignByBaseline(),
                        )
                    a?.str("group")?.let {
                        Text(it, style = T.bodySm, color = C.fg4, modifier = Modifier.alignByBaseline())
                    }
                }
                if (bones != null) bones.Line(240.dp, 16.dp, Modifier.semanticsLabel("Loading"))
                else
                    Text(
                        problems.joinToString(" · ").ifEmpty {
                            a?.let(::activityWords).orEmpty().ifEmpty { a?.str("description").orEmpty() }
                        },
                        style = T.bodySm,
                        color = if (problems.isEmpty()) C.fg3 else C.dangerFg,
                        maxLines = 1,
                        overflow = TextOverflow.Ellipsis,
                    )
            }
            if (a != null && !a.flag("human_channel")) {
                OnOff(ops, at.slug, a)
                DangerPill("Remove", onRemove)
            }
        }
        Box(Modifier.padding(top = Space.s10)) {
            Tabs(
                WIDE_TABS.map { it.label },
                WIDE_TABS.indexOf(tab),
                { pick(WIDE_TABS[it]) },
                counts = WIDE_TABS.map { if (it == Tab.Approvals) asks else 0 },
            )
            if (tab == Tab.Model)
                Row(
                    Modifier.align(Alignment.TopEnd).offset(y = (-4).dp),
                    verticalAlignment = Alignment.CenterVertically,
                    horizontalArrangement = Arrangement.spacedBy(Space.s10),
                ) {
                    ListsRead(client, lists)
                }
        }
        ProblemLine(ops.problem ?: lists.problem.takeIf { tab == Tab.Model })
        Stale(client, "agent")
        Box(Modifier.weight(1f).padding(top = if (ops.problem == null) Space.s18 else Space.s8)) {
            Loaded(view, client, "agent", skeleton = { TabBones(tab, false) }) { v ->
                TabContent(tab) { t ->
                    when (t) {
                        Tab.Tasks ->
                            TasksBoard(ops, at.slug, v, stamp, task, { pick(Tab.Approvals) }) { slug, id ->
                                onOpen(At(slug, Tab.Tasks, id))
                            }
                        Tab.Approvals ->
                            ApprovalsBoard(ops, at.slug, a?.str("name").orEmpty(), stamp) {
                                task = it
                                pick(Tab.Tasks)
                            }
                        Tab.Usage -> UsageBoard(ops, at.slug, a?.obj("model")?.let(::modelId), stamp)
                        Tab.Triggers -> TriggersTab(client, ops, at.slug, v)
                        Tab.Model ->
                            ModelBoard(client, ops, lists, at.slug, v.obj("agent") ?: EMPTY) { shell.go(Page.Settings) }
                        else -> SettingsBoard(client, ops, at.slug, v, list)
                    }
                }
            }
        }
    }
}

@Composable
private fun PhoneTabs(selected: Tab, asks: Int, onSelect: (Tab) -> Unit) {
    val seen = remember { BringIntoViewRequester() } // the tabs are wider than the phone
    LaunchedEffect(selected) {
        withFrameNanos {} // a page opened on a late tab has no places before its first frame
        seen.bringIntoView()
    }
    Row(
        Modifier.fillMaxWidth()
            .onAurora()
            .drawBehind {
                edge(Side.Bottom, C.tint3)
            }
            .horizontalScroll(rememberScrollState())
            .padding(horizontal = Space.s16),
        horizontalArrangement = Arrangement.spacedBy(Space.s18),
    ) {
        for (t in PHONE_TABS) {
            val on = t == selected
            Text(
                buildAnnotatedString {
                    append(t.label)
                    if (t == Tab.Approvals && asks > 0) withStyle(SpanStyle(color = C.warn)) { append(" $asks") }
                },
                style = T.body,
                color = fade(if (on) C.fg else C.fg4),
                modifier =
                    (if (on) Modifier.bringIntoViewRequester(seen) else Modifier)
                        .press { onSelect(t) }
                        .drawBehind {
                            if (on) edge(Side.Bottom, C.fg, 2.dp)
                        }
                        .padding(bottom = Space.s10),
            )
        }
    }
}

@Composable
private fun Bones.TabBones(tab: Tab, phone: Boolean) =
    when (tab) {
        Tab.Settings ->
            if (phone) for (n in listOf(4, 4)) Panel(80.dp, meta = 40.dp) { Rows(n, 48.dp) } else AgentSettings()
        Tab.Tasks -> AgentTasks()
        Tab.Sessions -> AgentSessions()
        Tab.Model -> AgentModel()
        Tab.Usage -> AgentUsage()
        Tab.Triggers -> if (phone) Panel(54.dp, meta = 8.dp) { Rows(3, 48.dp, dot = true) } else AgentTriggers()
        Tab.Approvals ->
            if (!phone)
                Panel(48.dp, Modifier.fillMaxSize(), meta = 200.dp, fill = true) { Rows(6, 45.dp, trail = 200.dp) }
            else Panel(64.dp, meta = 8.dp) { Rows(6, 48.dp, dot = true, trail = 100.dp) }
    }

/** A tab's content fades in over the last one's. */
@Composable
private fun TabContent(tab: Tab, content: @Composable (Tab) -> Unit) =
    AnimatedContent(
        tab,
        transitionSpec = { fadeIn(Motion.spec(Motion.PANEL)) togetherWith fadeOut(Motion.spec(Motion.PAGE)) },
    ) {
        content(it)
    }

/** Changes when the Agent's tasks or approvals do, not with a heartbeat: the lists read page by page are read again. */
internal fun workStamp(v: JsonObject): Any =
    v.rows("tasks").map { it.str("id") to it.str("state") } to v.obj("agent")?.str("approvals_seen")

@Composable
private fun TabBody(tab: Tab, client: UiClient, ops: OpRunner, slug: String, v: JsonObject, onRemove: () -> Unit) {
    val stamp = workStamp(v)
    when (tab) {
        Tab.Settings -> {
            SettingsBoard(client, ops, slug, v, watched(client, "agents") { it })
            if (v.obj("agent")?.flag("human_channel") == false)
                DangerPill("Remove agent", onRemove, Modifier.fillMaxWidth())
        }
        Tab.Model -> {
            val lists = rememberOps(client)
            val shell = LocalShell.current
            Row(
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(Space.s10),
            ) {
                ListsRead(client, lists)
            }
            ModelBoard(client, ops, lists, slug, v.obj("agent") ?: EMPTY) { shell.go(Page.Settings) }
            ProblemLine(lists.problem)
        }
        Tab.Triggers -> TriggersTab(client, ops, slug, v)
        Tab.Tasks -> TasksTab(client, ops, v)
        Tab.Sessions -> SessionsTab(ops, slug, v.obj("agent")?.str("name") ?: slug, stamp)
        Tab.Usage -> UsageBoard(ops, slug, v.obj("agent")?.obj("model")?.let(::modelId), stamp)
        Tab.Approvals -> ApprovalsBoard(ops, slug, v.obj("agent")?.str("name") ?: slug, stamp, onTask = null)
    }
}
