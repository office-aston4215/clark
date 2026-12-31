package com.aston4215.clark.ui

import androidx.compose.foundation.border
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.IntrinsicSize
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxHeight
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.key
import androidx.compose.runtime.mutableStateListOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.runtime.snapshots.SnapshotStateList
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalUriHandler
import androidx.compose.ui.semantics.LiveRegionMode
import androidx.compose.ui.semantics.heading
import androidx.compose.ui.semantics.liveRegion
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import kotlinx.coroutines.Job
import kotlinx.serialization.json.JsonNull
import kotlinx.serialization.json.JsonObject

/** Picks what to connect (guided UI, E-30, E-115): a service by its name, or any other MCP server. */
@Composable
internal fun AddPage(l: Links) {
    var picked by remember { mutableStateOf<Service?>(null) }
    if (isPhone()) PhoneHead(l.client, "Add a connection")
    else
        Column {
            Text("Add a connection", style = T.title3, color = C.fg, modifier = Modifier.semantics { heading() })
            Text("Connect a service, or add any other MCP server.", style = T.bodySm, color = C.fg3)
        }
    val services = offered(l.view)
    val card =
        @Composable { s: Service, m: Modifier ->
            val there = l.view.mcp.firstOrNull { it.service == s.id && it.name !in l.tests.drafts }
            Offer(
                brandOf(s.id),
                s.name,
                s.about,
                m,
                if (s.signIn == "google" && s.added) "Add" else "Connect",
                there?.let { { l.way.go(it.name) } },
            ) {
                l.ops.problem = null
                picked = s
            }
        }
    val other =
        @Composable { m: Modifier ->
            Offer(null, "Other MCP server", "By address, or by a command on the Main PC", m, "Add") {
                l.ops.problem = null
                l.way.go(OTHER)
            }
        }
    if (isPhone())
        Glass(Modifier.fillMaxWidth()) {
            Column {
                services.forEachIndexed { i, s -> card(s, Modifier.hairline(i > 0)) }
                other(Modifier.hairline())
            }
        }
    else
        Column(verticalArrangement = Arrangement.spacedBy(Space.s10)) {
            for (two in services.chunked(2)) Row(
                Modifier.height(IntrinsicSize.Min),
                horizontalArrangement = Arrangement.spacedBy(Space.s10),
            ) {
                two.forEach { card(it, Modifier.weight(1f).fillMaxHeight()) }
                if (two.size == 1) Spacer(Modifier.weight(1f))
            }
            other(Modifier)
        }
    picked?.let { s ->
        val close = {
            picked = null
            l.ops.problem = null
        }
        if (s.signIn == "google") GoogleDialog(l, close) else ServiceDialog(l, s, close)
    }
}

/** What can be connected: a card on Windows, a row on the phone. [open]: it is added, and a press goes to it. */
@Composable
private fun Offer(
    brand: Brand?,
    name: String,
    about: String,
    modifier: Modifier,
    act: String,
    open: (() -> Unit)? = null,
    onAct: () -> Unit,
) {
    val phone = isPhone()
    val shape = RoundedCornerShape(Radius.xl)
    Row(
        modifier
            .fillMaxWidth()
            .then(if (phone) Modifier else Modifier.border(1.dp, C.tint3, shape))
            .pressRow(open, shape)
            .padding(horizontal = if (phone) 0.dp else Space.s12, vertical = Space.s10),
        verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.spacedBy(Space.s12),
    ) {
        MarkBox(I.web, brand)
        Column(Modifier.weight(1f)) {
            Text(name, style = rowText().copy(fontWeight = FontWeight.Medium), color = C.fg)
            Text(about, style = T.meta, color = C.fg3)
        }
        if (open != null) StateTag("Added", C.ok) else Btn(act, onAct, on = name)
    }
}

