package com.aston4215.clark.ui

import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.FlowRow
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.RowScope
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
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
import androidx.compose.ui.draw.alpha
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.platform.LocalClipboardManager
import androidx.compose.ui.platform.LocalUriHandler
import androidx.compose.ui.semantics.LiveRegionMode
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.heading
import androidx.compose.ui.semantics.liveRegion
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.AnnotatedString
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import kotlinx.serialization.json.JsonElement
import kotlinx.serialization.json.JsonNull
import kotlinx.serialization.json.JsonObject

// One connection (boards W-50a, A-50a): a Google account, or an MCP server.

private const val SEARCH_FROM = 10 // a longer tool list gets a search field

/** The name over its state; [controls] at the right (on the phone: [onOff] in the bar, the rest beside the state). */
@Composable
private fun Head(
    client: UiClient,
    glyph: Glyph,
    brand: Brand?,
    name: String,
    look: Look,
    onOff: (@Composable () -> Unit)? = null,
    controls: @Composable RowScope.() -> Unit = {},
) {
    val state =
        @Composable {
            Row(
                Modifier.semantics { liveRegion = LiveRegionMode.Polite },
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(Space.s8),
            ) {
                Dot(look.dot)
                Text(look.word, style = T.bodySm, color = look.color)
            }
        }
    if (isPhone()) {
        PhoneHead(client, name) {
            if (onOff != null) Box(Modifier.padding(end = Space.s6)) { onOff() }
        } // it ends where the cards do
        Row(
            Modifier.fillMaxWidth().heightIn(min = 40.dp),
            verticalAlignment = Alignment.CenterVertically,
        ) {
            state()
            Spacer(Modifier.weight(1f))
            controls()
        }
        return
    }
    Row(
        Modifier.fillMaxWidth(),
        verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.spacedBy(Space.s14),
    ) {
        MarkBox(glyph, brand)
        Column(Modifier.weight(1f)) {
            Text(
                name,
                style = T.title3,
                color = C.fg,
                maxLines = 1,
                overflow = TextOverflow.Ellipsis,
                modifier = Modifier.semantics { heading() },
            )
            state()
        }
        controls()
        onOff?.invoke()
    }
}

/** A service's logo, or the [glyph] of a server without one, in its box. */
@Composable
internal fun MarkBox(glyph: Glyph, brand: Brand?) {
    val shape = RoundedCornerShape(Radius.xl)
    Box(
        Modifier.size(40.dp).clip(shape).background(C.tint1).border(1.dp, C.tint3, shape),
        contentAlignment = Alignment.Center,
    ) {
        if (brand != null) BrandMark(brand) else Icon(glyph, 20.dp, C.fg2)
    }
}

/** What needs the owner, or what is waited for ([color] null), with its buttons. */
@Composable
internal fun NoteBox(
    title: String,
    body: String,
    color: Color?,
    buttons: @Composable RowScope.() -> Unit,
) {
    val words =
        @Composable { m: Modifier ->
            Column(m.semantics(mergeDescendants = true) { liveRegion = LiveRegionMode.Polite }) {
                Text(title, style = rowText().copy(fontWeight = FontWeight.SemiBold), color = C.fg)
                Text(body, style = T.bodySm, color = C.fg3)
            }
        }
    val box = Modifier.fillMaxWidth().tinted(color).padding(horizontal = Space.s16, vertical = Space.s12)
    if (isPhone())
        Column(box, verticalArrangement = Arrangement.spacedBy(Space.s12)) {
            words(Modifier)
            Row(horizontalArrangement = Arrangement.spacedBy(Space.s8), content = buttons)
        }
    else
        Row(
            box,
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(Space.s20),
        ) {
            words(Modifier.weight(1f))
            buttons()
        }
}

@Composable
internal fun Modifier.tinted(color: Color?): Modifier {
    val shape = RoundedCornerShape(Radius.x2)
    return clip(shape)
        .background(C.glassSheet)
        .background(color?.copy(alpha = 0.06f) ?: C.tint1)
        .border(1.dp, color?.copy(alpha = 0.35f) ?: C.tint4, shape)
}

@Composable
internal fun BrowserNote(cancel: () -> Unit) =
    NoteBox("Waiting for the sign-in in the browser", "This page updates when it is finished.", null) {
        Btn("Cancel", cancel)
    }

/** What does not work, its effect, what to do about it ([steps]), and the error itself in a fold. */
@Composable
internal fun FailedBox(title: String, effect: String, error: String, steps: @Composable () -> Unit) =
    Column(
        Modifier.fillMaxWidth().tinted(C.danger).padding(horizontal = Space.s16, vertical = Space.s12),
        verticalArrangement = Arrangement.spacedBy(Space.s6),
    ) {
        Column(Modifier.semantics(mergeDescendants = true) { liveRegion = LiveRegionMode.Polite }) {
            Text(title, style = rowText().copy(fontWeight = FontWeight.SemiBold), color = C.fg)
            Text(effect, style = T.bodySm, color = C.fg3)
        }
        Column { steps() }
        Fold("Technical details") { Text(error, style = T.monoSm, color = C.dangerFg) }
    }

