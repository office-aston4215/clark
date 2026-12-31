package com.aston4215.clark.ui

import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.interaction.MutableInteractionSource
import androidx.compose.foundation.interaction.collectIsFocusedAsState
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.BoxWithConstraints
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxHeight
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.BasicTextField
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.compositionLocalOf
import androidx.compose.runtime.getValue
import androidx.compose.runtime.key
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.draw.drawBehind
import androidx.compose.ui.focus.FocusRequester
import androidx.compose.ui.focus.focusRequester
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.graphics.Path
import androidx.compose.ui.graphics.SolidColor
import androidx.compose.ui.graphics.drawscope.Stroke
import androidx.compose.ui.input.key.Key
import androidx.compose.ui.input.key.KeyEventType
import androidx.compose.ui.input.key.key
import androidx.compose.ui.input.key.onPreviewKeyEvent
import androidx.compose.ui.input.key.type
import androidx.compose.ui.platform.LocalFocusManager
import androidx.compose.ui.semantics.LiveRegionMode
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.heading
import androidx.compose.ui.semantics.liveRegion
import androidx.compose.ui.semantics.selected
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.TextRange
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.input.TextFieldValue
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.StateFlow
import kotlinx.serialization.json.JsonElement
import kotlinx.serialization.json.JsonObject

/**
 * One tab of the Browser page (board W-45). [agent] is the slug of the Agent whose tab it is, shown live from Clark's
 * own browser; else it is the owner's own, or a [report] made [by] an Agent. [step] is what the owner must do now
 * (null: nothing).
 */
data class WebTab(
    val id: String,
    val title: String = "",
    val url: String = "",
    val report: Boolean = false,
    val by: String? = null,
    val agent: String? = null,
    val step: String? = null,
    val back: Boolean = false,
    val forward: Boolean = false,
    /** Why the tab shows no page. */
    val problem: String? = null,
)

/** What the owner typed to sign in to [site] by hand; no data class, so that no text of it ever holds a value. */
class WebSignIn(val site: String, val user: String?, val password: String) {
    override fun toString() = "WebSignIn($site)"
}

/**
 * The tabs in their order and the one shown; [signIns] by tab, each until the owner answers whether to save it; [front]
 * counts the times the page must come to the front (a report, an owner's step).
 */
data class WebState(
    val tabs: List<WebTab> = emptyList(),
    val current: String? = null,
    val front: Int = 0,
    val signIns: Map<String, WebSignIn> = emptyMap(),
)

/** The tabs behind the Browser page (Windows only; the phone has none). */
interface WebTabs {
    val state: StateFlow<WebState>

    /** A new empty tab, now the current one. */
    fun new()

    fun select(id: String)

    /** Closing the last tab leaves a new one. */
    fun close(id: String)

    fun go(id: String, address: String)

    fun back(id: String)

    fun forward(id: String)

    fun reload(id: String)

    /** The question about the sign-in of [id] is over; [never]: not again for its site. */
    fun answered(id: String, never: Boolean = false)

    /** The page of [tab]; it draws over everything, so [shown] is false while something of the app lies there. */
    @Composable fun View(tab: WebTab, shown: Boolean, modifier: Modifier)
}

/** What is typed as an address: a web address, a file of this computer, or a host without its https. */
fun webAddress(typed: String): String {
    val t = typed.trim()
    return when {
        t.isEmpty() || Regex("(?i)(https?|file)://.*").matches(t) -> t
        Regex("[A-Za-z]:[\\\\/].*").matches(t) ->
            "file:///" + t.replace('\\', '/').replace("%", "%25").replace("#", "%23").replace(" ", "%20")
        Regex("(?i)(localhost|127\\.0\\.0\\.1)([:/].*)?").matches(t) -> "http://$t"
        else -> "https://$t"
    }
}