@Composable
private fun GoogleDialog(l: Links, close: () -> Unit) {
    val waiting = l.google.account == ""
    val end = {
        if (waiting) l.google.cancel()
        l.google.read("")
        close()
    }
    Dialog(
        "Connect Google",
        end,
        buttons = {
            Btn("Cancel", end)
            Btn(
                if (waiting) "Waiting…" else "Sign in with Google",
                {
                    val go = l.way.later()
                    l.google.start {
                        close()
                        go(it)
                    }
                },
                kind = Kind.Primary,
                enabled = l.google.account == null,
            )
        },
    ) {
        ServiceNote(
            Brand.Google,
            "The sign-in opens in this device's browser and requests access to Gmail, Calendar and Drive. Clark does not see your password.",
        )
        ProblemLine(l.google.problemOf(""))
        if (waiting)
            Text(
                "Finish the sign-in in the browser. This page updates when it is finished.",
                style = T.bodySm,
                color = C.fg3,
            )
    }
}

@Composable
private fun ServiceNote(brand: Brand?, note: String) =
    Row(horizontalArrangement = Arrangement.spacedBy(Space.s14)) {
        MarkBox(I.connections, brand)
        DialogText(note)
    }

private class NewKey {
    var name by mutableStateOf("")
    var value by mutableStateOf("")
}

/**
 * A server being added. It is a row at Clark from its first test on, with no tool accepted, since only a row can be
 * tested. Until its tools are accepted it is this form's draft: leaving removes it. An app that ends meanwhile leaves
 * it in the list, to accept or remove.
 */
private class ServerDraft(private val l: Links) { // the first page's: its `view` is not the present one
    /** Its name there; null: nothing was sent, or Clark refused it. After a lost connection it may be there or not. */
    var name by mutableStateOf<String?>(null)
        private set

    private var stored = false
    /** The fields of the last write that Clark took: a test speaks for these, and is shown while the form has them. */
    private var tested by mutableStateOf<Any?>(null)
    /** Every address or command sent for it. */
    private val sent = mutableSetOf<JsonObject>()
    private var write: Job? = null

    /** The last test of what the form has now. */
    fun result(id: String, fields: Any): JsonObject? = l.tests.results[id]?.takeIf { name == id && tested == fields }

    /** Writes the server as [id] at [place], with [more] (`env`, `sign_in`), and tests it. */
    fun test(view: ConnectionsView, id: String, place: JsonObject, more: JsonObject, fields: Any) {
        val first = name == null
        val there = if (first) null else view.mcp.firstOrNull { it.name == id }
        if (!stored && there != null && !isDraft(there, sent)) {
            // the add was lost, and this one is not it: the form says that the name is taken
            name = null
            l.tests.drafts -= id
            l.ops.problem = null
            return
        }
        val op = if (stored || there != null) "mcp.edit" else "mcp.add"
        if (first) {
            name = id
            l.tests.drafts += id
        }
        tested = null
        sent += place
        write =
            l.ops
                .run(op, JsonObject(place + more + args("name" to id)), inOrder = true) {
                    stored = true
                    tested = fields
                    l.tests.test(id)
                }
                .also {
                    it.invokeOnCompletion {
                        if (first && l.ops.problem != null && l.ops.problem != NOT_CONNECTED) {
                            name = null
                            l.tests.drafts -= id
                        }
                    }
                }
    }

    fun accept(tools: List<JsonObject>, then: () -> Unit) {
        val id = name ?: return
        val seen = seenTools(tools)
        val go = l.way.later()
        write =
            l.ops.run("mcp.pin", args("name" to id, "tools" to seen), toast = "Added", inOrder = true) {
                l.tests.accepted(id, seen)
                name = null // no draft any more: leaving keeps it
                l.tests.drafts -= id
                then()
                go(id)
            }
    }

    /** After the write: a removal that overtakes it would find nothing, and an accepted server is no draft. */
    fun left() {
        write?.invokeOnCompletion { name?.let { l.tests.drop(it, sent) } }
    }
}

@Composable
private fun rememberDraft(l: Links): ServerDraft {
    val draft = remember { ServerDraft(l) }
    DisposableEffect(Unit) { onDispose(draft::left) }
    return draft
}