// --- a Google account

@Composable
internal fun AccountPage(l: Links, g: GoogleAccount) {
    val shell = LocalShell.current
    val waiting = l.google.account == g.email
    val idle = l.google.account == null
    var removing by remember { mutableStateOf(false) }
    val users = named(g.usedBy)
    Head(l.client, I.google, Brand.Google, g.email, accountLook(g, waiting)) {
        if (!waiting && !g.signIn) Btn("Sign in again", { l.google.start(g.email) }, enabled = idle)
    }
    ProblemLine(l.google.problemOf(g.email) ?: l.ops.problem)
    if (waiting) BrowserNote(l.google::cancel)
    else if (g.signIn)
        NoteBox(
            "Sign-in expired",
            "${g.checkedAt?.let { "Last check: ${shortWhen(it)}. " }.orEmpty()}${users ?: "Clark"} cannot use this account until you sign in again.",
            C.warn,
        ) {
            Btn("Sign in", { l.google.start(g.email) }, kind = Kind.Primary, enabled = idle)
        }
    Part("Services") {
        for ((i, s) in
            listOf(
                    "Gmail" to "Read, label and send email",
                    "Calendar" to "Read and change events",
                    "Drive" to "Read and change files",
                )
                .withIndex()) SettingRow(s.first, s.second, first = i == 0) {
            if (s.first in g.services) Has("Allowed")
            else Btn("Allow", { l.google.start(g.email) }, enabled = idle, on = s.first)
        }
    }
    Part("Roles", if (isPhone()) null else "One account for each") {
        val mail = l.view.google.firstOrNull { it.pubsub }
        val push = l.view.google.firstOrNull { it.fcm }
        SettingRow(
            PUBSUB,
            "Delivers new email to email triggers on arrival" + now(mail, g),
            first = true,
        ) {
            if (g.pubsub) Has("This account")
            else if (!l.view.needsProject)
                Btn("Use this account", { l.google.start(g.email, pubsub = true) }, enabled = idle, on = PUBSUB)
        }
        if (l.view.needsProject) ProjectRow(l)
        if (l.view.needsPushAccount)
            SettingRow(FCM, "Delivers Clark's notifications to your phone" + now(push, g)) {
                if (g.fcm) Has("This account")
                else Btn("Use this account", { l.google.start(g.email, fcm = true) }, enabled = idle, on = FCM)
            }
    }
    if (g.triggers.isNotEmpty())
        Part("Triggers", "Agents started by this account") {
            g.triggers.forEachIndexed { i, t ->
                SettingRow(triggerWord(t.kind), "Starts ${t.agent}", first = i == 0) {
                    Row(
                        Modifier.pressRow({ shell.go(Page.Agents) }, RoundedCornerShape(Radius.md))
                            .heightIn(min = controlHeight())
                            .padding(horizontal = Space.s4),
                        verticalAlignment = Alignment.CenterVertically,
                        horizontalArrangement = Arrangement.spacedBy(Space.s6),
                    ) {
                        Text("Agents", style = rowText(), color = C.fg3)
                        Icon(I.chevronRight, 12.dp, C.fg3)
                    }
                }
            }
        }
    Part("Account") {
        SettingRow("Remove this account", "Revokes the access at Google and deletes the sign-in here", first = true) {
            Btn("Remove", { removing = true }, Modifier.flushEnd(), kind = Kind.QuietDanger, enabled = !l.ops.busy)
        }
    }
    if (removing && g.triggers.isNotEmpty())
        Dialog(
            "Triggers use this account",
            { removing = false },
            buttons = {
                Btn("Close", { removing = false })
                Btn(
                    "Open Agents",
                    {
                        removing = false
                        shell.go(Page.Agents)
                    },
                    kind = Kind.Primary,
                )
            },
        ) {
            DialogText(
                "${g.triggers.map { triggerWord(it.kind) }.distinct().joinToString(" or ")} in ${g.email} starts ${named(g.triggers.map { it.agent }.distinct())}. Remove ${if (g.triggers.size == 1) "that trigger" else "those triggers"} in Agents, then remove the account."
            )
        }
    else if (removing)
        ConfirmDialog(
            "Remove ${g.email}?",
            "Revokes the access at Google and deletes the sign-in on the Main PC." +
                (users?.let { " $it can no longer use this account." } ?: ""),
            "Remove",
            {
                l.way.later().let { go ->
                    l.ops.run("google.rm", args("email" to g.email), toast = "Removed") { go(null) }
                }
            },
        ) {
            removing = false
        }
}

