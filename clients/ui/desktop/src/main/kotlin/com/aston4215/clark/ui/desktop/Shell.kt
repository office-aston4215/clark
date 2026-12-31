package com.aston4215.clark.ui.desktop

import androidx.compose.animation.AnimatedContent
import androidx.compose.animation.AnimatedVisibility
import androidx.compose.animation.SizeTransform
import androidx.compose.animation.core.Animatable
import androidx.compose.animation.core.MutableTransitionState
import androidx.compose.animation.core.tween
import androidx.compose.animation.fadeIn
import androidx.compose.animation.fadeOut
import androidx.compose.animation.slideInHorizontally
import androidx.compose.animation.slideOutHorizontally
import androidx.compose.animation.togetherWith
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.wrapContentSize
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.SideEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.derivedStateOf
import androidx.compose.runtime.getValue
import androidx.compose.runtime.key
import androidx.compose.runtime.mutableStateListOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.produceState
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.runtime.withFrameNanos
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.awt.ComposeWindow
import androidx.compose.ui.awt.SwingWindow
import androidx.compose.ui.geometry.CornerRadius
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.geometry.Size
import androidx.compose.ui.graphics.BlendMode
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.drawscope.DrawScope
import androidx.compose.ui.graphics.drawscope.Stroke
import androidx.compose.ui.graphics.drawscope.withTransform
import androidx.compose.ui.graphics.graphicsLayer
import androidx.compose.ui.graphics.painter.Painter
import androidx.compose.ui.graphics.vector.PathParser
import androidx.compose.ui.layout.onSizeChanged
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.ui.unit.IntSize
import androidx.compose.ui.unit.dp
import androidx.compose.ui.window.ApplicationScope
import androidx.compose.ui.window.application
import com.aston4215.clark.ui.C
import com.aston4215.clark.ui.ChatState
import com.aston4215.clark.ui.ClarkTheme
import com.aston4215.clark.ui.HereTalk
import com.aston4215.clark.ui.LOGO_PATH
import com.aston4215.clark.ui.Motion
import com.aston4215.clark.ui.Space
import com.aston4215.clark.ui.StopSwitch
import com.aston4215.clark.ui.UiClient
import com.sun.jna.Native
import com.sun.jna.platform.win32.User32
import com.sun.jna.platform.win32.WinDef.HWND
import com.sun.jna.platform.win32.WinUser
import java.awt.Frame
import java.awt.GraphicsConfiguration
import java.awt.GraphicsEnvironment
import java.awt.Rectangle
import java.awt.Toolkit
import javax.swing.SwingUtilities
import kotlin.math.ceil
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.SharingStarted
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.distinctUntilChanged
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.flow.map
import kotlinx.coroutines.flow.stateIn
import kotlinx.coroutines.launch
import kotlinx.serialization.json.JsonObject

/**
 * The app's process (Windows): one per user ([handOff], called first by `main`), a tray icon and its card (Tray.kt),
 * the overlay cards the device process sends ([OverlayServer]), and the main [window]: shown at launch unless
 * [background] (how sign-in starts it), hidden when closed, shown again from the tray or by a second launch; [place]:
 * where it opens ([PLACES]). The installer registers it to start at sign-in with `--background` (Installer.kt
 * registerScript).
 */