/** How the address field shows [url] while it is not edited: a file by its name, a site without its scheme. */
fun shownAddress(url: String): String =
    when {
        url.startsWith("file:") -> url.substringAfterLast('/').percentDecoded()
        else -> url.removePrefix("https://").removePrefix("http://").removeSuffix("/")
    }

private fun String.percentDecoded(): String {
    if ('%' !in this) return this
    val out = ArrayList<Byte>()
    var i = 0
    while (i < length) {
        val hex = if (this[i] == '%' && i + 2 < length) substring(i + 1, i + 3).toIntOrNull(16) else null
        if (hex != null) {
            out += hex.toByte()
            i += 3
        } else {
            out += this[i].toString().encodeToByteArray().asList()
            i++
        }
    }
    return out.toByteArray().decodeToString()
}

/** The page is where it stays: false while the strip moves (the browser's own window would cover the move). */
internal val LocalPageStill = compositionLocalOf { true }

/** The window's caption, for a page that draws its own drag area (null: none, or the shell draws it). */
internal val LocalChrome = compositionLocalOf<WindowChrome?> { null }

/** The folded conversation is open over the page. */
internal val LocalFoldOpen = compositionLocalOf { false }

@Composable
fun BrowserScreen(web: WebTabs) {
    val state by web.state.collectAsState()
    val current = state.tabs.firstOrNull { it.id == state.current }
    val names =
        watched(LocalShell.current.client, "agents") { v ->
                v?.rows("agents")?.associate { it.str("slug").orEmpty() to it.str("name").orEmpty() }
            }
            .orEmpty()
    val folded = LocalFolded.current
    val open by LocalShell.current.open.collectAsState()
    Column(Modifier.fillMaxSize().background(C.bg)) {
        Tabs(web, state)
        if (current == null) return@Column
        key(current.id) { Toolbar(web, current, names) }
        val signIn = state.signIns[current.id]
        if (current.step != null) StepBar(names[current.agent] ?: current.agent.orEmpty(), current.step)
        else if (signIn != null)
            key(current.id, signIn) { SaveBar(web, current, signIn, current.agent?.let { names[it] ?: it }) }
        // The page is a window of its own above the app's drawing: it ends beside or above what the app lays over it.
        val clear =
            when {
                folded && LocalFoldOpen.current -> Modifier.padding(end = (Layout.CHAT + 32).dp)
                folded -> Modifier.padding(bottom = 88.dp)
                Toast.bad && Toast.up -> Modifier.padding(bottom = 80.dp)
                else -> Modifier
            }
        Box(Modifier.weight(1f).fillMaxWidth().then(clear)) {
            when {
                current.problem != null ->
                    Notice(I.web, "This page did not open", current.problem, Modifier.align(Alignment.Center))
                current.url.isEmpty() -> NewTab(Modifier.align(Alignment.Center))
                else ->
                    key(current.id) {
                        web.View(current, open && LocalPageStill.current && Dialogs.open == 0, Modifier.fillMaxSize())
                    }
            }
        }
    }
}

/**
 * The top bar is drawn in hairlines alone, the rail's and the conversation's own: no fill, no colour (owner,
 * 2026-12-26).
 */
private val HAIRLINE = C.surface3

private fun Modifier.lineBelow() = drawBehind {
    val y = size.height - 0.5.dp.toPx()
    drawLine(HAIRLINE, Offset(0f, y), Offset(size.width, y), 1.dp.toPx())
}

/** The current tab's outline, open to the toolbar: it stands on the strip's hairline and breaks it. */
private fun Modifier.tabOutline() = drawBehind {
    val w = 1.dp.toPx()
    val h = w / 2
    val r = Radius.lg.toPx()
    drawLine(C.bg, Offset(w, size.height - h), Offset(size.width - w, size.height - h), w)
    drawPath(
        Path().apply {
            moveTo(h, size.height)
            lineTo(h, r + h)
            quadraticTo(h, h, r + h, h)
            lineTo(size.width - r - h, h)
            quadraticTo(size.width - h, h, size.width - h, r + h)
            lineTo(size.width - h, size.height)
        },
        HAIRLINE,
        style = Stroke(w),
    )
}