/** New mail needs a Google Cloud project of the owner's own before an account can take it. */
internal val ConnectionsView.needsProject
    get() = pubsubProject?.isEmpty() == true

internal val ConnectionsView.needsPushAccount
    get() = !pushReady

@Composable
private fun ProjectRow(l: Links) {
    var project by remember { mutableStateOf("") }
    val save = { l.ops.run("google.pubsub_project", args("project" to project.trim()), toast = "Saved").let {} }
    SettingRow(PROJECT, "The project that has your OAuth client. Email triggers need it first.", under = true) {
        Input(
            project,
            { project = it },
            (if (isPhone()) Modifier.weight(1f) else Modifier.width(220.dp)).semantics { contentDescription = PROJECT },
            placeholder = "my-project-123456",
            mono = true,
        )
        Btn("Save", save, enabled = project.isNotBlank() && !l.ops.busy, on = PROJECT)
    }
}

private const val PROJECT = "Google Cloud project ID"
private const val PUBSUB = "Instant email notifications (Pub/Sub)"
private const val FCM = "Phone push notifications (Firebase)"

private fun triggerWord(kind: String) = if (kind == "gmail") "New email" else "Calendar event"

/** Which other account has a role, or that none has it. */
private fun now(has: GoogleAccount?, here: GoogleAccount) =
    when (has?.email) {
        here.email -> ""
        null -> ". No account is set"
        else -> ". Now ${has.email}"
    }

/** What the account has: a fact, not a switch. */
@Composable
private fun Has(text: String) =
    Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(Space.s6)) {
        Icon(I.check, 14.dp, C.fg3)
        Text(text, style = rowText(), color = C.fg3)
    }

// --- an MCP server

@Composable
internal fun ServerPage(l: Links, s: McpServer) {
    val browser = LocalUriHandler.current
    val t = l.tests.results[s.name]?.takeIf { s.enabled }
    LaunchedEffect(s.enabled, s.transport, s.where, s.args, s.envKeys) {
        if (s.enabled && l.tests.results[s.name] == null) l.tests.test(s.name)
    }
    val enabled = remember { Draft(s.enabled) }
    LaunchedEffect(s.enabled) { enabled.view(s.enabled) }
    val signing = t?.flag("browser") == true
    val users = named(s.usedBy)
    val title = titleOf(s, l.view)
    val service = l.view.services.firstOrNull { it.id == s.service }
    var removing by remember { mutableStateOf(false) }
    val edits = remember { Edits() }
    Head(
        l.client,
        if (s.transport == "http") I.web else I.devices,
        brandOf(s.service),
        title,
        serverLook(s, t, l.tests.declined),
        onOff = {
            Toggle(enabled.shown, Modifier.semantics { contentDescription = "Server on" }, saving = enabled.saving) { on
                ->
                l.ops.save(enabled, on, "mcp.edit", args("name" to s.name, "enabled" to on)) {
                    if (on) l.tests.test(s.name) else l.tests.stop(s.name)
                }
            }
        },
    ) {
        if (t?.get("tools") != null) Btn("Test", { l.tests.test(s.name) })
    }
    ProblemLine(l.ops.problem)
    val failed = t?.str("failed")
    val (declined, review) = toReview(t).partition { declinedKey(s.name, it) in l.tests.declined }
    when {
        signing -> BrowserNote { l.tests.cancel(s.name) }
        t?.str("sign_in") != null -> SignInNote(title, t) { l.tests.signIn(s.name, browser::openUri) }
        failed != null ->
            FailedBox(
                "$title is not responding",
                "${lastAnswer(l.tests.answered[s.name])} ${users ?: "Agents"} cannot use its tools until it responds.",
                failed,
            ) {
                SettingRow(
                    "Test the connection",
                    if (s.transport == "http") "Connects again and lists the tools"
                    else "Starts the server again and lists its tools",
                    first = true,
                ) {
                    Btn("Test", { l.tests.test(s.name) }, kind = Kind.Primary)
                }
                val keys = if (s.transport == "http") listOfNotNull(s.credential?.let { AUTH }) else s.envKeys
                for (k in keys) {
                    val what = if (k == AUTH) credentialName(s) else k
                    SettingRow("Replace $what", "If it expired or was changed at the service") {
                        Btn("Replace", { edits.open(k) }, on = what)
                    }
                }
            }
        review.isNotEmpty() -> Review(l, s, title, review)
    }
    if (service?.setup != null) LocalSetup(l, s, service)
    Definition(l, s, service, edits) { removing = true }
    if (declined.isNotEmpty() && review.isEmpty())
        Part("Declined tools", "${declined.size}") {
            SettingRow("Not available to Agents", "Until you approve them", first = true) {
                Btn("Review", { l.tests.decline(s.name, declined, on = false) })
            }
        }
    Tools(s, t)
    if (removing)
        ConfirmDialog(
            "Remove $title?",
            listOfNotNull(
                    "Its stored keys and sign-in are deleted from the Main PC.",
                    users?.let { "$it can no longer use its tools." },
                )
                .joinToString(" "),
            "Remove",
            { l.way.later().let { go -> l.ops.run("mcp.rm", args("name" to s.name), toast = "Removed") { go(null) } } },
        ) {
            removing = false
        }
}

