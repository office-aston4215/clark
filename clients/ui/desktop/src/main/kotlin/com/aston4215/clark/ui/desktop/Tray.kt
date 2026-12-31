package com.aston4215.clark.ui.desktop

import androidx.compose.animation.core.Animatable
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.gestures.detectTapGestures
import androidx.compose.foundation.hoverable
import androidx.compose.foundation.interaction.MutableInteractionSource
import androidx.compose.foundation.interaction.collectIsFocusedAsState
import androidx.compose.foundation.interaction.collectIsHoveredAsState
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.layout.widthIn
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.produceState
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberUpdatedState
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.awt.ComposeWindow
import androidx.compose.ui.awt.SwingWindow
import androidx.compose.ui.draw.alpha
import androidx.compose.ui.draw.clip
import androidx.compose.ui.focus.FocusDirection
import androidx.compose.ui.focus.FocusRequester
import androidx.compose.ui.focus.focusRequester
import androidx.compose.ui.geometry.Size
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.graphicsLayer
import androidx.compose.ui.graphics.toAwtImage
import androidx.compose.ui.input.key.Key
import androidx.compose.ui.input.key.KeyEventType
import androidx.compose.ui.input.key.key
import androidx.compose.ui.input.key.onPreviewKeyEvent
import androidx.compose.ui.input.key.type
import androidx.compose.ui.input.pointer.pointerInput
import androidx.compose.ui.platform.LocalFocusManager
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.semantics.stateDescription
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.unit.Density
import androidx.compose.ui.unit.LayoutDirection
import androidx.compose.ui.unit.dp
import com.aston4215.clark.ui.C
import com.aston4215.clark.ui.ChatState
import com.aston4215.clark.ui.ClarkHead
import com.aston4215.clark.ui.ClarkTheme
import com.aston4215.clark.ui.Connection
import com.aston4215.clark.ui.FeedSnapshot
import com.aston4215.clark.ui.I
import com.aston4215.clark.ui.Icon
import com.aston4215.clark.ui.Motion
import com.aston4215.clark.ui.Radius
import com.aston4215.clark.ui.Space
import com.aston4215.clark.ui.StopSwitch
import com.aston4215.clark.ui.UiClient
import com.aston4215.clark.ui.ViewError
import com.aston4215.clark.ui.clarkNow
import com.aston4215.clark.ui.coreNow
import com.aston4215.clark.ui.fade
import com.aston4215.clark.ui.obj
import com.aston4215.clark.ui.rows
import com.aston4215.clark.ui.str
import com.sun.jna.platform.win32.Advapi32Util
import com.sun.jna.platform.win32.WinReg.HKEY_CURRENT_USER
import java.awt.GraphicsEnvironment
import java.awt.MouseInfo
import java.awt.Point
import java.awt.Rectangle
import java.awt.SystemTray
import java.awt.TrayIcon
import java.awt.event.MouseAdapter
import java.awt.event.MouseEvent
import java.awt.event.WindowEvent
import java.awt.event.WindowFocusListener
import java.nio.ByteBuffer
import java.nio.ByteOrder
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.withTimeoutOrNull
import kotlinx.serialization.json.JsonObject

// The tray (board W-8A): the bare mark as its icon, with a dot while notifications wait unread, and, on a click of
// either
// button, the card above it, under the list of those notifications (Notices.kt).

const val TRAY_WIDTH = 280
/** Room for the tallest card; the rest of the window is empty and closes it on a click. */
private const val TRAY_HEIGHT = 290
private const val TRAY_SHADOW = 40
private const val TRAY_GAP = 8
/** The most the notifications' list takes above the card. */
const val LIST_HEIGHT = 420

/** The card's window on screen, and whether the card stands above the click (else below it: a taskbar at the top). */
data class TrayPlace(val window: Rectangle, val above: Boolean)

