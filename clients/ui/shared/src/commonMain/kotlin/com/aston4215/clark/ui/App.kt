package com.aston4215.clark.ui

import androidx.compose.animation.AnimatedVisibility
import androidx.compose.animation.AnimatedVisibilityScope
import androidx.compose.animation.Crossfade
import androidx.compose.animation.animateColorAsState
import androidx.compose.animation.core.Animatable
import androidx.compose.animation.core.CubicBezierEasing
import androidx.compose.animation.core.Easing
import androidx.compose.animation.core.FastOutLinearInEasing
import androidx.compose.animation.core.FiniteAnimationSpec
import androidx.compose.animation.core.animateDpAsState
import androidx.compose.animation.core.snap
import androidx.compose.animation.core.tween
import androidx.compose.animation.fadeIn
import androidx.compose.animation.fadeOut
import androidx.compose.animation.slideInHorizontally
import androidx.compose.animation.slideOutHorizontally
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.hoverable
import androidx.compose.foundation.interaction.MutableInteractionSource
import androidx.compose.foundation.interaction.collectIsHoveredAsState
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.BoxWithConstraints
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.IntrinsicSize
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.WindowInsets
import androidx.compose.foundation.layout.fillMaxHeight
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.offset
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.safeDrawing
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.layout.widthIn
import androidx.compose.foundation.layout.windowInsetsPadding
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.compositionLocalOf
import androidx.compose.runtime.derivedStateOf
import androidx.compose.runtime.getValue
import androidx.compose.runtime.key
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.runtime.staticCompositionLocalOf
import androidx.compose.ui.Alignment
import androidx.compose.ui.ExperimentalComposeUiApi
import androidx.compose.ui.Modifier
import androidx.compose.ui.backhandler.BackHandler
import androidx.compose.ui.draw.alpha
import androidx.compose.ui.draw.clip
import androidx.compose.ui.draw.clipToBounds
import androidx.compose.ui.draw.drawBehind
import androidx.compose.ui.draw.rotate
import androidx.compose.ui.draw.shadow
import androidx.compose.ui.focus.focusProperties
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.input.key.Key
import androidx.compose.ui.input.key.KeyEventType
import androidx.compose.ui.input.key.isAltPressed
import androidx.compose.ui.input.key.isCtrlPressed
import androidx.compose.ui.input.key.isShiftPressed
import androidx.compose.ui.input.key.key
import androidx.compose.ui.input.key.onPreviewKeyEvent
import androidx.compose.ui.input.key.type
import androidx.compose.ui.input.pointer.PointerIcon
import androidx.compose.ui.input.pointer.pointerHoverIcon
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.ui.platform.LocalFocusManager
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.paneTitle
import androidx.compose.ui.semantics.selected
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.IntOffset
import androidx.compose.ui.unit.dp
import kotlin.math.abs
import kotlin.math.roundToInt
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.distinctUntilChanged
import kotlinx.coroutines.flow.map
import kotlinx.serialization.json.JsonObject

/** The pages in rail order (D-FE); each sits one layer deeper on the aurora than the one before. */
enum class Page(val label: String, val glyph: Glyph) {
    Home("Home", I.home),
    Agents("Agents", I.agents),
    Memory("Memory", I.memory),
    Devices("Devices", I.devices),
    /** Only with [Shell.web] (Windows): the phone has no Browser page (board W-45). */
    Browser("Browser", I.web),
    Connections("Connections", I.connections),
    Settings("Settings", I.settings);

    /** How deep on the aurora a place between the pages is: Browser covers the aurora, so it takes no layer of it. */
    companion object {
        fun depth(at: Float): Float = if (at <= 3f) at else maxOf(3f + (at - 3f) / 2, at - 1f)
    }
}

