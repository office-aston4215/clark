package com.aston4215.clark.ui

import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.gestures.detectTapGestures
import androidx.compose.foundation.hoverable
import androidx.compose.foundation.interaction.MutableInteractionSource
import androidx.compose.foundation.interaction.collectIsHoveredAsState
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.ColumnScope
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.RowScope
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxHeight
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.ui.Alignment
import androidx.compose.ui.ExperimentalComposeUiApi
import androidx.compose.ui.Modifier
import androidx.compose.ui.backhandler.BackHandler
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.input.pointer.PointerIcon
import androidx.compose.ui.input.pointer.pointerHoverIcon
import androidx.compose.ui.input.pointer.pointerInput
import androidx.compose.ui.platform.LocalFocusManager
import androidx.compose.ui.platform.LocalUriHandler
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.heading
import androidx.compose.ui.semantics.selected
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp

/** The page that adds a connection; no account or server can have this name. */
internal const val ADD = "+"

/** The form for a server that is not among the services offered by name; reached from [ADD]. */
internal const val OTHER = "+other"

/** What the pages of Connections share. */
internal class Links(
    val client: UiClient,
    val ops: OpRunner,
    val tests: McpTests,
    val google: GoogleSignIn,
    val way: Way,
    val view: ConnectionsView,
)

/** One line of the list: an account's email or a server's name is its [key]. */
private class Link(val key: String, val glyph: Glyph, val look: Look, val brand: Brand?, val title: String = key)

/**
 * The Connections page (boards W-50a, A-50a; D-FR): Google accounts and MCP servers in one list, everything about one
 * beside it (Windows) or behind it (phone). What an Agent may use is set on the Agent's page, not here. Sign-ins open
 * in this device's browser and come back through the tunnel.
 */
@Composable
@OptIn(ExperimentalComposeUiApi::class)
fun ConnectionsScreen(client: UiClient, open: String? = null) {
    val view = watchedAs<ConnectionsView>(client, "connections")
    val scope = rememberCoroutineScope()
    val browser = LocalUriHandler.current
    val ops = rememberOps(client)
    val tests = remember { McpTests.of(client) }
    DisposableEffect(tests) {
        tests.enter()
        onDispose(tests::leave)
    }
    val google = remember { GoogleSignIn(client, scope, browser::openUri) }
    val store = LocalShell.current.store
    remember(tests, store) { tests.keep(store) }
    val phone = isPhone()
    val way = remember { Way(open) }
    if (view == null) {
        val wait = @Composable { Loaded(view, client, "connections", skeleton = { Connections() }) {} }
        if (phone)
            PageColumn {
                PageHeader("Connections")
                wait()
            }
        else TwoCards({ wait() }) {}
        return
    }
    LaunchedEffect(view.mcp) { tests.seen(view.mcp) } // before the page that tests what has no result
    val servers = view.mcp.filter { it.name !in tests.drafts }
    val accounts =
        view.google.map { Link(it.email, I.google, accountLook(it, google.account == it.email), Brand.Google) }
    val links = servers.map {
        Link(
            it.name,
            if (it.transport == "http") I.web else I.devices,
            serverLook(it, tests.results[it.name], tests.declined),
            brandOf(it.service),
            titleOf(it, view),
        )
    }
    val keys = accounts.map { it.key } + links.map { it.key }
    val first = remember(keys) { view.google.firstOrNull { it.signIn }?.email ?: keys.firstOrNull() ?: ADD }
    val shown = way.picked?.takeIf { it == ADD || it == OTHER || it in keys } ?: if (phone) null else first
    val go: (String?) -> Unit = {
        google.read(if (shown == ADD) "" else shown)
        ops.problem = null
        way.go(it)
    }
    val back = { go(if (shown == OTHER) ADD else null) }
    BackHandler(enabled = phone && shown != null) { back() } // Android back: the list first
    val l = Links(client, ops, tests, google, way, view)
    val page: @Composable (String) -> Unit = { key ->
        val account = view.google.firstOrNull { it.email == key }
        val server = servers.firstOrNull { it.name == key }
        if (!phone) Stale(client, "connections", onCard = true) // the phone has it under its header: PhoneHead
        when {
            key == ADD -> AddPage(l)
            key == OTHER -> OtherServerPage(l)
            account != null -> AccountPage(l, account)
            server != null -> ServerPage(l, server)
        }
    }
    if (phone)
        FadeSwap(shown, Modifier.fillMaxSize()) { key ->
            if (key == null) PhoneConnections(client, accounts, links, go)
            else PhoneBack(back) { PageColumn(Modifier.leavesFields()) { page(key) } }
        }
    else
        TwoCards({
            ListPart("Google accounts", accounts, shown, go)
            Spacer(Modifier.height(Space.s18))
            ListPart("MCP servers", links, shown, go)
            Spacer(Modifier.height(Space.s14))
            Item(I.plus, null, "Add a connection", null, shown == ADD || shown == OTHER) { go(ADD) }
        }) {
            FadeSwap(shown, Modifier.fillMaxSize()) { key ->
                Column(
                    Modifier.fillMaxSize()
                        .verticalScroll(rememberScrollState())
                        .leavesFields()
                        .padding(
                            start = Space.s28,
                            end = Space.s28,
                            top = Space.s22,
                            bottom = if (LocalFolded.current) 80.dp else Space.s24,
                        ),
                    verticalArrangement = Arrangement.spacedBy(Space.s20),
                ) {
                    page(key ?: ADD)
                }
            }
        }
}