@Composable
internal fun SignInNote(name: String, t: JsonObject, signIn: () -> Unit) =
    NoteBox(
        "$name requires a sign-in",
        if (t.flag("unopened")) NOT_OPENED else "Its tools are listed after you sign in.",
        C.warn,
    ) {
        Btn("Sign in", signIn, kind = Kind.Primary)
    }

/** The sign-in or the set-up of a project on the Main PC: its command to copy, and a button where Clark can run it. */
@Composable
private fun LocalSetup(l: Links, s: McpServer, service: Service) {
    val login = l.tests.logins[s.name]
    val open = s.name in l.tests.logins && login == null
    Part(if (service.login) "Sign-in" else "Setup") {
        if (service.login)
            SettingRow(
                if (open) "Sign-in window open on the Main PC" else "Sign in on the Main PC",
                when {
                    open -> "Sign in there. The window closes by itself."
                    login == "" -> "Signed in. The session is stored by the project."
                    login != null -> login
                    else -> service.setupNote
                },
                first = true,
                helpColor = if (login.isNullOrEmpty()) C.fg3 else C.dangerFg,
            ) {
                Btn(if (open) "Waiting…" else "Sign in", { l.tests.login(s.name) }, enabled = !open)
            }
        val command = @Composable { SetupCommand(service, folderOf(s).orEmpty()) }
        if (service.login) Fold("Command", content = command)
        else {
            Text(
                service.setupNote.orEmpty(),
                style = T.meta,
                color = C.fg3,
                modifier = Modifier.padding(bottom = Space.s8),
            )
            command()
        }
    }
}

@Composable
internal fun SetupCommand(service: Service, folder: String) =
    CopyLine("Command", setupLine(service.setup.orEmpty(), folder.ifBlank { service.folder.orEmpty() }))

/** A text to take elsewhere, whole. */
@Composable
internal fun CopyLine(what: String, text: String) {
    @Suppress("DEPRECATION") val clipboard = LocalClipboardManager.current
    Row(
        Modifier.fillMaxWidth()
            .clip(FIELD)
            .background(C.field)
            .border(1.dp, C.tint3, FIELD)
            .padding(start = Space.s12, end = Space.s6, top = Space.s6, bottom = Space.s6),
        verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.spacedBy(Space.s12),
    ) {
        Text(text, style = T.monoSm, color = C.fg2, modifier = Modifier.weight(1f))
        Btn(
            "Copy",
            {
                clipboard.setText(AnnotatedString(text))
                Toast.show("$what copied")
            },
            icon = I.copy,
            on = what,
        )
    }
}

/** New and changed tools; an Agent's call to one is refused until it is approved here. */
@Composable
private fun Review(l: Links, s: McpServer, title: String, tools: List<JsonObject>) {
    var chosen by remember(tools) { mutableStateOf(suggested(tools)) }
    val some = tools.filter { it.str("name") in chosen }
    Column(
        Modifier.fillMaxWidth().tinted(C.warn).padding(horizontal = Space.s16, vertical = Space.s12),
        verticalArrangement = Arrangement.spacedBy(Space.s10),
    ) {
        Column {
            Text(
                "$title: ${plural(tools.size, "tool")} to review",
                style = rowText().copy(fontWeight = FontWeight.SemiBold),
                color = C.fg,
            )
            Text(
                "New or changed since the last approval. Agents cannot use them until you approve them.",
                style = T.bodySm,
                color = C.fg3,
            )
        }
        ToolChoices(tools, chosen) { chosen = it }
        Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(Space.s8, Alignment.End)) {
            Btn("Decline", { l.tests.decline(s.name, tools) }, enabled = !l.ops.busy)
            Btn(
                approveWord(some.size),
                {
                    val seen = seenTools(some)
                    l.ops.run("mcp.pin", args("name" to s.name, "tools" to seen), toast = "Approved") {
                        l.tests.accepted(s.name, seen)
                    }
                },
                kind = Kind.Primary,
                enabled = some.isNotEmpty() && !l.ops.busy,
            )
        }
    }
}