/** What a page needs from the shell: the client, the status view, navigation and the phone's extra actions. */
class Shell(
    val client: UiClient,
    val status: StateFlow<JsonObject?>,
    val wide: Boolean,
    val go: (Page) -> Unit,
    /** Android only: the app's own screens (sign-in and permissions), shown in Settings. */
    val extra: List<Pair<String, () -> Unit>>,
    val unlock: suspend () -> Boolean,
    /** The talk this device holds now, for the chat's waveform, live line and Mute. */
    val hereTalk: StateFlow<HereTalk?>? = null,
    /** The owner can see the app now: in front and not minimized (Windows), resumed and touched since (Android). */
    val onScreen: StateFlow<Boolean> = MutableStateFlow(true),
    /** The emergency stop's one switch. */
    val stop: StopSwitch = StopSwitch(client, MemoryStore()),
    /** The window is open: visible and not minimized (Windows), whatever has the focus. */
    val open: StateFlow<Boolean> = MutableStateFlow(true),
    /** The Browser page's tabs (null: this device has no such page). */
    val web: WebTabs? = null,
    /** What this device keeps between runs, for a page that remembers how the owner left it (Home's Usage unit). */
    val store: Store = MemoryStore(),
) {
    val pages: List<Page>
        get() = if (web != null) Page.entries else Page.entries - Page.Browser

    private var settings: SettingsPage? = null

    /** Opens one page of Settings. */
    fun go(to: SettingsPage) {
        settings = to
        go(Page.Settings)
    }

    /** The page [go] asked for, once: Settings opens as usual the next time. */
    internal fun settingsPage(): SettingsPage? = settings.also { settings = null }
}

/**
 * A talk on this device: muted or not, what was last said, its sound now (0..1), and the Mute toggle (null: no button
 * here).
 */
class HereTalk(val muted: Boolean, val said: String?, val level: StateFlow<Float>, val mute: (() -> Unit)?)

/** The height of a waveform's [bar], 0.2 in silence to 1, at [level] (RMS 0..1: speech is about 0.05 to 0.3). */
fun barScale(level: Float, bar: Int): Float = (0.2f + 4f * level * (0.6f + (bar * 37 % 10) / 25f)).coerceAtMost(1f)

val LocalShell = staticCompositionLocalOf<Shell> { error("no shell") }

/** Phone: the menu button a page header puts before its title (null on Windows). */
val LocalMenuButton = compositionLocalOf<(@Composable () -> Unit)?> { null }

/** False while something covers the conversation (the phone's drawer): it marks nothing read then. */
val LocalChatShown = compositionLocalOf { true }

/** The window's own caption (Windows draws a frameless window; spec decision 2026-12-20). */
interface WindowChrome {
    @Composable fun DragArea(modifier: Modifier, content: @Composable () -> Unit)

    /** The maximize caption button, so the system shows Snap Layouts over it. */
    @Composable fun MaximizeArea(modifier: Modifier, content: @Composable () -> Unit) = Box(modifier) { content() }

    /** The window is maximized now (state-backed: reading it in composition recomposes on change). */
    val maximized: Boolean
        get() = false

    fun minimize()

    fun toggleMaximize()

    fun close()
}

/**
 * The system's reduced-motion setting, which each host keeps current, and the interface's durations and easing (the
 * prototype's Motion.cs): with reduced motion every [spec] snaps.
 */
object Motion {
    val reduced = mutableStateOf(false)
    const val HOVER = 120
    const val PAGE = 160
    const val SCRIM = 200
    const val PANEL = 300
    const val TOAST = 400
    /** The easing of everything that enters (prototype Motion.Ease). */
    val ease = CubicBezierEasing(0.16f, 1f, 0.3f, 1f)

    fun <T> spec(ms: Int, easing: Easing = ease): FiniteAnimationSpec<T> =
        if (reduced.value) snap() else tween(ms, easing = easing)
}

/** A colour that fades to [target] in [ms] (hover and selection), at once with reduced motion. */
@Composable fun fade(target: Color, ms: Int = Motion.HOVER): Color = animateColorAsState(target, Motion.spec(ms)).value