/** 44 high: tabs up to 220 wide that shrink together, the plus, and the rest moves the window. */
@Composable
private fun Tabs(web: WebTabs, state: WebState) {
    val chrome = LocalChrome.current
    val caption =
        if (chrome != null && LocalFolded.current) 138.dp else 0.dp // the window's buttons stand over the page then
    BoxWithConstraints(Modifier.fillMaxWidth().height(44.dp).lineBelow().padding(end = caption)) {
        if (chrome != null) chrome.DragArea(Modifier.fillMaxWidth().height(8.dp)) { Box(Modifier.fillMaxSize()) }
        val each = minOf(220.dp, (maxWidth - 8.dp - 40.dp - 40.dp) / state.tabs.size.coerceAtLeast(1) - 2.dp)
        Row(
            Modifier.fillMaxSize().padding(start = Space.s8, top = Space.s8),
            horizontalArrangement = Arrangement.spacedBy(Space.s2),
            verticalAlignment = Alignment.CenterVertically,
        ) {
            val at = state.tabs.indexOfFirst { it.id == state.current }
            for ((i, t) in state.tabs.withIndex()) key(t.id) {
                val on = i == at
                val shape = RoundedCornerShape(topStart = Radius.lg, topEnd = Radius.lg)
                val title = tabTitle(t)
                val source = remember { MutableInteractionSource() }
                Row(
                    Modifier.width(each)
                        .fillMaxHeight()
                        // a hairline parts two tabs neither of which is the current one
                        .then(
                            if (on) Modifier.tabOutline()
                            else if (i + 1 == at || i == state.tabs.lastIndex) Modifier
                            else
                                Modifier.drawBehind {
                                    val x = size.width + 0.5.dp.toPx()
                                    drawLine(
                                        HAIRLINE,
                                        Offset(x, 10.dp.toPx()),
                                        Offset(x, size.height - 10.dp.toPx()),
                                        1.dp.toPx(),
                                    )
                                }
                        )
                        .focusRing(source, shape)
                        .clickable(source, null, role = Role.Tab) { web.select(t.id) }
                        .semantics {
                            selected = on
                            contentDescription = title + if (t.step != null) ", needs you" else ""
                        }
                        .padding(start = Space.s12, end = Space.s6),
                    verticalAlignment = Alignment.CenterVertically,
                    horizontalArrangement = Arrangement.spacedBy(Space.s8),
                ) {
                    if (t.url.isNotEmpty() && each >= 72.dp) Icon(if (t.report) I.file else I.web, 15.dp, C.fg3)
                    Text(
                        title,
                        Modifier.weight(1f),
                        style = T.bodySm,
                        color = if (on) C.fg else C.fg3,
                        maxLines = 1,
                        overflow = TextOverflow.Ellipsis,
                    )
                    if (t.step != null) Dot(C.fg, 6.dp)
                    if (on || each >= 72.dp)
                        IconBtn(
                            I.close,
                            "Close $title",
                            { web.close(t.id) },
                            size = 22.dp,
                            iconSize = 12.dp,
                            shape = RoundedCornerShape(Radius.sm),
                        )
                }
            }
            IconBtn(I.plus, "New tab", web::new, size = 32.dp, iconSize = 14.dp)
            if (chrome != null) chrome.DragArea(Modifier.weight(1f).fillMaxHeight()) { Box(Modifier.fillMaxSize()) }
        }
    }
}

internal fun tabTitle(t: WebTab): String = t.title.ifBlank { shownAddress(t.url) }.ifBlank { "New tab" }