/**
 * Tools to approve, each a line with a switch. Everything the approval covers can be read, every character of it: a
 * changed tool's differences under its line, open, and a new one's definition under Technical details. A tool that
 * cannot be shown has no switch.
 */
@Composable
internal fun ToolChoices(tools: List<JsonObject>, chosen: Set<String>, onChange: (Set<String>) -> Unit) {
    val all = tools.filter(::canAccept).map { it.str("name").orEmpty() }.toSet()
    Column(verticalArrangement = Arrangement.spacedBy(Space.s6)) {
        Column {
            tools.forEachIndexed { i, tool ->
                val name = tool.str("name").orEmpty()
                val can = name in all
                val changed = tool.str("state") == "changed"
                SettingRow(
                    readableName(toolName(tool)),
                    if (can) toolLine(tool) else NOT_SHOWN,
                    first = i == 0,
                    helpColor = if (can) C.fg3 else C.warn,
                ) {
                    for ((word, warns) in toolBadges(tool)) Tag(
                        word,
                        color = if (warns) C.warn else C.fg3,
                        border = if (warns) C.warn.copy(alpha = 0.35f) else C.tint4,
                    )
                    if (can)
                        Toggle(
                            name in chosen,
                            Modifier.semantics { contentDescription = "Approve ${toolName(tool)}" },
                        ) {
                            onChange(if (it) chosen + name else chosen - name)
                        }
                }
                if (changed)
                    key(name, tool.str("hash")) {
                        Fold("Changes", open = true) { ToolDetail(tool, Modifier.padding(bottom = Space.s12)) }
                    }
            }
        }
        Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(Space.s12)) {
            Text(
                "Read-only and Destructive are stated by the server and not verified. Access and approval are set on each Agent's page.",
                style = T.meta,
                color = C.fg4,
                modifier = Modifier.weight(1f),
            )
            if (tools.size > 1)
                Btn(
                    if (chosen.containsAll(all)) "Clear" else "Select all",
                    { onChange(if (chosen.containsAll(all)) emptySet() else all) },
                    Modifier.flushEnd(),
                    kind = Kind.Quiet,
                )
        }
        val others = tools.filter { it.str("state") != "changed" }
        if (others.isNotEmpty())
            Fold("Technical details") {
                Column {
                    others.forEachIndexed { i, tool ->
                        ToolDetail(tool, Modifier.hairline(i > 0).padding(vertical = Space.s10))
                    }
                }
            }
    }
}

/** What the approval of one tool covers: the differences of a changed one, or the whole definition. */
@Composable
private fun ToolDetail(tool: JsonObject, modifier: Modifier = Modifier) {
    val changed = tool.str("state") == "changed"
    Column(Modifier.fillMaxWidth().then(modifier)) {
        FlowRow(
            horizontalArrangement = Arrangement.spacedBy(Space.s10),
            itemVerticalAlignment = Alignment.CenterVertically,
        ) {
            Text(toolName(tool), style = T.monoSm, color = C.fg)
            if (tool.str("state") == "new") Text("New", style = T.meta, color = C.fg3)
        }
        if (changed) Diff(remember(tool) { changeOf(tool) })
        else {
            val lines = remember(tool) { newLines(tool) }
            if (lines.isNullOrEmpty())
                Text(
                    if (lines == null) NOT_SHOWN else NO_WORDS,
                    style = T.bodySm,
                    color = if (lines == null) C.warn else C.fg3,
                    modifier = Modifier.padding(top = Space.s4),
                )
            else ServerLines(emptyList(), lines)
        }
    }
}

private const val NO_WORDS = "No description."
private const val NOT_SHOWN = "Its definition cannot be displayed, so it cannot be approved."

@Composable
private fun Diff(change: ToolChange?) {
    if (change == null)
        return Text(
            "The change cannot be displayed, so it cannot be approved.",
            style = T.bodySm,
            color = C.warn,
            modifier = Modifier.padding(top = Space.s4),
        )
    if (change.old)
        Text(
            "Approved before Clark stored full definitions: only the description can be compared.",
            style = T.bodySm,
            color = C.fg3,
            modifier = Modifier.padding(top = Space.s4),
        )
    ServerLines(change.gone, change.came)
}

/**
 * The server wrote these lines, so they never look like the page's own words: each starts at its own sign, and one that
 * wraps goes on beside the sign, never under it.
 */