/** Windows: the list's card and the picked connection's, both as high as the window. */
@Composable
private fun TwoCards(list: @Composable ColumnScope.() -> Unit, sheet: @Composable () -> Unit) =
    Row(
        Modifier.fillMaxSize().padding(start = Space.s28, end = Space.s28, top = Space.s22, bottom = Space.s28),
        horizontalArrangement = Arrangement.spacedBy(Space.s14),
    ) {
        val card = RoundedCornerShape(Radius.card)
        Column(
            Modifier.width(236.dp)
                .fillMaxHeight()
                .glass(card, C.glassSheet, sheetBrush)
                .verticalScroll(rememberScrollState())
                .padding(horizontal = Space.s10, vertical = Space.s20)
        ) {
            Text(
                "Connections",
                style = T.pageTitle,
                color = C.fg,
                modifier = Modifier.padding(start = Space.s10, bottom = Space.s18).semantics { heading() },
            )
            list()
        }
        Box(Modifier.weight(1f).fillMaxHeight().glass(card, C.glassSheet, sheetBrush)) { sheet() }
    }

/** A press beside a field takes the cursor out of it. */
@Composable
private fun Modifier.leavesFields(): Modifier {
    val focus = LocalFocusManager.current
    return pointerInput(Unit) { detectTapGestures { focus.clearFocus() } }
}

@Composable
private fun ColumnScope.ListPart(title: String, links: List<Link>, shown: String?, go: (String) -> Unit) {
    Text(
        title,
        style = T.meta,
        color = C.fg3,
        modifier = Modifier.padding(start = Space.s10, bottom = Space.s6).semantics { heading() },
    )
    for (link in links) Item(link.glyph, link.brand, link.title, link.look, link.key == shown) { go(link.key) }
    if (links.isEmpty())
        Text(
            "None yet",
            style = T.meta,
            color = C.fg4,
            modifier = Modifier.padding(horizontal = Space.s10, vertical = Space.s4),
        )
}

@Composable
private fun Item(glyph: Glyph, brand: Brand?, name: String, look: Look?, on: Boolean, onClick: () -> Unit) {
    val source = remember { MutableInteractionSource() }
    val hover by source.collectIsHoveredAsState()
    val shape = RoundedCornerShape(Radius.lg)
    val color = fade(if (on || hover) C.fg else C.fg3)
    Row(
        Modifier.fillMaxWidth()
            .padding(bottom = Space.s2)
            .heightIn(min = if (look == null) 36.dp else 50.dp)
            .focusRing(source, shape)
            .clip(shape)
            .background(fade(if (on) C.tint3 else if (hover) C.tint1 else Color.Transparent))
            .hoverable(source)
            .clickable(source, null, role = Role.Tab, onClick = onClick)
            .pointerHoverIcon(PointerIcon.Hand)
            .semantics { selected = on }
            .padding(horizontal = Space.s10),
        verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.spacedBy(Space.s10),
    ) {
        if (brand != null) BrandMark(brand, 16.dp) else Icon(glyph, 16.dp, color)
        Column(Modifier.weight(1f)) {
            Text(
                name,
                style = T.bodySm,
                color = if (look == null) color else C.fg,
                maxLines = 1,
                overflow = TextOverflow.Ellipsis,
            )
            if (look != null)
                Text(look.word, style = T.meta, color = look.color, maxLines = 1, overflow = TextOverflow.Ellipsis)
        }
    }
}

/** The phone's header with what stands under it on each page here. */
@Composable
internal fun PhoneHead(client: UiClient, title: String, actions: @Composable RowScope.() -> Unit = {}) {
    PageHeader(title, actions = actions)
    Stale(client, "connections")
}

@Composable
private fun PhoneConnections(client: UiClient, accounts: List<Link>, servers: List<Link>, go: (String) -> Unit) =
    PageColumn {
        PhoneHead(client, "Connections")
        for ((title, links) in listOf("Google accounts" to accounts, "MCP servers" to servers)) Section(
            title,
            Modifier.fillMaxWidth(),
        ) {
            links.forEachIndexed { i, link ->
                ListLine(link.glyph, link.title, link.look.word, link.look.color, i == 0, link.brand) { go(link.key) }
            }
            if (links.isEmpty()) Empty("None yet")
        }
        Btn("Add a connection", { go(ADD) }, Modifier.fillMaxWidth(), icon = I.plus)
    }