/** `unlock` runs before the emergency stop is cleared: Android asks for the phone's unlock; true goes on. */
@Composable
fun App(
    client: UiClient,
    wide: Boolean,
    extra: List<Pair<String, () -> Unit>> = emptyList(),
    unlock: suspend () -> Boolean = { true },
    chrome: WindowChrome? = null,
    /** The page shown first; null on the phone is the conversation. */
    start: Page? = if (wide) Page.Home else null,
    hereTalk: StateFlow<HereTalk?>? = null,
    onScreen: StateFlow<Boolean> = MutableStateFlow(true),
    store: Store? = null,
    /** The process's one switch: it outlives this composition. */
    stop: StopSwitch? = null,
    open: StateFlow<Boolean> = MutableStateFlow(true),
    web: WebTabs? = null,
) {
    ClarkTheme {
        val status = remember(client) { client.watch("status") }
        DisposableEffect(status) {
            onDispose { client.unwatch(status) }
        } // on the phone the client outlives this composition
        var page by remember { mutableStateOf(start) }
        var before by remember { mutableStateOf<Page?>(null) } // Alt+Left goes back to it
        val go: (Page) -> Unit = {
            if (it != page) {
                before = page
                page = it
            }
        }
        val switch = remember { stop ?: StopSwitch(client, MemoryStore()) }
        val shell =
            remember(wide) {
                Shell(
                    client,
                    status,
                    wide,
                    go,
                    extra,
                    unlock,
                    hereTalk,
                    onScreen,
                    switch,
                    open,
                    web,
                    store ?: MemoryStore(),
                )
            }
        if (web != null)
            LaunchedEffect(web) {
                web.state.map { it.front }.distinctUntilChanged().collect { if (it > 0) go(Page.Browser) }
            }
        CompositionLocalProvider(LocalShell provides shell) {
            Box(Modifier.fillMaxSize().background(C.bg)) {
                if (wide) WideShell(page ?: Page.Home, go, { before?.let { go(it) } }, chrome, store)
                else NarrowShell(page) { page = it }
                Toast.Host()
            }
        }
    }
}

@Composable
fun PageContent(page: Page) {
    val shell = LocalShell.current
    when (page) {
        Page.Home -> HomeScreen(shell.client, shell.status)
        Page.Agents -> AgentsScreen(shell.client)
        Page.Memory -> MemoryScreen(shell.client)
        Page.Devices -> DevicesScreen(shell.client)
        Page.Browser -> shell.web?.let { BrowserScreen(it) }
        Page.Connections -> ConnectionsScreen(shell.client)
        Page.Settings -> SettingsScreen(shell.client, remember { shell.settingsPage() })
    }
}

/** Presses the emergency stop; clearing asks for the phone's unlock first. */
suspend fun setStop(shell: Shell, on: Boolean) {
    if (on || shell.unlock()) shell.stop.set(on)
}

/** The Windows layout at a window width: the conversation as a column from 1280, else folded. */
object Layout {
    const val COLUMN_FROM = 1280f
    const val CHAT = 380f

    fun column(width: Float) = width >= COLUMN_FROM

    /** The folded bar's width: 380, less where the window is too narrow (rail 60, margins 16 each side). */
    fun foldWidth(width: Float) = minOf(CHAT, width - 60f - 32f)

    fun panelHeight(height: Float) = minOf(620f, height - 56f)
}

/**
 * Windows: rail | the page on the aurora | the conversation, 380 wide; below 1280 the conversation folds to a bar over
 * the page's bottom right that opens to a panel (D-FG).
 */