/** The card centred on the [click] and 8 from the taskbar, whole inside the work [area]. */
fun trayPlace(click: Point, area: Rectangle, width: Int = TRAY_WIDTH, height: Int = TRAY_HEIGHT): TrayPlace {
    val x =
        (click.x - width / 2).coerceIn(
            area.x + TRAY_GAP,
            maxOf(area.x + TRAY_GAP, area.x + area.width - width - TRAY_GAP),
        )
    val foot = minOf(click.y, area.y + area.height) - TRAY_GAP
    val above = foot - height >= area.y
    val y = if (above) foot - height - TRAY_SHADOW else maxOf(click.y, area.y) + TRAY_GAP
    return TrayPlace(Rectangle(x - TRAY_SHADOW, y, width + 2 * TRAY_SHADOW, height + TRAY_SHADOW), above)
}

/** The list's height over the card in the work [area]: what is left of it, at most [LIST_HEIGHT]. */
fun listHeight(area: Rectangle): Int = (area.height - TRAY_HEIGHT - 3 * TRAY_GAP).coerceIn(0, LIST_HEIGHT)

/** Windows' own taskbar theme: light takes a black mark. */
private fun lightTaskbar(): Boolean = runCatching {
    Advapi32Util.registryGetIntValue(
        HKEY_CURRENT_USER,
        "Software\\Microsoft\\Windows\\CurrentVersion\\Themes\\Personalize",
        "SystemUsesLightTheme",
    ) == 1
}
    .getOrDefault(false)

/**
 * Start at sign-in: the installer's `Run\Clark` value, turned off and on as Task Manager does it, in `StartupApproved`
 * (an odd first byte is off, then when it was turned off). `Run` itself stays, so an update, which writes it again,
 * does not turn it back on.
 */
object Autostart {
    private const val RUN = "Software\\Microsoft\\Windows\\CurrentVersion\\Run"
    private const val APPROVED = "Software\\Microsoft\\Windows\\CurrentVersion\\Explorer\\StartupApproved\\Run"
    private const val NAME = "Clark"

    fun isOn(approved: ByteArray?): Boolean = approved == null || approved.isEmpty() || approved[0].toInt() and 1 == 0

    fun value(on: Boolean, nowMs: Long): ByteArray =
        ByteBuffer.allocate(12)
            .order(ByteOrder.LITTLE_ENDIAN)
            .putInt(if (on) 2 else 3)
            .putLong(if (on) 0 else (nowMs + 11_644_473_600_000L) * 10_000)
            .array() // a FILETIME

    /** Null when the installer registered no start at sign-in (a run from the checkout, a test install). */
    fun read(): Boolean? = runCatching {
        if (!Advapi32Util.registryValueExists(HKEY_CURRENT_USER, RUN, NAME)) null
        else
            isOn(
                if (Advapi32Util.registryValueExists(HKEY_CURRENT_USER, APPROVED, NAME))
                    Advapi32Util.registryGetBinaryValue(HKEY_CURRENT_USER, APPROVED, NAME)
                else null
            )
    }
        .getOrNull()

    fun set(on: Boolean) {
        runCatching {
            Advapi32Util.registryCreateKey(HKEY_CURRENT_USER, APPROVED)
            Advapi32Util.registrySetBinaryValue(
                HKEY_CURRENT_USER,
                APPROVED,
                NAME,
                value(on, System.currentTimeMillis()),
            )
        }
            .onFailure { System.err.println("start at sign-in not changed: $it") }
    }
}