fun shell(
    background: Boolean,
    place: String?,
    ops: () -> UiClient?,
    stops: () -> StopSwitch?,
    web: BrowserTabs,
    window: @Composable ApplicationScope.(shown: Boolean, hide: () -> Unit, talk: StateFlow<HereTalk?>) -> Unit,
) {
    readMotion() // the overlays animate before the main window (which follows the setting's changes) ever opens
    application {
        var shown by remember { mutableStateOf(!background) }
        val scope = rememberCoroutineScope()
        val open = {
            shown = true
            toFront()
        }
        // The place waits for the app's client: at a start it is there only once this computer is known to be signed
        // in.
        val goTo: (String) -> Unit = { place ->
            open()
            scope.launch {
                while (ops() == null) delay(100)
                ops()?.let { ChatState.of(it).goTo = place }
            }
        }
        LaunchedEffect(Unit) { place?.let(goTo) }
        val server = remember {
            OverlayServer(
                    onOpen = { at -> if (at != null) goTo(at) else open() },
                    agents = web.agents,
                    onReport = web::report,
                )
                .also { s ->
                    runCatching { s.start() }.onFailure { System.err.println("overlay channel not started: $it") }
                }
        }
        LaunchedEffect(web) { web.state.map { it.front }.distinctUntilChanged().collect { if (it > 0) open() } }
        LaunchedEffect(server) { mainActive.collect { server.active = it } }
        val notices = remember { Notices() }
        LaunchedEffect(server) { server.cards.collect { notices.update(it) } }
        val close: (Card) -> Unit = {
            notices.dismiss(it.tag)
            server.drop(it)
        }
        val actions = remember {
            NoticeActions(
                act = { card, button ->
                    when (button) {
                        // An owner decision: through ui-api and its checks, never over the device's socket
                        "clear_stop" ->
                            scope.launch {
                                if (stops()?.press(false) != true) goTo("chat")
                            } // the conversation shows why
                        null -> card.str("place")?.let { if (it in PLACES) goTo(it) else open() }
                        else -> server.press(card.tag, button)
                    }
                    if (card.kind != "call")
                        close(card) // a ring goes when the call does: a lost answer can be given again
                },
                close = close,
            )
        }
        ClarkTray(
            ops,
            stops,
            notices,
            server.cards,
            actions,
            open = open,
            approvals = { goTo("approval") },
            quit = ::exitApplication,
            stop = { on ->
                scope.launch { if (stops()?.press(on) != true) goTo("chat") } // the conversation shows why
            },
        )
        WarmUp(server)
        Overlays(server, notices, actions)
        val talk =
            remember(server) {
                server.cards
                    .map { cards ->
                        cards
                            .firstOrNull { it.tag == "talk" }
                            ?.let { c ->
                                HereTalk(c.flag("muted"), c.str("text"), server.level) { server.press("talk", "mute") }
                            }
                    }
                    .stateIn(scope, SharingStarted.Eagerly, null)
            }
        window(shown, { shown = false }, talk)
    }
}

/**
 * The wolf mark. With [bare], only the mark in that colour, as high as the icon (the tray); else white on the
 * installer's black tile (windows and clark.ico, `IconFileTest`), a quarter-width corner and a 1/40 #2E2E2E edge, 82%
 * high to read at taskbar size. [dot]: unread notifications wait, a red dot at the top right with a clear edge around
 * it.
 */
class MarkIcon(private val bare: Color? = null, private val dot: Boolean = false) : Painter() {
    private val path by lazy { PathParser().parsePathString(LOGO_PATH).toPath() }
    override val intrinsicSize = Size(32f, 32f)

    override fun DrawScope.onDraw() {
        val b = path.getBounds()
        val k =
            if (bare != null) minOf(size.width / b.width, size.height / b.height)
            else {
                val edge = maxOf(1f, size.minDimension / 40f)
                val corner = CornerRadius(size.minDimension / 4f)
                drawRoundRect(Color.Black, cornerRadius = corner)
                drawRoundRect(
                    C.lineSolid,
                    Offset(edge / 2, edge / 2),
                    Size(size.width - edge, size.height - edge),
                    CornerRadius(corner.x - edge / 2),
                    style = Stroke(edge),
                )
                minOf(
                    size.width * 0.56f / b.width,
                    size.height * 0.82f / b.height,
                ) // the taskbar: as large as its neighbours' marks
            }
        withTransform({
            translate((size.width - b.width * k) / 2 - b.left * k, (size.height - b.height * k) / 2 - b.top * k)
            scale(k, k, Offset.Zero)
        }) { // translate {} alone would leave the scale on for the dot
            drawPath(path, bare ?: Color.White)
        }
        if (dot) {
            val r = size.minDimension * 0.2f
            val at = Offset(size.width - r, r)
            drawCircle(Color.Transparent, r * 1.35f, at, blendMode = BlendMode.Clear)
            drawCircle(C.danger, r, at)
        }
    }
}