@Composable
private fun ServerLines(gone: List<String>, came: List<String>) {
    val shape = RoundedCornerShape(Radius.lg)
    Column(
        Modifier.padding(top = Space.s8)
            .fillMaxWidth()
            .clip(shape)
            .background(C.field)
            .border(1.dp, C.tint3, shape)
            .padding(horizontal = Space.s12, vertical = Space.s8)
    ) {
        for ((sign, color, lines) in listOf(Triple("-", C.dangerFg, gone), Triple("+", C.ok, came))) for (line in
            lines) Row(
            Modifier.padding(vertical = 2.5.dp),
            horizontalArrangement = Arrangement.spacedBy(Space.s8),
        ) { // a line is as far from the next as its own wrapped ones are
            Text(sign, style = T.monoSm, color = color)
            Text(line, style = T.monoSm, color = color, modifier = Modifier.weight(1f))
        }
    }
}

/** Which row of a server is being edited: WHERE, FOLDER, AUTH, NEW, or a key's name. */
private class Edits {
    var what by mutableStateOf<String?>(null)
        private set

    var name by mutableStateOf("")
    var value by mutableStateOf("")
    var auth by mutableStateOf(AuthDraft())
        private set

    fun open(what: String?, value: String = "", auth: SignInKind = SignInKind.Token) {
        this.what = what
        name = ""
        this.value = value
        this.auth = AuthDraft(auth)
    }
}

private fun credentialName(s: McpServer) = if (s.credential == "client") "OAuth client" else "access token"

/** Where the server is and what it signs in with, each edited in its place; a change is tested at once. */
@Composable
private fun Definition(l: Links, s: McpServer, service: Service?, edits: Edits, remove: () -> Unit) {
    val web = s.transport == "http"
    val local = service?.takeIf { it.signIn == "local" }
    val editing = edits.what
    var name by edits::name
    var value by edits::value
    val edit: (String?, String) -> Unit = { what, text -> edits.open(what, text) }
    fun save(fields: JsonObject) =
        l.ops.run("mcp.edit", JsonObject(fields + args("name" to s.name)), toast = "Saved") {
            edit(null, "")
            if (s.enabled) l.tests.test(s.name)
        }
    /** The whole set (null keeps a stored value): with [key] set to [text], or without it. */
    fun saveKeys(key: String, text: String?) {
        val sealed = text?.let { l.ops.secret(it) ?: return }
        save(
            args(
                "env" to
                    JsonObject(
                        (s.envKeys - key).associateWith { JsonNull } +
                            if (sealed == null) emptyMap() else mapOf(key to sealed)
                    )
            )
        )
    }
    val idle = !l.ops.busy
    val where =
        @Composable { first: Boolean ->
            if (editing == WHERE) {
                val fields = whereArgs(web, value)
                EditRow(
                    {
                        LineField(whereLabel(web), value, { value = it }, it.focusFirst(), mono = true) {
                            if (fields != null && idle) save(fields)
                        }
                    },
                    fields != null && idle,
                    { edit(null, "") },
                    first = first,
                ) {
                    save(fields!!)
                }
            } else
                SettingRow(whereLabel(web), whereOf(s), first = first, helpStyle = T.monoSm) {
                    Btn("Edit", { edit(WHERE, whereOf(s)) }, on = whereLabel(web))
                }
        }
    Part(
        "Server",
        action = if (web || editing == NEW) null else ({ Btn("Add key", { edit(NEW, "") }, icon = I.plus) }),
    ) {
        if (local == null) where(true)
        else if (editing == FOLDER) {
            val fields = args("service" to local.id, "folder" to value.trim())
            EditRow(
                { m ->
                    LineField(FOLDER_LABEL, value, { value = it }, m.focusFirst(), mono = true) {
                        if (value.isNotBlank() && idle) save(fields)
                    }
                },
                value.isNotBlank() && idle,
                { edit(null, "") },
                first = true,
            ) {
                save(fields)
            }
        } else
            SettingRow(FOLDER_LABEL, folderOf(s) ?: "Not in the command", first = true, helpStyle = T.monoSm) {
                Btn("Edit", { edit(FOLDER, folderOf(s) ?: local.folder.orEmpty()) }, on = FOLDER_LABEL)
            }
        if (web && l.view.redirect != null) { // null: an older ui-api takes neither a token nor a client
            if (editing == AUTH)
                Column(
                    Modifier.fillMaxWidth().hairline().padding(vertical = Space.s12),
                    verticalArrangement = Arrangement.spacedBy(Space.s12),
                ) {
                    AuthFields(edits.auth, l.view.redirect)
                    Row(
                        Modifier.fillMaxWidth(),
                        horizontalArrangement = Arrangement.spacedBy(Space.s8, Alignment.End),
                    ) {
                        Btn("Cancel", { edit(null, "") })
                        Btn(
                            "Save",
                            { edits.auth.json(l.ops)?.let { save(args("sign_in" to it)) } },
                            kind = Kind.Primary,
                            enabled = edits.auth.ready && idle,
                        )
                    }
                }
            else
                SettingRow(
                    "Authentication",
                    when (s.credential) {
                        "token" -> "Access token. Stored on the Main PC and not shown again"
                        "client" -> "Your own OAuth client. Its secret is stored on the Main PC and not shown again"
                        else -> "OAuth in the browser, if the server requires a sign-in"
                    },
                ) {
                    val kind = if (s.credential == "client") SignInKind.Client else SignInKind.Token
                    Btn(
                        if (s.credential == null) "Change" else "Replace",
                        { edits.open(AUTH, auth = kind) },
                        on = "Authentication",
                    )
                }
        }
        for (k in s.envKeys) if (editing == k)
            EditRow(
                {
                    LineField(
                        "New value of $k",
                        value,
                        { value = it },
                        it.focusFirst(),
                        placeholder = "New value of $k",
                        secret = true,
                    ) {
                        if (value.isNotEmpty() && idle) saveKeys(k, value)
                    }
                },
                value.isNotEmpty() && idle,
                { edit(null, "") },
                delete = k to { saveKeys(k, null) },
            ) {
                saveKeys(k, value)
            }
        else
            SettingRow(
                k,
                if (web) "Not used by a remote server" else "Stored on the Main PC and not shown again",
                labelStyle = T.monoSm,
            ) {
                if (web)
                    Btn(
                        "Delete",
                        { saveKeys(k, null) },
                        Modifier.flushEnd(),
                        kind = Kind.QuietDanger,
                        enabled = idle,
                        on = k,
                    )
                else Btn("Replace", { edit(k, "") }, on = k)
            }
        if (editing == NEW) {
            val bad = keyProblem(name, s.envKeys)
            val ready = name.isNotBlank() && bad == null && value.isNotEmpty() && idle
            EditRow(
                { m ->
                    Row(m, horizontalArrangement = Arrangement.spacedBy(Space.s8)) {
                        LineField(
                            "Key name",
                            name,
                            { name = it },
                            Modifier.weight(1f).focusFirst(),
                            placeholder = "KEY_NAME",
                            mono = true,
                        ) {}
                        LineField(
                            "Value",
                            value,
                            { value = it },
                            Modifier.weight(1f),
                            placeholder = "Value",
                            secret = true,
                        ) {
                            if (ready) saveKeys(name.trim(), value)
                        }
                    }
                },
                ready,
                { edit(null, "") },
            ) {
                saveKeys(name.trim(), value)
            }
            if (bad != null) Text(bad, style = T.meta, color = C.warn, modifier = Modifier.padding(bottom = Space.s8))
        }
        SettingRow("Remove this server", "Also deletes its stored keys and sign-in") {
            Btn("Remove", remove, Modifier.flushEnd(), kind = Kind.QuietDanger, enabled = idle)
        }
        if (local != null) Fold("Advanced") { where(true) }
    }
}