@Composable
private fun WideShell(page: Page, go: (Page) -> Unit, back: () -> Unit, chrome: WindowChrome?, store: Store?) {
    var open by remember { mutableStateOf(store?.read("chat_open") == "true") }
    fun setOpen(on: Boolean) {
        open = on
        store?.write("chat_open", on.toString())
    }
    val chat = LocalShell.current.client.let { client -> remember(client) { ChatState.of(client) } }
    val pages = LocalShell.current.pages
    LaunchedEffect(chat.goTo) {
        if (chat.goTo != null) open = true
    } // a folded conversation unfolds; the owner's own choice stays stored
    BoxWithConstraints(
        Modifier.fillMaxSize().onPreviewKeyEvent { e ->
            if (e.type != KeyEventType.KeyDown) return@onPreviewKeyEvent false
            val digit = listOf(Key.One, Key.Two, Key.Three, Key.Four, Key.Five, Key.Six, Key.Seven).indexOf(e.key)
            when {
                e.isCtrlPressed && !e.isShiftPressed && digit in pages.indices -> {
                    go(pages[digit])
                    true
                }
                e.isAltPressed && e.key == Key.DirectionLeft -> {
                    back()
                    true
                }
                e.isCtrlPressed && e.isShiftPressed && e.key == Key.C -> {
                    setOpen(!open)
                    true
                }
                else -> false
            }
        }
    ) {
        val column = Layout.column(maxWidth.value)
        Row(Modifier.fillMaxSize()) {
            Rail(page, go)
            Box(Modifier.weight(1f).fillMaxHeight().clipToBounds()) {
                CompositionLocalProvider(
                    LocalFolded provides !column,
                    LocalFoldOpen provides open,
                    LocalChrome provides chrome,
                ) {
                    PageStrip(page)
                }
                if (chrome != null && page != Page.Browser)
                    chrome.DragArea(Modifier.fillMaxWidth().height(22.dp)) { Box(Modifier.fillMaxSize()) }
            }
            if (column)
                Box(
                    Modifier.width(Layout.CHAT.dp)
                        .fillMaxHeight()
                        .drawBehind {
                            edge(Side.Left, C.surface3)
                        }
                        .padding(start = 1.dp) // the conversation's own background would cover the line
                ) {
                    Chat(chrome)
                }
        }
        if (!column) {
            // The bar, or the panel it grows into (prototype ChatBox): one frame whose height moves in 400 ms.
            val shape = RoundedCornerShape(Radius.x2)
            val high by
                animateDpAsState(if (open) Layout.panelHeight(maxHeight.value - 16f).dp else BAR, Motion.spec(400))
            Column(
                Modifier.align(Alignment.BottomEnd)
                    .padding(end = Space.s16, bottom = Space.s16)
                    .width(Layout.foldWidth(maxWidth.value).dp)
                    .height(high)
                    .shadow(if (open) 40.dp else 16.dp, shape)
                    .clip(shape)
                    .background(C.surface)
                    .border(1.dp, C.lineSolid, shape)
                    .padding(1.dp)
                    .semantics { paneTitle = "Conversation" }
            ) {
                ChatBar(open) { setOpen(!open) }
                if (open || high > BAR) Box(Modifier.weight(1f)) { Chat(null, header = false) }
            }
        }
        if (chrome != null) Caption(chrome, Modifier.align(Alignment.TopEnd))
    }
}

/** True where the folded conversation lies over the page's bottom right: a page that fills the window ends above it. */
internal val LocalFolded = androidx.compose.runtime.staticCompositionLocalOf { false }

/** The folded conversation's height. */
private val BAR = 56.dp

/**
 * The bar of the folded conversation (prototype ChatBox): Clark's orb, "Clark" over Clark's last line, what waits, and
 * a chevron; over the open panel it is 44 high with Clark's state, and a click folds the panel. Ctrl+Shift+C does the
 * same.
 */
@Composable
private fun ChatBar(open: Boolean, toggle: () -> Unit) {
    val shell = LocalShell.current
    val status by shell.status.collectAsState()
    val connection by shell.client.connection.collectAsState()
    val feed by remember(shell.client) { ChatState.of(shell.client) }.feed.collectAsState()
    val pending by shell.stop.pending.collectAsState()
    val errors by shell.client.viewErrors.collectAsState()
    val (_, dim) = shellState()
    val waiting = (status?.rows("approvals")?.size ?: 0) + feed.items.count(::isUnreadReport)
    val last =
        remember(feed.items) { feed.items.firstOrNull { it.str("from") == "core" }?.str("body")?.let(::firstWords) }
    Row(
        Modifier.fillMaxWidth()
            .height(if (open) 44.dp else BAR - 2.dp)
            .drawBehind {
                if (open) edge(Side.Bottom, C.surface3)
            }
            .clickable(
                role = Role.Button,
                onClickLabel = if (open) "Fold the conversation" else "Open the conversation",
                onClick = toggle,
            )
            .pointerHoverIcon(PointerIcon.Hand)
            .padding(horizontal = Space.s14),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        CoreOrb(connection, coreNow(feed, errors), clarkNow(watched(shell.client, "agents") { it }, errors), 32.dp)
        Column(Modifier.padding(start = Space.s12).weight(1f)) {
            Text("Clark", style = T.body.copy(fontWeight = FontWeight.SemiBold), color = C.fg)
            if (open) StatusLine(connection, coreNow(feed, errors), pending)
            else if (last != null)
                Text(last, style = T.meta, color = C.fg4, maxLines = 1, overflow = TextOverflow.Ellipsis)
        }
        if (waiting > 0) CountBadge(waiting, Modifier.padding(horizontal = Space.s12).alpha(if (dim) 0.5f else 1f))
        Icon(I.chevronRight, 16.dp, C.fg4, Modifier.rotate(if (open) 90f else -90f))
    }
}