/** The title bar and taskbar icon of Clark's windows (AWT's default is Java's). */
val WindowIcon = MarkIcon()

/** The main window while it exists (Main.kt): the overlay cards go on its monitor. */
@Volatile var mainWindow: java.awt.Window? = null

/**
 * Brings the main window over the others when it is already open behind them or minimized; a hidden one comes to the
 * front as it is shown. The device passes on the toast click's right to the foreground (toast.py `allow_foreground`).
 */
private fun toFront() = SwingUtilities.invokeLater {
    val w = mainWindow as? Frame ?: return@invokeLater
    if (!w.isVisible) return@invokeLater
    val hwnd = HWND(Native.getComponentPointer(w))
    if (w.extendedState and Frame.ICONIFIED != 0) User32.INSTANCE.ShowWindow(hwnd, WinUser.SW_RESTORE)
    User32.INSTANCE.SetForegroundWindow(hwnd)
}

/** The main window is shown and active ([WindowSignals]): the owner is in the app ([OverlayServer.active]). */
val mainActive = MutableStateFlow(false)

/**
 * The work area (the screen less the taskbar) of the main window's monitor, else the default one's, in AWT's scaled
 * units, which are dp.
 */
fun workArea(): Rectangle {
    val env = GraphicsEnvironment.getLocalGraphicsEnvironment()
    val configs = env.screenDevices.map { it.defaultConfiguration }
    return workArea(
        mainWindow?.let { w -> configs.getOrNull(monitorFor(w.bounds, configs.map { it.bounds })) }
            ?: env.defaultScreenDevice.defaultConfiguration
    )
}

internal fun workArea(gc: GraphicsConfiguration): Rectangle {
    val b = gc.bounds
    val i = Toolkit.getDefaultToolkit().getScreenInsets(gc)
    return Rectangle(b.x + i.left, b.y + i.top, b.width - i.left - i.right, b.height - i.top - i.bottom)
}

/** An undecorated, transparent, always-on-top window that never takes focus and has no taskbar button. */
@Composable
private fun OverlayWindow(bounds: Rectangle, content: @Composable () -> Unit) {
    SwingWindow(
        visible = true,
        onPreviewKeyEvent = { false },
        onKeyEvent = { false },
        create = {
            ComposeWindow().apply {
                type = java.awt.Window.Type.UTILITY // a tool window: no taskbar button
                isUndecorated = true
                isTransparent = true
                isAlwaysOnTop = true
                focusableWindowState = false
                isAutoRequestFocus = false
                title = "Clark"
                setBounds(bounds)
            }
        },
        dispose = ComposeWindow::dispose,
        update = { if (it.bounds != bounds) it.bounds = bounds },
    ) {
        ClarkTheme(content)
    }
}

/** Presses the switch and waits for the answer, over a lost link too; false: refused, and `problem` says why. */
private suspend fun StopSwitch.press(on: Boolean): Boolean {
    set(on)
    pending.first { it == null }
    return problem.value == null
}

/** Tells the device the card is on screen once it is: drawn whole in its window and done coming in ([visible]). */
@Composable
private fun Shown(server: OverlayServer, card: Card, visible: Boolean) {
    LaunchedEffect(card, visible) {
        if (!visible) return@LaunchedEffect
        withFrameNanos {}
        server.shown(card)
    }
}

private const val SHADOW = 40 // room left and above the cards for shadow-pop
private const val WARM_UP = 10_000L
private val OFF_SCREEN = Rectangle(-20_000, -20_000, 800, 600)
private const val EDGE = 16 // the boards' distance from the work area's right and bottom edges
/** The kinds that count seconds: only they keep the 5-a-second clock running. */
private val CLOCKED = setOf("call", "notice", "pill", "in_call")