/** The tray icon and its card. [client]: null until this computer is signed in. */
@Composable
fun ClarkTray(
    client: () -> UiClient?,
    switch: () -> StopSwitch?,
    notices: Notices,
    cards: StateFlow<List<Card>>,
    actions: NoticeActions,
    open: () -> Unit,
    approvals: () -> Unit,
    stop: (Boolean) -> Unit,
    quit: () -> Unit,
) {
    if (!SystemTray.isSupported()) return
    var place by remember { mutableStateOf<TrayPlace?>(null) }
    val closedAt = remember { longArrayOf(0) }
    val close = {
        if (place != null) {
            place = null
            closedAt[0] = System.nanoTime()
        }
    }
    val openNow by rememberUpdatedState(open)
    // Windows tells only top-level windows of a theme change, and the main window may not exist: asked now and then.
    val light by
        produceState(remember { lightTaskbar() }) {
            while (true) {
                delay(5000)
                value = lightTaskbar()
            }
        }
    val marks by notices.marks.collectAsState()
    val unread = Notices.unread(marks)
    val image =
        remember(light, unread > 0) {
            val scale =
                GraphicsEnvironment.getLocalGraphicsEnvironment()
                    .defaultScreenDevice
                    .defaultConfiguration
                    .defaultTransform
                    .scaleX
            MarkIcon(if (light) Color.Black else Color.White, dot = unread > 0)
                .toAwtImage(Density(scale.toFloat()), LayoutDirection.Ltr, Size(16f, 16f))
        }
    val icon = remember { TrayIcon(image, "Clark").apply { isImageAutoSize = true } }
    DisposableEffect(image) {
        icon.image = image
        onDispose {}
    }
    LaunchedEffect(unread) { icon.toolTip = if (unread > 0) "Clark · $unread unread" else "Clark" }
    DisposableEffect(icon) {
        icon.addMouseListener(
            object : MouseAdapter() {
                override fun mouseReleased(e: MouseEvent) {
                    // The press took the focus from an open card and closed it: this click was to close it.
                    if (System.nanoTime() - closedAt[0] < 400_000_000L) return
                    if (place != null) return close()
                    val pointer = MouseInfo.getPointerInfo() ?: return
                    val area = workArea(pointer.device.defaultConfiguration)
                    val waits = notices.marks.value.values.any { it.at == Notices.At.Tray }
                    place =
                        if (waits)
                            trayPlace(pointer.location, area, TOAST_WIDTH, TRAY_HEIGHT + TRAY_GAP + listHeight(area))
                        else trayPlace(pointer.location, area)
                }
            }
        )
        icon.addActionListener {
            close()
            openNow()
        } // a double click
        runCatching { SystemTray.getSystemTray().add(icon) }
            .onFailure { System.err.println("tray icon not added: $it") }
        onDispose { SystemTray.getSystemTray().remove(icon) }
    }
    if (place != null) LaunchedEffect(marks) { notices.readAll() } // open: what is in it is read
    val waiting =
        cards.collectAsState().value.filter { Notices.at(marks, it) == Notices.At.Tray }.sortedByDescending { it.came }
    val inTray =
        NoticeActions(
            { c, b ->
                close()
                actions.act(c, b)
            },
            actions.close,
        )
    place?.let { TrayWindow(it, waiting, inTray, client(), switch(), close, open, approvals, stop, quit) }
}