/** A screen outside the shell (setup) in the frameless window: a drag strip and the caption buttons over it. */
@Composable
fun Framed(chrome: WindowChrome, content: @Composable () -> Unit) {
    Box(Modifier.fillMaxSize().background(C.bg)) {
        content()
        chrome.DragArea(Modifier.fillMaxWidth().height(32.dp).padding(end = 138.dp)) { Box(Modifier.fillMaxSize()) }
        Caption(chrome, Modifier.align(Alignment.TopEnd))
    }
}

/**
 * Minimize, maximize (restore while maximized) and close, 46 x 32 as Windows draws them; close lights #C42B1C. They
 * take no keyboard focus (the system menu, Alt+Space, is the keyboard's way).
 */
@Composable
private fun Caption(chrome: WindowChrome, modifier: Modifier) {
    Row(modifier.height(32.dp)) {
        CaptionButton(I.minimize, "Minimize", chrome::minimize)
        chrome.MaximizeArea(Modifier) {
            CaptionButton(
                if (chrome.maximized) I.restore else I.maximize,
                if (chrome.maximized) "Restore" else "Maximize",
                chrome::toggleMaximize,
            )
        }
        CaptionButton(I.closeWindow, "Close", chrome::close, close = true)
    }
}

@Composable
private fun CaptionButton(glyph: Glyph, label: String, onClick: () -> Unit, close: Boolean = false) {
    val source = remember { MutableInteractionSource() }
    val hover by source.collectIsHoveredAsState()
    Box(
        Modifier.size(46.dp, 32.dp)
            .background(if (hover) (if (close) Color(0xFFC42B1C) else C.tint2) else Color.Transparent)
            .hoverable(source)
            .clickable(source, null, role = Role.Button, onClick = onClick)
            .focusProperties { canFocus = false }
            .semantics { contentDescription = label },
        contentAlignment = Alignment.Center,
    ) {
        Icon(glyph, 10.dp, if (hover) C.fg else C.fg3)
    }
}

/** An amber count (approvals waiting), as the prototype's rail and folded bar show it. */
@Composable
private fun CountBadge(count: Int, modifier: Modifier = Modifier) {
    Box(
        modifier.height(16.dp).widthIn(min = 16.dp).clip(CircleShape).background(C.warn).padding(horizontal = Space.s4),
        contentAlignment = Alignment.Center,
    ) {
        Text(if (count > 99) "99+" else "$count", style = T.caption.num, color = C.black)
    }
}

/** The mark on its 40 black tile (the rail, the drawer). */
@Composable
private fun LogoTile(modifier: Modifier = Modifier) {
    val shape = RoundedCornerShape(Radius.xl)
    Box(
        modifier.size(40.dp).clip(shape).background(C.black).border(1.dp, C.lineSolid, shape),
        contentAlignment = Alignment.Center,
    ) {
        Logo()
    }
}