private const val WHERE = "\u0000where"
private const val NEW = "\u0000new"
private const val FOLDER = "\u0000folder"
private const val AUTH = "\u0000auth"

internal const val FOLDER_LABEL = "Project folder on the Main PC"

internal fun whereLabel(web: Boolean) = if (web) "Address" else "Command on the Main PC"

/** An access token or an OAuth client being typed. */
internal class AuthDraft(kind: SignInKind = SignInKind.Browser) {
    var kind by mutableStateOf(kind)
    var token by mutableStateOf("")
    var id by mutableStateOf("")
    var secret by mutableStateOf("")

    private val typed
        get() =
            when (kind) {
                SignInKind.Browser -> emptyList()
                SignInKind.Token -> listOf(token)
                SignInKind.Client -> listOf(id, secret)
            }

    val problem: String?
        get() = typed.firstNotNullOfOrNull(::secretProblem)

    val ready: Boolean
        get() = problem == null && typed.all(String::isNotBlank)

    /** `sign_in` of `mcp.add` and `mcp.edit`, sealed: JSON null for the browser; null: it could not be sealed. */
    fun json(ops: OpRunner): JsonElement? =
        when (kind) {
            SignInKind.Browser -> JsonNull
            SignInKind.Token -> ops.secret(token.trim())?.let { args("token" to it) }
            SignInKind.Client ->
                ops.secret(secret.trim())?.let { args("client_id" to id.trim(), "client_secret" to it) }
        }

    /** What a test was made with; it holds secrets and is only compared. */
    val fields: List<String>
        get() = listOf(kind.name) + typed
}