/** Connects a service by name (E-31): what it needs, the sign-in, then its tools to approve. */
@Composable
private fun ServiceDialog(l: Links, s: Service, close: () -> Unit) {
    val browser = LocalUriHandler.current
    val draft = rememberDraft(l)
    val auth = remember {
        AuthDraft(
            when (s.signIn) {
                "token" -> SignInKind.Token
                "client" -> SignInKind.Client
                else -> SignInKind.Browser
            }
        )
    }
    var folder by remember { mutableStateOf(s.folder.orEmpty()) }
    val local = s.signIn == "local"
    val id = draft.name ?: freeName(s.id, l.view.mcp.map { it.name } + l.tests.drafts)
    val place = if (local) args("service" to s.id, "folder" to folder.trim()) else args("http" to s.http)
    val fields = listOf(place, auth.fields)
    val t = draft.result(id, fields)
    val busy = l.ops.busy || t?.flag("testing") == true
    val waiting = t?.flag("browser") == true
    val url = t?.str("sign_in")
    val tools = remember(t) { t?.rows("tools").orEmpty() }
    var chosen by remember(tools) { mutableStateOf(suggested(tools)) }
    val some = tools.filter { it.str("name") in chosen }
    val ready = !busy && !waiting && auth.ready && (!local || folder.isNotBlank())
    var opened by remember { mutableStateOf(false) } // once: a second sign-in of the same test is the owner's to open
    LaunchedEffect(url) {
        if (url != null && !opened) {
            opened = true
            l.tests.signIn(id, browser::openUri)
        }
    }
    // pressed as `{ connect() }`: references to a local function are equal whatever they captured, and go stale
    fun connect() {
        if (!ready) return
        opened = false
        val given = if (auth.kind == SignInKind.Browser) null else auth.json(l.ops) ?: return
        draft.test(l.view, id, place, args("sign_in" to given), fields)
    }
    Dialog(
        "Connect ${s.name}",
        close,
        width = 560.dp,
        buttons = {
            Btn("Cancel", close)
            when {
                t?.get("tools") != null ->
                    Btn(
                        approveWord(some.size),
                        { draft.accept(some, close) },
                        kind = Kind.Primary,
                        enabled = some.isNotEmpty() && !l.ops.busy,
                    )
                url != null ->
                    Btn(
                        if (waiting) "Waiting…" else "Open ${s.name}",
                        { l.tests.signIn(id, browser::openUri) },
                        kind = Kind.Primary,
                        enabled = !waiting,
                    )
                else -> Btn(if (busy) "Connecting…" else "Connect", { connect() }, kind = Kind.Primary, enabled = ready)
            }
        },
    ) {
        if (t?.get("tools") != null) FoundTools(s.name, tools, chosen) { chosen = it }
        else {
            ServiceNote(
                brandOf(s.id),
                s.note ?: "The sign-in opens ${s.name} in this device's browser. Clark does not see your password.",
            )
            s.link?.let { link ->
                Btn(
                    "Open ${link.substringAfter("://").substringBefore('/')}",
                    { runCatching { browser.openUri(link) } },
                    icon = I.web,
                )
            }
            if (local)
                FormPart(FOLDER_LABEL) {
                    LineField(FOLDER_LABEL, folder, { folder = it }, Modifier.fillMaxWidth(), mono = true) { connect() }
                }
            if (s.setup != null)
                FormPart(if (s.login) "Sign-in command" else "Setup command", help = s.setupNote) {
                    SetupCommand(s, folder)
                }
            if (auth.kind != SignInKind.Browser) AuthFields(auth, l.view.redirect, fixed = true, tokenLabel = s.key)
            ProblemLine(l.ops.problem)
            if (waiting)
                Text(
                    "Finish the sign-in in the browser. This page updates when it is finished.",
                    style = T.bodySm,
                    color = C.fg3,
                    modifier = Modifier.spoken(),
                )
            else if (t?.flag("unopened") == true)
                Text(NOT_OPENED, style = T.bodySm, color = C.warn, modifier = Modifier.spoken())
            t?.str("failed")?.let { FailedBox("${s.name} is not responding", "Nothing was added.", it) {} }
            Text("Its tools are listed for approval before anything is added.", style = T.meta, color = C.fg4)
        }
    }
}