/** The 60-wide rail: the mark, the pages, then the emergency stop and Settings at the bottom. */
@Composable
private fun Rail(page: Page, go: (Page) -> Unit) {
    val shell = LocalShell.current
    val status by shell.status.collectAsState()
    val waiting = status?.rows("approvals")?.size ?: 0
    val (_, dim) = shellState()
    Column(
        Modifier.width(60.dp)
            .fillMaxHeight()
            .drawBehind {
                edge(Side.Right, C.surface3)
            }
            .padding(top = Space.s14, bottom = Space.s10),
        horizontalAlignment = Alignment.CenterHorizontally,
        verticalArrangement = Arrangement.spacedBy(Space.s4),
    ) {
        LogoTile(Modifier.padding(bottom = Space.s16))
        for (p in shell.pages) if (p != Page.Settings)
            Box {
                IconBtn(
                    p.glyph,
                    p.label + if (p == Page.Agents && waiting > 0) ", $waiting waiting" else "",
                    { go(p) },
                    selected = p == page,
                    iconSize = 18.dp,
                )
                if (p == Page.Agents && waiting > 0)
                    CountBadge(
                        waiting,
                        Modifier.align(Alignment.TopEnd).offset(4.dp, (-2).dp).alpha(if (dim) 0.5f else 1f),
                    )
            }
        Spacer(Modifier.weight(1f))
        val pending by shell.stop.pending.collectAsState()
        Box {
            IconBtn(
                I.stop,
                if (pending == true) "Emergency stop, stopping, not confirmed" else "Emergency stop",
                { shell.stop.set(true) },
                color = C.dangerFg,
                iconSize = 18.dp,
            )
            if (pending == true) Box(Modifier.align(Alignment.TopEnd)) { Spinner(10.dp, C.warn) }
        }
        IconBtn(I.settings, "Settings", { go(Page.Settings) }, selected = page == Page.Settings, iconSize = 18.dp)
    }
}

private val pageEase = CubicBezierEasing(0.65f, 0f, 0.35f, 1f)
private val durations =
    intArrayOf(450, 450, 600, 700, 780, 850) // by page distance; a third of board W-20's, which the owner found slow

/**
 * The pages on one strip of aurora (owner rule 2026-12-20): a deeper page sits lower; going to it moves the strip and
 * the page up together. While moving, the page left and the page reached are both drawn. Reduced motion: it jumps.
 */
@Composable
private fun PageStrip(page: Page) {
    val aurora = rememberAurora()
    val offset = remember { Animatable(page.ordinal.toFloat()) }
    val still by remember(page) { derivedStateOf { offset.value == page.ordinal.toFloat() } }
    var from by remember { mutableStateOf(page) }
    LaunchedEffect(page) {
        val distance = abs(offset.value - page.ordinal).roundToInt().coerceIn(0, 5)
        if (Motion.reduced.value) offset.snapTo(page.ordinal.toFloat())
        else offset.animateTo(page.ordinal.toFloat(), tween(durations[distance], easing = pageEase))
        from = page
    }
    val (stopped, dim) = shellState()
    BoxWithConstraints(Modifier.fillMaxSize()) {
        if (aurora != null) AuroraStrip(aurora, { Page.depth(offset.value) }, still = stopped || Motion.reduced.value)
        val layer =
            with(LocalDensity.current) { (maxOf(maxWidth.toPx() / STRIP_W, maxHeight.toPx() / LAYER_H) * LAYER_H) }
        for (p in listOf(from, page).distinct()) key(
            p
        ) { // keyed: the page reached keeps its state when the one left goes
            Box(
                Modifier.fillMaxSize()
                    .offset { IntOffset(0, ((p.ordinal - offset.value) * layer).roundToInt()) }
                    .alpha(if (dim) 0.5f else 1f)
            ) {
                CompositionLocalProvider(LocalPageStill provides (still && p == page)) { PageContent(p) }
            }
        }
    }
}

/** The aurora holds still while the emergency stop is on (W-83); the page dims to half while not connected (W-84). */
@Composable
internal fun shellState(): Pair<Boolean, Boolean> {
    val shell = LocalShell.current
    val status by shell.status.collectAsState()
    val connection by shell.client.connection.collectAsState()
    val closed = connection as? Connection.Closed
    return (status?.flag("emergency_stop") == true) to (closed != null && closed.code != OUTDATED)
}