/** The kind and its fields; [fixed]: the service takes this kind only. [redirect]: what an OAuth client must allow. */
@Composable
internal fun AuthFields(a: AuthDraft, redirect: String?, fixed: Boolean = false, tokenLabel: String? = null) {
    if (!fixed)
        FormPart("Authentication") { ChoiceChips(SignInKind.entries.map { it to it.label }, a.kind) { a.kind = it } }
    val field =
        @Composable { label: String, value: String, secret: Boolean, set: (String) -> Unit ->
            FormPart(label) {
                LineField(label, value, set, Modifier.fillMaxWidth(), secret = secret, mono = !secret) {}
            }
        }
    when (a.kind) {
        SignInKind.Browser -> {}
        SignInKind.Token -> field(tokenLabel ?: "Access token", a.token, true) { a.token = it }
        SignInKind.Client -> {
            if (redirect != null) FormPart("Redirect URL to allow in the app") { CopyLine("Redirect URL", redirect) }
            field("Client ID", a.id, false) { a.id = it }
            field("Client secret", a.secret, true) { a.secret = it }
        }
    }
    a.problem?.let { Text(it, style = T.meta, color = C.warn) }
    if (a.kind != SignInKind.Browser) SealedNote("Encrypted on this device, stored on the Main PC and not shown again.")
}

/**
 * An open field with its buttons ([delete]: the key it deletes, and how): beside it on Windows, under it on the phone.
 */
@Composable
private fun EditRow(
    field: @Composable (Modifier) -> Unit,
    ready: Boolean,
    cancel: () -> Unit,
    first: Boolean = false,
    delete: Pair<String, () -> Unit>? = null,
    save: () -> Unit,
) {
    val buttons =
        @Composable {
            if (delete != null) Btn("Delete", delete.second, kind = Kind.QuietDanger, on = delete.first)
            Btn("Cancel", cancel)
            Btn("Save", save, kind = Kind.Primary, enabled = ready)
        }
    val row = Modifier.fillMaxWidth().hairline(!first).padding(vertical = Space.s8)
    if (isPhone())
        Column(row, verticalArrangement = Arrangement.spacedBy(Space.s10)) {
            field(Modifier.fillMaxWidth())
            Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(Space.s8, Alignment.End)) {
                buttons()
            }
        }
    else
        Row(
            row,
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(Space.s8),
        ) {
            field(Modifier.weight(1f))
            buttons()
        }
}

@Composable
private fun Tools(s: McpServer, t: JsonObject?) {
    val tools = acceptedTools(s, t)
    var query by remember { mutableStateOf("") }
    if (tools.isEmpty()) {
        if (toReview(t).isEmpty())
            Part("Tools") {
                Text(
                    when {
                        !s.enabled -> "Turn on the server to list its tools."
                        t?.str("sign_in") != null -> "Listed after you sign in."
                        t?.get("tools") != null -> "The server lists no tools."
                        else -> "Listed when the server responds."
                    },
                    style = T.bodySm,
                    color = C.fg3,
                )
            }
        return
    }
    val q = query.trim()
    val found = tools.filter {
        readableName(it.name).contains(q, ignoreCase = true) ||
            it.about.contains(q, ignoreCase = true) ||
            it.name.contains(q, ignoreCase = true)
    }
    Part(
        "Approved tools",
        "${tools.size}" + if (s.enabled) "" else " · Not available while the server is off",
        action =
            if (tools.size <= SEARCH_FROM) null
            else
                ({
                    SearchField(
                        query,
                        { query = it },
                        "Search tools",
                        Modifier.width(if (isPhone()) 150.dp else 190.dp),
                    )
                }),
    ) {
        ToolLines(found.map { readableName(it.name) to it.about }, Modifier.alpha(if (s.enabled) 1f else 0.5f))
        if (found.isEmpty())
            Text(
                "No matching tools.",
                style = T.bodySm,
                color = C.fg3,
                modifier = Modifier.padding(vertical = Space.s8),
            )
        else
            Fold("Technical details") {
                Text(found.joinToString(", ") { it.name }, style = T.monoSm, color = C.fg3)
            }
    }
}

/** Tools with what they do: two columns on Windows, one under the other on the phone. */
@Composable
private fun ToolLines(tools: List<Pair<String, String>>, modifier: Modifier = Modifier) =
    Column(modifier) {
        tools.forEachIndexed { i, (name, about) ->
            if (isPhone())
                Column(Modifier.fillMaxWidth().hairline(i > 0).padding(vertical = Space.s8)) {
                    Text(name, style = rowText(), color = C.fg)
                    Text(about, style = T.meta, color = C.fg3)
                }
            else
                Row(
                    Modifier.fillMaxWidth().hairline(i > 0).padding(vertical = Space.s8),
                    horizontalArrangement = Arrangement.spacedBy(Space.s16),
                ) {
                    Text(name, style = T.bodySm, color = C.fg, modifier = Modifier.width(200.dp))
                    Text(about, style = T.bodySm, color = C.fg3, modifier = Modifier.weight(1f))
                }
        }
    }