@Composable
private fun FoundTools(name: String, tools: List<JsonObject>, chosen: Set<String>, onChange: (Set<String>) -> Unit) {
    Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(Space.s8)) {
        Icon(I.check, 14.dp, C.ok)
        Text(
            "$name offers ${plural(tools.size, "tool")}",
            style = rowText().copy(fontWeight = FontWeight.SemiBold),
            color = C.fg,
            modifier = Modifier.spoken(),
        )
    }
    if (tools.isNotEmpty()) ToolChoices(tools, chosen, onChange)
}

/** A screen reader says it when it changes. */
private fun Modifier.spoken() = semantics { liveRegion = LiveRegionMode.Polite }

/** Any other MCP server, by its address or its command (E-32). */
@Composable
internal fun OtherServerPage(l: Links) {
    val browser = LocalUriHandler.current
    var name by remember { mutableStateOf("") }
    var web by remember { mutableStateOf(true) }
    var where by remember { mutableStateOf("") }
    val auth = remember { AuthDraft() }
    val keys = remember { mutableStateListOf<NewKey>() }
    val draft = rememberDraft(l)
    val id = name.trim()
    val place = whereArgs(web, where)
    val fields = listOf(place, if (web) auth.fields else keys.map { it.name.trim() to it.value })
    val t = draft.result(id, fields)
    val tools = remember(t) { t?.rows("tools").orEmpty() }
    var chosen by remember(tools) { mutableStateOf(suggested(tools)) }
    val some = tools.filter { it.str("name") in chosen }
    val busy = l.ops.busy || t?.flag("testing") == true || t?.flag("browser") == true
    val why =
        when {
            id.isNotEmpty() && !SERVER_NAME.matches(id) -> "Use lowercase letters, digits and hyphens, 20 at most"
            draft.name == null && (id in l.tests.drafts || l.view.mcp.any { it.name == id }) ->
                "A server with this name exists already"
            else -> null
        }
    val badKey =
        if (web) null else keys.firstNotNullOfOrNull { k -> keyProblem(k.name, (keys - k).map { it.name.trim() }) }
    val ready =
        id.isNotEmpty() &&
            why == null &&
            place != null &&
            !busy &&
            badKey == null &&
            (if (web) auth.ready else keys.all { it.name.isNotBlank() && it.value.isNotEmpty() })
    fun test() {
        if (!ready) return
        val env = if (web) emptyMap() else keys.associate { it.name.trim() to (l.ops.secret(it.value) ?: return) }
        val signIn = if (!web || l.view.redirect == null) null else auth.json(l.ops) ?: return
        // an edit must also take back what an earlier test gave; an add has nothing to take back
        val given = signIn?.takeIf { draft.name != null || it != JsonNull }
        draft.test(l.view, id, place!!, args("env" to JsonObject(env), "sign_in" to given), fields)
    }
    if (isPhone()) PhoneHead(l.client, "Other MCP server")
    else
        Column(verticalArrangement = Arrangement.spacedBy(Space.s6)) {
            BackLink("Add a connection") { l.way.go(ADD) }
            Text("Other MCP server", style = T.title3, color = C.fg, modifier = Modifier.semantics { heading() })
            Text("The server's documentation gives its address or its command.", style = T.bodySm, color = C.fg3)
        }
    val form =
        @Composable {
            val kinds =
                @Composable { m: Modifier ->
                    ChoiceCard("Remote", "Reached at an address", web, m, lead = { Icon(I.web, 16.dp, C.fg3) }) {
                        web = true
                    }
                    ChoiceCard("Local", "A command on the Main PC", !web, m, lead = { Icon(I.devices, 16.dp, C.fg3) }) {
                        web = false
                    }
                }
            if (isPhone()) Column(verticalArrangement = Arrangement.spacedBy(Space.s8)) { kinds(Modifier) }
            else Row(horizontalArrangement = Arrangement.spacedBy(Space.s10)) { kinds(Modifier.weight(1f)) }
            FormPart(whereLabel(web)) {
                LineField(
                    whereLabel(web),
                    where,
                    { where = it },
                    Modifier.fillMaxWidth(),
                    placeholder = if (web) "https://mcp.example.com/mcp" else "npx -y @scope/server",
                    mono = true,
                ) {
                    test()
                }
            }
            FormPart("Name") {
                if (draft.name == null)
                    LineField("Name", name, { name = it }, Modifier.fillMaxWidth(), placeholder = "example") { test() }
                else Text(id, style = rowText(), color = C.fg, modifier = Modifier.padding(vertical = Space.s8))
            }
            if (why != null) Text(why, style = T.meta, color = C.warn, modifier = Modifier.spoken())
            if (web) {
                if (l.view.redirect != null) AuthFields(auth, l.view.redirect)
            } else Keys(keys, badKey) { test() }
            ProblemLine(l.ops.problem)
            when {
                t?.flag("browser") == true -> BrowserNote { l.tests.cancel(id) }
                t?.str("sign_in") != null -> SignInNote(id, t) { l.tests.signIn(id, browser::openUri) }
                t?.get("tools") != null -> {
                    FoundTools(id, tools, chosen) { chosen = it }
                    Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.End) {
                        Btn(
                            approveWord(some.size),
                            { draft.accept(some) {} },
                            kind = Kind.Primary,
                            enabled = some.isNotEmpty() && !l.ops.busy,
                            on = id,
                        )
                    }
                }
                else -> {
                    t?.str("failed")?.let { FailedBox("$id is not responding", "Nothing was added.", it) {} }
                    Row(
                        verticalAlignment = Alignment.CenterVertically,
                        horizontalArrangement = Arrangement.spacedBy(Space.s16),
                    ) {
                        Text(
                            "Its tools are listed for approval before anything is added.",
                            style = T.meta,
                            color = C.fg3,
                            modifier = Modifier.weight(1f),
                        )
                        Btn(if (busy) "Testing…" else "Test", { test() }, kind = Kind.Primary, enabled = ready)
                    }
                }
            }
        }
    if (isPhone())
        Glass(Modifier.fillMaxWidth()) { Column(verticalArrangement = Arrangement.spacedBy(Space.s16)) { form() } }
    else Column(verticalArrangement = Arrangement.spacedBy(Space.s16)) { form() }
}