/** Android: the conversation first; the pages in the drawer (board A-11). */
@Composable
@OptIn(ExperimentalComposeUiApi::class)
private fun NarrowShell(shown: Page?, go: (Page?) -> Unit) {
    var menu by remember { mutableStateOf(false) }
    val chat = LocalShell.current.client.let { client -> remember(client) { ChatState.of(client) } }
    LaunchedEffect(chat.goTo) {
        if (chat.goTo != null) {
            menu = false
            go(null)
        }
    }
    BackHandler(enabled = shown != null && !menu) { go(null) } // back from a page is the conversation
    BackHandler(enabled = menu) { menu = false } // the drawer closes first
    val focus = LocalFocusManager.current
    val menuButton: @Composable () -> Unit = {
        IconBtn(
            I.menu,
            "Open menu",
            {
                focus.clearFocus()
                menu = true
            },
            size = 44.dp,
            iconSize = 20.dp,
            color = if (shown == null) C.fg else C.fg3,
        )
    }
    CompositionLocalProvider(LocalMenuButton provides menuButton) {
        // the status bar, the home bar and the keyboard are the system's: the backdrops run under them, the content
        // sits between them
        val safe = Modifier.fillMaxSize().windowInsetsPadding(WindowInsets.safeDrawing)
        Box(Modifier.fillMaxSize()) {
            Crossfade(shown, animationSpec = Motion.spec(Motion.SCRIM)) { here ->
                if (here == null) Box(safe) { CompositionLocalProvider(LocalChatShown provides !menu) { Chat(null) } }
                else
                    Box(Modifier.fillMaxSize()) {
                        val aurora = rememberAurora()
                        val (still, dim) = shellState()
                        if (aurora != null)
                            AuroraStrip(
                                aurora,
                                { Page.depth(here.ordinal.toFloat()) },
                                still = still || Motion.reduced.value,
                            )
                        Box(safe.alpha(if (dim) 0.5f else 1f)) { PageContent(here) }
                    }
            }
            AnimatedVisibility(
                menu,
                enter = fadeIn(Motion.spec(Motion.SCRIM)),
                exit = fadeOut(Motion.spec(Motion.SCRIM)),
            ) {
                Drawer(shown, { menu = false }) {
                    go(it)
                    menu = false
                }
            }
        }
    }
}

@Composable
private fun AnimatedVisibilityScope.Drawer(page: Page?, close: () -> Unit, open: (Page?) -> Unit) {
    val shell = LocalShell.current
    val connection by shell.client.connection.collectAsState()
    val feed by remember(shell.client) { ChatState.of(shell.client) }.feed.collectAsState()
    val pending by shell.stop.pending.collectAsState()
    val errors by shell.client.viewErrors.collectAsState()
    Box(
        Modifier.fillMaxSize()
            .background(Color.Black.copy(alpha = 0.6f))
            .clickable(onClickLabel = "Close menu", onClick = close)
    ) {
        Column(
            Modifier.animateEnterExit(
                    enter = slideInHorizontally(Motion.spec(Motion.PANEL)) { -it },
                    exit = slideOutHorizontally(Motion.spec(Motion.SCRIM, FastOutLinearInEasing)) { -it },
                )
                .width(304.dp)
                .fillMaxHeight()
                .background(C.black)
                .drawBehind {
                    edge(Side.Right, C.surface3)
                }
                .clickable(enabled = false) {}
                .semantics { paneTitle = "Menu" }
                .windowInsetsPadding(WindowInsets.safeDrawing)
                .verticalScroll(rememberScrollState())
                .height(IntrinsicSize.Max)
                .padding(start = Space.s12, end = Space.s12, bottom = Space.s14),
            verticalArrangement = Arrangement.spacedBy(Space.s4),
        ) {
            // the conversation's head, with the mark for the orb: 60 high, 10 between the mark and the words
            Box(Modifier.padding(bottom = Space.s12).fillMaxWidth().heightIn(min = 60.dp), Alignment.Center) {
                Row(
                    Modifier.fillMaxWidth()
                        .clip(RoundedCornerShape(Radius.xl))
                        .background(if (page == null) C.tint3 else Color.Transparent)
                        .clickable(role = Role.Button) { open(null) }
                        .padding(start = Space.s4, top = Space.s4, bottom = Space.s4),
                    verticalAlignment = Alignment.CenterVertically,
                ) {
                    LogoTile()
                    PhoneClarkWords(connection, coreNow(feed, errors), pending, Modifier.weight(1f))
                }
            }
            for (p in shell.pages) if (p != Page.Settings) DrawerItem(p.glyph, p.label, p == page) { open(p) }
            Spacer(Modifier.weight(1f).heightIn(min = Space.s16))
            DrawerItem(
                I.stop,
                if (pending == true) "Stopping… not confirmed" else "Emergency stop",
                false,
                C.dangerFg,
            ) {
                shell.stop.set(true)
                close()
            }
            DrawerItem(I.settings, "Settings", page == Page.Settings) { open(Page.Settings) }
        }
    }
}