@Composable
private fun TrayWindow(
    place: TrayPlace,
    waiting: List<Card>,
    actions: NoticeActions,
    client: UiClient?,
    switch: StopSwitch?,
    close: () -> Unit,
    open: () -> Unit,
    approvals: () -> Unit,
    stop: (Boolean) -> Unit,
    quit: () -> Unit,
) {
    SwingWindow(
        visible = true,
        onPreviewKeyEvent = {
            if (it.key == Key.Escape && it.type == KeyEventType.KeyDown) {
                close()
                true
            } else false
        },
        onKeyEvent = { false },
        create = {
            ComposeWindow().apply {
                type = java.awt.Window.Type.UTILITY // no taskbar button
                isUndecorated = true
                isTransparent = true
                isAlwaysOnTop = true
                title = "Clark"
                bounds = place.window
                addWindowFocusListener(
                    object : WindowFocusListener {
                        override fun windowGainedFocus(e: WindowEvent) {}

                        override fun windowLostFocus(e: WindowEvent) = close() // a click on anything else
                    }
                )
            }
        },
        dispose = ComposeWindow::dispose,
        update = { if (it.bounds != place.window) it.bounds = place.window },
    ) {
        LaunchedEffect(Unit) {
            window.toFront()
            window.requestFocus()
        }
        ClarkTheme {
            val status = remember(client) { client?.watch("status") }
            DisposableEffect(status) { onDispose { if (status != null) client?.unwatch(status) } }
            val agents = remember(client) { client?.watch("agents") }
            DisposableEffect(agents) { onDispose { if (agents != null) client?.unwatch(agents) } }
            val appear = remember { Animatable(0f) }
            LaunchedEffect(Unit) {
                // The first state is a local read away: the card waits for it, briefly, instead of changing under the
                // pointer.
                if (status != null && client?.connection?.value is Connection.Connected)
                    withTimeoutOrNull(300) {
                        status.first { it != null }
                        agents?.first { it != null }
                    }
                appear.animateTo(1f, Motion.spec(Motion.PANEL))
            }
            var auto by remember { mutableStateOf(Autostart.read()) }
            Box(
                Modifier.fillMaxSize()
                    .pointerInput(Unit) { detectTapGestures { close() } }
                    .padding(horizontal = TRAY_SHADOW.dp),
                contentAlignment = if (place.above) Alignment.BottomCenter else Alignment.TopCenter,
            ) {
                val wide = place.window.width - 2 * TRAY_SHADOW
                Column(
                    Modifier.graphicsLayer {
                        alpha = appear.value
                        translationY = (if (place.above) 6 else -6).dp.toPx() * (1 - appear.value)
                    },
                    verticalArrangement = Arrangement.spacedBy(TRAY_GAP.dp),
                ) {
                    if (waiting.isNotEmpty() && wide >= TOAST_WIDTH)
                        Box(Modifier.pointerInput(Unit) { detectTapGestures {} }) {
                            NoticeList(waiting, place.window.height - TRAY_SHADOW - TRAY_HEIGHT - TRAY_GAP, actions)
                        }
                    TrayCard(
                        client?.connection ?: SignedOut,
                        status ?: NoStatus,
                        agents ?: NoStatus,
                        client?.let { ChatState.of(it).feed } ?: NoFeed,
                        switch?.pending,
                        auto,
                        open = {
                            close()
                            open()
                        },
                        approvals = {
                            close()
                            approvals()
                        },
                        stop = {
                            close()
                            stop(it)
                        },
                        autostart = {
                            Autostart.set(it)
                            auto = Autostart.read()
                        },
                        quit = quit,
                        errors = (client?.viewErrors ?: NoErrors).collectAsState().value,
                        width = wide,
                    )
                }
            }
        }
    }
}

private val SignedOut = MutableStateFlow<Connection>(Connection.Closed(0, ""))
private val NoStatus = MutableStateFlow<JsonObject?>(null)
private val NoFeed = MutableStateFlow(FeedSnapshot())
private val NoErrors = MutableStateFlow(emptyMap<String, ViewError>())

/**
 * Board W-8A: the prototype's tray menu on the toasts' surface, under the conversation's own head. [auto]: start at
 * sign-in, no row when null. [pending]: the stop's switch, null while signed out: only then the stop cannot be pressed,
 * it also goes out later.
 */