/** The environment variables of a command. */
@Composable
private fun Keys(keys: SnapshotStateList<NewKey>, badKey: String?, test: () -> Unit) =
    Column(verticalArrangement = Arrangement.spacedBy(Space.s8)) {
        Row(
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(Space.s12),
        ) {
            Text(
                "Environment variables, such as an API key. Stored on the Main PC and not shown again.",
                style = T.meta,
                color = C.fg3,
                modifier = Modifier.weight(1f),
            )
            Btn("Add key", { keys += NewKey() }, icon = I.plus)
        }
        for (k in keys) key(k) {
            Row(
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(Space.s8),
            ) {
                LineField(
                    "Key name",
                    k.name,
                    { k.name = it },
                    Modifier.weight(1f).focusFirst(),
                    placeholder = "KEY_NAME",
                    mono = true,
                ) {}
                LineField(
                    "Value",
                    k.value,
                    { k.value = it },
                    Modifier.weight(1f),
                    placeholder = "Value",
                    secret = true,
                ) {
                    test()
                }
                IconBtn(I.close, "Remove this key", { keys -= k }, size = fieldHeight(), iconSize = 14.dp)
            }
        }
        if (badKey != null) Text(badKey, style = T.meta, color = C.warn, modifier = Modifier.spoken())
    }

private val SERVER_NAME = Regex("^[a-z0-9][a-z0-9-]{0,19}$") // `connections.NAME`