@Composable
private fun Toolbar(web: WebTabs, tab: WebTab, names: Map<String, String>) {
    val source = remember { MutableInteractionSource() }
    val focused by source.collectIsFocusedAsState()
    val focus = LocalFocusManager.current
    val field = remember { FocusRequester() }
    var typed by remember { mutableStateOf(TextFieldValue("")) }
    // Not edited, the field shows where the tab is; edited, the whole address, selected, as browsers do.
    LaunchedEffect(focused, if (focused) null else tab.url) {
        typed =
            if (focused) TextFieldValue(tab.url, TextRange(0, tab.url.length))
            else TextFieldValue(shownAddress(tab.url))
    }
    LaunchedEffect(Unit) { if (tab.url.isEmpty()) runCatching { field.requestFocus() } }
    Row(
        Modifier.fillMaxWidth().height(48.dp).lineBelow().padding(start = Space.s8, end = Space.s12),
        verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.spacedBy(Space.s2),
    ) {
        IconBtn(
            I.back,
            "Back",
            { web.back(tab.id) },
            size = 32.dp,
            color = if (tab.back) C.fg2 else C.fg5,
            enabled = tab.back,
        )
        IconBtn(
            I.chevronRight,
            "Forward",
            { web.forward(tab.id) },
            size = 32.dp,
            color = if (tab.forward) C.fg2 else C.fg5,
            enabled = tab.forward,
        )
        IconBtn(
            I.retry,
            "Reload",
            { web.reload(tab.id) },
            size = 32.dp,
            color = if (tab.url.isEmpty()) C.fg5 else C.fg2,
            enabled = tab.url.isNotEmpty(),
        )
        val shape = RoundedCornerShape(Radius.lg)
        Row(
            Modifier.padding(start = Space.s6)
                .weight(1f)
                .height(32.dp)
                .clip(shape)
                .border(1.dp, fade(if (focused) C.fg3 else HAIRLINE), shape)
                .padding(horizontal = Space.s12),
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(Space.s8),
        ) {
            if (tab.url.startsWith("https:")) Icon(I.lock, 13.dp, C.fg3)
            BasicTextField(
                typed,
                { typed = it },
                Modifier.weight(1f)
                    .focusRequester(field)
                    .semantics { contentDescription = "Address" }
                    .onPreviewKeyEvent {
                        when {
                            it.type != KeyEventType.KeyDown -> false
                            it.key == Key.Enter || it.key == Key.NumPadEnter -> {
                                if (typed.text.isNotBlank()) {
                                    web.go(tab.id, webAddress(typed.text))
                                    focus.clearFocus()
                                }
                                true
                            }
                            it.key == Key.Escape -> {
                                focus.clearFocus()
                                true
                            }
                            else -> false
                        }
                    },
                singleLine = true,
                textStyle = T.bodySm.copy(color = C.fg),
                cursorBrush = SolidColor(C.fg),
                interactionSource = source,
                decorationBox = { inner ->
                    Box {
                        if (typed.text.isEmpty()) Text("Type an address", style = T.bodySm, color = C.fg4)
                        inner()
                    }
                },
            )
            val from =
                when {
                    tab.agent != null -> "Opened by ${names[tab.agent] ?: tab.agent}"
                    tab.report -> "Report by ${tab.by ?: "Clark"}"
                    else -> null
                }
            if (from != null) Text(from, style = T.meta, color = C.fg3, maxLines = 1)
        }
    }
}

/** 40 high, over the page: the owner's own step (a two-step sign-in, a CAPTCHA). */
@Composable
private fun StepBar(agent: String, step: String) {
    Row(
        Modifier.fillMaxWidth()
            .height(40.dp)
            .lineBelow()
            .semantics { liveRegion = LiveRegionMode.Polite }
            .padding(horizontal = Space.s16),
        verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.spacedBy(Space.s10),
    ) {
        Dot(C.fg, 6.dp)
        Text("$agent needs you", style = T.bodySm.copy(fontWeight = FontWeight.SemiBold), color = C.fg, maxLines = 1)
        Text(
            "$step $agent goes on by itself.",
            Modifier.weight(1f),
            style = T.bodySm,
            color = C.fg3,
            maxLines = 1,
            overflow = TextOverflow.Ellipsis,
        )
    }
}