@Composable
fun TrayCard(
    connection: StateFlow<Connection>,
    status: StateFlow<JsonObject?>,
    agents: StateFlow<JsonObject?>,
    feed: StateFlow<FeedSnapshot>,
    pending: StateFlow<Boolean?>?,
    auto: Boolean?,
    open: () -> Unit,
    approvals: () -> Unit,
    stop: (Boolean) -> Unit,
    autostart: (Boolean) -> Unit,
    quit: () -> Unit,
    errors: Map<String, ViewError> = emptyMap(),
    width: Int = TRAY_WIDTH,
) {
    val link by connection.collectAsState()
    val s by status.collectAsState()
    val said = feed.collectAsState().value
    val core = said.state?.obj("core") // the last one known: which button stands here
    val now = coreNow(said, errors)
    val pressing = pending?.collectAsState()?.value
    val live = link is Connection.Connected
    val stopped = live && core?.str("state") == "stopped"
    val waiting = s?.rows("approvals")?.size ?: 0 // without a link: the last count, dimmed
    val focus = LocalFocusManager.current
    val first = remember { FocusRequester() }
    LaunchedEffect(stopped) { first.requestFocus() }
    Column(
        Modifier.width(width.dp)
            .pop(Radius.x2, C.overlay)
            .pointerInput(Unit) { detectTapGestures {} }
            .onPreviewKeyEvent {
                val to =
                    when (it.key) {
                        Key.DirectionDown -> FocusDirection.Next
                        Key.DirectionUp -> FocusDirection.Previous
                        else -> null
                    }
                if (to != null && it.type == KeyEventType.KeyDown) focus.moveFocus(to)
                to != null
            }
            .padding(Space.s6)
    ) {
        Box(Modifier.padding(start = Space.s10, end = Space.s10, top = Space.s6, bottom = Space.s8)) {
            ClarkHead(link, now, clarkNow(agents.collectAsState().value, errors), pressing)
        }
        Rule()
        if (stopped) {
            TrayRow("Clear emergency stop", { stop(false) }, Modifier.focusRequester(first))
            Rule()
        }
        TrayRow("Open Clark", open, if (stopped) Modifier else Modifier.focusRequester(first))
        TrayRow("Approvals", approvals, on = live) {
            if (waiting > 0)
                Text(
                    "$waiting",
                    style = ts(11, 600, 18 / 11.0),
                    color = C.black,
                    textAlign = TextAlign.Center,
                    modifier =
                        Modifier.alpha(if (live) 1f else 0.5f)
                            .clip(CircleShape)
                            .background(C.warn)
                            .widthIn(min = 18.dp)
                            .padding(horizontal = Space.s6),
                )
        }
        Rule()
        if (!stopped) {
            TrayRow(
                if (pressing == true) "Stopping… not confirmed" else "Emergency stop",
                { stop(true) },
                on = pending != null,
                color = C.dangerFg,
            )
            Rule()
        }
        if (auto != null) {
            TrayRow(
                "Start at sign-in",
                { autostart(!auto) },
                Modifier.semantics { stateDescription = if (auto) "On" else "Off" },
            ) {
                if (auto) Icon(I.check, 14.dp, C.fg)
            }
            Rule()
        }
        TrayRow("Quit app", quit) { Text("Clark keeps running", style = ts(11), color = C.fg4) }
    }
}

@Composable
private fun Rule() =
    Box(Modifier.padding(horizontal = Space.s10, vertical = Space.s4).fillMaxWidth().height(1.dp).background(C.tint2))

/** One row: the pointer and the arrow keys move the same highlight, the focus. */
@Composable
private fun TrayRow(
    text: String,
    onClick: () -> Unit,
    modifier: Modifier = Modifier,
    on: Boolean = true,
    color: Color = C.fg,
    end: @Composable () -> Unit = {},
) {
    val source = remember { MutableInteractionSource() }
    val focused by source.collectIsFocusedAsState()
    val hover by source.collectIsHoveredAsState()
    val self = remember { FocusRequester() }
    LaunchedEffect(hover) { if (hover && on) self.requestFocus() }
    Row(
        modifier
            .focusRequester(self)
            .fillMaxWidth()
            .height(32.dp)
            .clip(RoundedCornerShape(Radius.md))
            .background(fade(if (focused && on) C.tint3 else Color.Transparent))
            .hoverable(source)
            .clickable(source, null, enabled = on, role = Role.Button, onClick = onClick)
            .padding(horizontal = Space.s10),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        Text(
            text,
            style = ts(13).copy(fontWeight = FontWeight.Medium),
            color = if (on) color else C.fg4,
            modifier = Modifier.weight(1f),
        )
        end()
    }
}