@Composable
private fun DrawerItem(
    glyph: Glyph,
    label: String,
    selected: Boolean,
    color: Color = if (selected) C.fg else C.fg3,
    onClick: () -> Unit,
) {
    Row(
        Modifier.fillMaxWidth()
            .height(52.dp)
            .clip(RoundedCornerShape(Radius.md))
            .background(if (selected) C.tint3 else Color.Transparent)
            .clickable(role = Role.Button, onClick = onClick)
            .semantics { this.selected = selected }
            .padding(horizontal = Space.s12),
        verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.spacedBy(Space.s12),
    ) {
        Icon(glyph, 18.dp, color)
        Text(label, style = T.body.copy(fontWeight = FontWeight.Medium), color = color)
    }
}

/** Core's state in the feed; when the feed cannot be read, the last one says nothing about now. */
fun coreNow(feed: FeedSnapshot, errors: Map<String, ViewError>): JsonObject? =
    if ("feed" in errors) args("state" to "unknown") else feed.state?.obj("core")

/**
 * What Core does, as the chat header, the drawer and the tray say it: [core] is the feed state's, [pending] the stop's.
 */
fun coreLine(connection: Connection, core: JsonObject?, pending: Boolean? = null): String =
    when {
        connection is Connection.Closed && connection.code == OUTDATED -> "Update needed"
        pending != null -> if (pending) "Stopping… not confirmed" else "Resuming… not confirmed"
        connection is Connection.Closed -> "Not connected"
        connection is Connection.Connecting || core == null -> "Connecting…"
        core.str("state") == "stopped" -> "Stopped"
        core.str("state") == "down" -> "Not running"
        core.str("state") == "unknown" -> "Unknown"
        else -> if (core.flag("working")) "Working" else "Online"
    }

/** Clark's row in the `agents` view; null until it came, and when it cannot be read. */
fun clarkNow(agents: JsonObject?, errors: Map<String, ViewError>): JsonObject? =
    if ("agents" in errors) null else agents?.rows("agents")?.firstOrNull { it.flag("core") }

/**
 * How Clark's orb looks beside [coreLine]: the Agents page's own look ([clark], its row there) while Core is known to
 * be up; dark while it is stopped or nothing is known, torn while it is down.
 */
internal fun coreOrb(connection: Connection, core: JsonObject?, clark: JsonObject?): OrbState =
    when {
        connection !is Connection.Connected -> OrbState.Off
        core?.str("state") == "down" -> OrbState.Problem
        core?.str("state") != "up" -> OrbState.Off
        clark != null -> orbState(clark.str("state"), strings(clark, "problems").isNotEmpty())
        else -> if (core.flag("working")) OrbState.Running else OrbState.Idle
    }

/** The dot beside [coreLine]: green only for a Core known to be up. */
fun coreDot(connection: Connection, core: JsonObject?, pending: Boolean? = null): Color =
    when {
        pending != null -> C.warn
        connection is Connection.Closed -> C.fg4 // nothing is known, so nothing is wrong either
        connection is Connection.Connecting || core == null -> C.warn
        core.str("state") == "unknown" -> C.warn
        else -> if (core.str("state") == "up") C.ok else C.danger
    }