/** Over the page (board W-45b): whether to keep a sign-in as a credential, once Core says that it is new or changed. */
@Composable
private fun SaveBar(web: WebTabs, tab: WebTab, signIn: WebSignIn, agent: String?) {
    val client = LocalShell.current.client
    val ops = rememberOps(client)
    var found by remember {
        mutableStateOf<Pair<Boolean, String>?>(null)
    } // new (else changed), and the credential's name
    var done by remember { mutableStateOf(false) }
    fun values(): Map<String, JsonElement>? {
        val password = ops.secret(signIn.password) ?: return null
        val user = signIn.user?.let { ops.secret(it) ?: return null }
        return args("site" to signIn.site, "password" to password) +
            if (user == null) emptyMap() else mapOf("user" to user)
    }
    LaunchedEffect(Unit) {
        while (client.sealKey == null) delay(500) // not connected yet
        ops.run("cred.signin", JsonObject(values() ?: return@LaunchedEffect)) {
            val name = it.str("name")
            if (it.str("state") == "same" || name == null) web.answered(tab.id)
            else found = (it.str("state") == "new") to name
        }
    }
    val (new, name) = found ?: return
    fun save() {
        val a = JsonObject((values() ?: return) + args("agent" to tab.agent))
        ops.run("cred.signin_save", a) { done = true }
    }
    Row(
        Modifier.fillMaxWidth()
            .height(if (done) 40.dp else 56.dp)
            .lineBelow()
            .semantics { liveRegion = LiveRegionMode.Polite }
            .padding(start = Space.s16, end = Space.s12),
        verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.spacedBy(Space.s12),
    ) {
        if (done) {
            Text(
                when {
                    !new -> "Updated the password of $name."
                    agent != null -> "Saved as $name. $agent can sign in with it from now on."
                    else -> "Saved as $name. No Agent can use it until you allow it in Agents."
                },
                Modifier.weight(1f),
                style = T.bodySm,
                color = C.fg2,
                maxLines = 1,
                overflow = TextOverflow.Ellipsis,
            )
            Btn("Close", { web.answered(tab.id) }, kind = Kind.Quiet)
            return@Row
        }
        Icon(I.lock, 16.dp, C.fg2)
        Column(Modifier.weight(1f)) {
            Text(
                if (!new) "Update the saved password?" else "Save this sign-in for ${agent ?: "your Agents"}?",
                style = T.bodySm.copy(fontWeight = FontWeight.SemiBold),
                color = C.fg,
                maxLines = 1,
                overflow = TextOverflow.Ellipsis,
            )
            val problem = ops.problem
            Text(
                problem
                    ?: if (new) "${signIn.user ?: signIn.site}, saved as $name"
                    else "You signed in to ${signIn.site} with a new password for $name.",
                style = T.meta,
                color = if (problem == null) C.fg3 else C.dangerFg,
                maxLines = 1,
                overflow = TextOverflow.Ellipsis,
            )
        }
        Btn("Never for this site", { web.answered(tab.id, never = true) }, kind = Kind.Quiet)
        Btn("Not now", { web.answered(tab.id) })
        Btn(if (new) "Save" else "Update", { save() }, kind = Kind.Primary, enabled = !ops.busy)
    }
}

@Composable
private fun NewTab(modifier: Modifier) {
    Column(
        modifier.padding(Space.s16),
        horizontalAlignment = Alignment.CenterHorizontally,
        verticalArrangement = Arrangement.spacedBy(Space.s8),
    ) {
        Icon(I.web, 28.dp, C.fg3)
        Text("New tab", Modifier.padding(top = Space.s6).semantics { heading() }, style = T.headline, color = C.fg)
        Text("Type an address above. Reports from Clark open here too.", style = T.bodySm, color = C.fg3)
    }
}