/**
 * The cards: a critical report over the work area (board W-82), every other card stacked at the bottom right, newest on
 * top, 10 apart. A card slides in from the screen's edge and fades as it goes, a notification whose seconds are over
 * into the tray icon; one that left is kept, still, until its exit has played. While a critical report is up the stack
 * waits (a window made then would stand over its scrim).
 */
@Composable
private fun Overlays(server: OverlayServer, notices: Notices, actions: NoticeActions) {
    val cards by server.cards.collectAsState()
    val marks by notices.marks.collectAsState()
    val critical = cards.lastOrNull { it.kind == "critical" }
    if (critical != null)
        key(critical.tag) {
            val appear = remember { Animatable(0f) }
            LaunchedEffect(Unit) { appear.animateTo(1f, Motion.spec(Motion.SCRIM)) }
            val entered by remember { derivedStateOf { appear.value == 1f } }
            OverlayWindow(workArea()) {
                CriticalScreen(critical, { server.press(critical.tag, it) }) { appear.value }
                Shown(server, critical, entered)
            }
        }
    val stack =
        if (critical != null) emptyList()
        else
            cards
                .filter { it.kind != "critical" && (it.kind !in NOTICES || Notices.at(marks, it) == Notices.At.Up) }
                .reversed()
    val live = stack.mapTo(HashSet()) { it.tag }
    val drawn = remember { arrayOf(emptyList<Card>()) } // what the last composition drew, leaving cards included
    val gone = remember { mutableStateListOf<String>() } // leaving cards whose exit has played
    val leaving = drawn[0].filter { it.tag !in live && it.tag !in gone }
    val display = stack.toMutableList().apply { for (c in leaving) add(drawn[0].indexOf(c).coerceAtMost(size), c) }
    SideEffect {
        drawn[0] = display
        gone.removeAll { t -> t in live || display.none { it.tag == t } }
    }
    if (display.isNotEmpty()) StackWindow(server, display, live, notices, actions) { gone += it }
}

/**
 * Draws the control notice once at the app's start, off every screen: the first overlay window of a process takes 3 to
 * 4 s to come up (measured 2026-12-26; the later ones 0.2 to 0.6 s), longer than the device waits for the card before
 * it shows a toast instead (overlay.py `ACK_SECONDS`).
 */
@Composable
private fun WarmUp(server: OverlayServer) {
    var warm by remember { mutableStateOf(true) }
    if (!warm) return
    LaunchedEffect(Unit) {
        delay(WARM_UP)
        warm = false
    }
    val card = remember { Card("warm-up", "notice", JsonObject(emptyMap())) } // from no peer: its `shown` goes nowhere
    StackWindow(server, listOf(card), setOf(card.tag), null, null, OFF_SCREEN) {}
}

@Composable
private fun StackWindow(
    server: OverlayServer,
    display: List<Card>,
    live: Set<String>,
    notices: Notices?,
    actions: NoticeActions?,
    area: Rectangle = workArea(),
    exited: (String) -> Unit,
) {
    val marks = notices?.marks?.collectAsState()?.value.orEmpty()
    var measured by remember { mutableStateOf(IntSize.Zero) } // the cards' size in dp
    var folded by remember { mutableStateOf<Long?>(null) } // the call window folded into the pill: its call's start
    val clocked = display.any { it.kind in CLOCKED }
    val now by
        produceState(System.currentTimeMillis(), clocked) {
            while (clocked) {
                delay(200)
                value = System.currentTimeMillis()
            }
        }
    val w = measured.width + SHADOW + EDGE
    val h = measured.height + SHADOW + EDGE
    val bounds = Rectangle(area.x + area.width - w, area.y + area.height - h, w, h)
    OverlayWindow(bounds) {
        val density = LocalDensity.current.density
        // The tray icon, in this window's pixels; the window ends at the taskbar, so a card dips behind it on its way.
        val icon = remember(bounds) { trayIconAt() }
        val target = {
            Offset(
                ((icon?.x ?: (bounds.x + bounds.width - 160)) - bounds.x) * density,
                ((icon?.y ?: (bounds.y + bounds.height + 24)) - bounds.y) * density,
            )
        }
        var root by remember { mutableStateOf(IntSize.Zero) }
        var column by remember { mutableStateOf(IntSize.Zero) }
        // The window takes the cards' size a frame after they measure: until it first holds them whole, nothing shows.
        var fitted by remember { mutableStateOf(false) }
        val edge = (EDGE * density).toInt()
        val level by server.level.collectAsState() // read in the draw phase only
        val fits = column != IntSize.Zero && root.width >= column.width + edge && root.height >= column.height + edge
        LaunchedEffect(fits) { if (fits) fitted = true }
        Box(Modifier.fillMaxSize().onSizeChanged { root = it }) {
            Column(
                Modifier.align(Alignment.BottomEnd)
                    .padding(end = EDGE.dp, bottom = EDGE.dp)
                    .wrapContentSize(Alignment.BottomEnd, unbounded = true)
                    .onSizeChanged {
                        column = it
                        measured = IntSize(ceil(it.width / density).toInt(), ceil(it.height / density).toInt())
                    }
                    .graphicsLayer { alpha = if (fitted) 1f else 0f },
                horizontalAlignment = Alignment.End,
                verticalArrangement = Arrangement.spacedBy(Space.s10),
            ) {
                for (card in display) key(card.tag) {
                    val visible = card.tag in live
                    val state = remember { MutableTransitionState(false) }
                    state.targetState = visible
                    // Timed, not on the transition's end: a window that stops drawing must still let the card go.
                    val notice = card.kind in NOTICES
                    val tucked = !visible && notice && marks[card.tag]?.at == Notices.At.Tray
                    if (!visible)
                        LaunchedEffect(Unit) {
                            delay(if (Motion.reduced.value) 0L else (if (tucked) TUCK else Motion.PANEL) + 50L)
                            exited(card.tag)
                        }
                    var hovered by remember { mutableStateOf(false) }
                    if (visible && card.kind == "toast" && state.currentState)
                        Countdown(card.str("nonce").orEmpty(), hovered, remember { noticeMillis() }) {
                            notices?.tuck(card.tag)
                        }
                    val press: (String) -> Unit = { b -> if (visible) server.press(card.tag, b) }
                    AnimatedVisibility(
                        state,
                        enter =
                            fadeIn(Motion.spec(Motion.TOAST)) +
                                slideInHorizontally(Motion.spec(Motion.TOAST)) { if (notice) it + edge else it / 3 },
                        exit =
                            if (tucked) fadeOut(tween(TUCK, easing = { if (it < 1f) 0f else 1f })) // IntoTray draws it
                            else
                                fadeOut(Motion.spec(Motion.PANEL)) +
                                    slideOutHorizontally(Motion.spec(Motion.PANEL)) { it / 4 },
                    ) {
                        when (card.kind) {
                            "toast" -> IntoTray(tucked, target) { ToastCard(card, actions!!) { hovered = it } }
                            "call" -> CallCard(card, now, { actions?.act?.invoke(card, it) })
                            "notice" -> NoticeCard(card, now)
                            "pill" -> PillCard(card, now, { level }, press)
                            "in_call" ->
                                AnimatedContent(
                                    folded == card.long("since"),
                                    contentAlignment = Alignment.BottomEnd,
                                    transitionSpec = {
                                        fadeIn(Motion.spec(Motion.PANEL)) togetherWith
                                            fadeOut(Motion.spec(Motion.PANEL)) using
                                            SizeTransform(clip = false) { _, _ -> Motion.spec(Motion.PANEL) }
                                    },
                                ) { pill ->
                                    if (pill) PillCard(card, now, { level }, press)
                                    else InCallCard(card, now, { level }, press) { folded = card.long("since") }
                                }
                        }
                    }
                    Shown(server, card, visible && fitted && state.currentState && state.isIdle)
                }
            }
        }
    }
}
