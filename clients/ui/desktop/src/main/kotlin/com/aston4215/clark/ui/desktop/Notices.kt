package com.aston4215.clark.ui.desktop

import androidx.compose.animation.core.Animatable
import androidx.compose.animation.core.CubicBezierEasing
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.hoverable
import androidx.compose.foundation.interaction.MutableInteractionSource
import androidx.compose.foundation.interaction.collectIsHoveredAsState
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableLongStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.graphicsLayer
import androidx.compose.ui.input.pointer.PointerIcon
import androidx.compose.ui.input.pointer.pointerHoverIcon
import androidx.compose.ui.layout.boundsInWindow
import androidx.compose.ui.layout.onGloballyPositioned
import androidx.compose.ui.semantics.LiveRegionMode
import androidx.compose.ui.semantics.liveRegion
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import com.aston4215.clark.ui.C
import com.aston4215.clark.ui.I
import com.aston4215.clark.ui.Icon
import com.aston4215.clark.ui.Motion
import com.aston4215.clark.ui.Radius
import com.aston4215.clark.ui.Space
import com.sun.jna.Memory
import com.sun.jna.Native
import com.sun.jna.Structure
import com.sun.jna.platform.win32.Guid.GUID
import com.sun.jna.platform.win32.User32
import com.sun.jna.platform.win32.WinDef.HWND
import com.sun.jna.platform.win32.WinDef.RECT
import com.sun.jna.ptr.IntByReference
import com.sun.jna.win32.StdCallLibrary
import com.sun.jna.win32.W32APIOptions
import java.awt.GraphicsEnvironment
import java.awt.Point
import kotlin.math.max
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.update

// Clark's notifications (D-GF), as Windows' own look and move: at the corner for a few seconds, then into the tray
// icon,
// which keeps a dot until its list has been opened (Tray.kt). The device says which there are (overlay.py, kinds
// "toast" and "call"); this file keeps where each of them is.

/** The kinds that are notifications; the others (the 3 s notice, a talk) never go to the tray. */
val NOTICES = setOf("toast", "call")
/** At most this many at the corner; an older one goes to the tray. */
const val MOST_UP = 3

class Notices {
    enum class At {
        Up,
        Tray,
        Gone,
    }

    /** Where the show [nonce] of a card is; [read]: the owner has seen it in the tray's list. */
    data class Mark(val nonce: String, val at: At, val read: Boolean = false)

    private val _marks = MutableStateFlow<Map<String, Mark>>(emptyMap())
    val marks: StateFlow<Map<String, Mark>> = _marks

    /** What the device shows now. A changed card counts as new; one it hid is gone from everywhere. */
    fun update(cards: List<Card>) = _marks.update { old ->
        val now =
            cards
                .filter { it.kind in NOTICES }
                .associate { c ->
                    val nonce = c.str("nonce").orEmpty()
                    c.tag to
                        (old[c.tag]?.takeIf { it.nonce == nonce }
                            ?: Mark(nonce, if (c.flag("quiet")) At.Tray else At.Up))
                }
        val up = cards.filter { now[it.tag]?.at == At.Up && it.kind != "call" }.sortedBy { it.came } // a ring stays up
        now + up.dropLast(MOST_UP).associate { it.tag to now.getValue(it.tag).copy(at = At.Tray) }
    }

    private fun move(tag: String, at: At) = _marks.update { m -> m[tag]?.let { m + (tag to it.copy(at = at)) } ?: m }

    /** Its seconds at the corner are over. */
    fun tuck(tag: String) = move(tag, At.Tray)

    /** The owner acted on it or closed it: it is in neither place until it changes. */
    fun dismiss(tag: String) = move(tag, At.Gone)

    /** The tray's list is open. */
    fun readAll() = _marks.update { m -> m.mapValues { (_, v) -> if (v.at == At.Tray) v.copy(read = true) else v } }

    companion object {
        fun unread(marks: Map<String, Mark>): Int = marks.values.count { it.at == At.Tray && !it.read }

        fun at(marks: Map<String, Mark>, card: Card): At? =
            marks[card.tag]?.takeIf { it.nonce == card.str("nonce").orEmpty() }?.at
    }
}

/**
 * How long Windows keeps a notification up (Settings, Accessibility, Visual effects; 5 s unless the owner changed it).
 */
fun noticeMillis(): Long =
    runCatching {
        val seconds = Memory(4)
        if (User32Duration.INSTANCE.SystemParametersInfoW(0x2016, 0, seconds, 0)) seconds.getInt(0) * 1000L
        else null // SPI_GETMESSAGEDURATION
    }
        .getOrNull()
        ?.takeIf { it in 1000..300_000 } ?: 5000L

@Suppress("FunctionName")
private interface User32Duration : StdCallLibrary {
    fun SystemParametersInfoW(action: Int, param: Int, value: Memory, flags: Int): Boolean

    companion object {
        val INSTANCE: User32Duration by lazy {
            Native.load("user32", User32Duration::class.java, W32APIOptions.DEFAULT_OPTIONS)
        }
    }
}

@Structure.FieldOrder("cbSize", "hWnd", "uID", "guidItem")
internal class NotifyIconId : Structure() {
    @JvmField var cbSize = 0
    @JvmField var hWnd: HWND? = null
    @JvmField var uID = 0
    @JvmField var guidItem = GUID()
}

@Suppress("FunctionName")
private interface ShellIcon : StdCallLibrary {
    fun Shell_NotifyIconGetRect(id: NotifyIconId, rect: RECT): Int

    companion object {
        val INSTANCE: ShellIcon by lazy { Native.load("shell32", ShellIcon::class.java) }
    }
}

/**
 * The middle of Clark's tray icon (or of the arrow it is hidden behind) in AWT's units; null when Windows does not say.
 * AWT keeps the icon's window and number to itself: its window is this process's of class SunAwtTrayIcon.
 */
fun trayIconAt(): Point? = runCatching {
    val mine = ProcessHandle.current().pid().toInt()
    var hwnd: HWND? = null
    while (true) {
        hwnd = User32.INSTANCE.FindWindowEx(null, hwnd, "SunAwtTrayIcon", null) ?: return null
        val pid = IntByReference()
        User32.INSTANCE.GetWindowThreadProcessId(hwnd, pid)
        if (pid.value == mine) break
    }
    val rect = RECT()
    (0..8).firstOrNull { n ->
        val id =
            NotifyIconId().apply {
                hWnd = hwnd
                uID = n
                cbSize = size()
            }
        ShellIcon.INSTANCE.Shell_NotifyIconGetRect(id, rect) == 0 && rect.right > rect.left
    } ?: return null
    val scale =
        GraphicsEnvironment.getLocalGraphicsEnvironment()
            .defaultScreenDevice
            .defaultConfiguration
            .defaultTransform
            .scaleX
    Point(((rect.left + rect.right) / 2 / scale).toInt(), ((rect.top + rect.bottom) / 2 / scale).toInt())
}
    .getOrNull()

/** How long a card takes into the tray. */
const val TUCK = 420
private val Pulled = CubicBezierEasing(0.55f, 0f, 0.9f, 0.45f) // slow away from its place, fast into the icon

/**
 * Draws [content] into [target] (window pixels) as it shrinks, once [tucked]: the card is sucked into the tray icon.
 */
@Composable
fun IntoTray(tucked: Boolean, target: () -> Offset, content: @Composable () -> Unit) {
    val go = remember { Animatable(0f) }
    var middle by remember { mutableStateOf(Offset.Zero) }
    LaunchedEffect(tucked) { if (tucked) go.animateTo(1f, Motion.spec(TUCK, Pulled)) else go.snapTo(0f) }
    Box(
        Modifier.onGloballyPositioned { if (go.value == 0f) middle = it.boundsInWindow().center }
            .graphicsLayer {
                val k = go.value
                if (k > 0f) {
                    val to = target()
                    translationX = (to.x - middle.x) * k
                    translationY = (to.y - middle.y) * k
                    scaleX = 1 - 0.95f * k
                    scaleY = 1 - 0.95f * k
                    alpha = 1 - max(0f, (k - 0.7f) / 0.3f)
                }
            }
    ) {
        content()
    }
}

/** Calls [done] after [millis] in sight; the time stands still while the pointer is on the card. */
@Composable
fun Countdown(key: Any, held: Boolean, millis: Long, done: () -> Unit) {
    var left by remember(key) { mutableLongStateOf(millis) }
    LaunchedEffect(key, held) {
        if (held) return@LaunchedEffect
        val from = System.nanoTime()
        try {
            delay(left)
            done()
        } finally {
            left = max(0L, left - (System.nanoTime() - from) / 1_000_000)
        }
    }
}

/** What the owner does with a notification: [act] with a button's id, or null for a click on the card itself. */
class NoticeActions(val act: (Card, String?) -> Unit, val close: (Card) -> Unit)

const val TOAST_WIDTH = 364 // Windows 11's own

/**
 * A notification at the corner, in Windows 11's measures: 364 wide, 8 round, the app and × on top, buttons of one
 * width.
 */
@Composable
fun ToastCard(card: Card, actions: NoticeActions, hovered: (Boolean) -> Unit = {}) {
    val source = remember { MutableInteractionSource() }
    val hover by source.collectIsHoveredAsState()
    LaunchedEffect(hover) { hovered(hover) }
    Column(
        Modifier.width(TOAST_WIDTH.dp)
            .pop(Radius.lg, C.overlay)
            .hoverable(source)
            .clickable(remember { MutableInteractionSource() }, null) { actions.act(card, null) }
            .semantics { liveRegion = LiveRegionMode.Polite }
            .padding(Space.s16)
    ) {
        NoticeBody(card, actions)
    }
}

@Composable
private fun NoticeBody(card: Card, actions: NoticeActions) {
    Row(Modifier.fillMaxWidth().height(18.dp), verticalAlignment = Alignment.CenterVertically) {
        com.aston4215.clark.ui.Logo(width = 10.dp, height = 15.dp)
        Text("Clark", style = ts(12), color = C.fg3, modifier = Modifier.padding(start = Space.s8))
        Spacer(Modifier.weight(1f))
        Text(hm(card.long("at") ?: card.came), style = ts(12), color = C.fg3)
        Box(
            Modifier.padding(start = Space.s10).size(18.dp).clip(RoundedCornerShape(Radius.sm)).button(
                "Dismiss",
                Color.Transparent,
            ) {
                actions.close(card)
            },
            contentAlignment = Alignment.Center,
        ) {
            Icon(I.close, 10.dp, C.fg3)
        }
    }
    Text(
        card.str("title").orEmpty(),
        style = ts(14, 600, 1.4),
        modifier = Modifier.padding(top = Space.s8),
        maxLines = 2,
        overflow = TextOverflow.Ellipsis,
    )
    card.str("body")?.let {
        // an approval's body is the tool and its arguments: said in words, as on the page
        Text(
            com.aston4215.clark.ui.summaryText(it),
            style = ts(14, 400, 1.4),
            color = C.fg2,
            maxLines = 4,
            overflow = TextOverflow.Ellipsis,
        )
    }
    val buttons = card.buttons
    if (buttons.isNotEmpty())
        Row(Modifier.padding(top = Space.s14).fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(Space.s8)) {
            for ((id, label) in buttons) Box(
                Modifier.weight(1f).height(32.dp).clip(RoundedCornerShape(Radius.sm)).button(label, C.tint3) {
                    actions.act(card, id)
                },
                contentAlignment = Alignment.Center,
            ) {
                Text(label, style = ts(14), color = C.fg, maxLines = 1)
            }
        }
}

@Composable
private fun Modifier.button(label: String, fill: Color, onClick: () -> Unit): Modifier {
    val source = remember { MutableInteractionSource() }
    val hover by source.collectIsHoveredAsState()
    return background(com.aston4215.clark.ui.fade(if (hover) C.tint4 else fill))
        .hoverable(source)
        .clickable(
            source,
            null,
            onClickLabel = label,
            role = androidx.compose.ui.semantics.Role.Button,
            onClick = onClick,
        )
        .pointerHoverIcon(PointerIcon.Hand)
}

/** The tray's list: the notifications that wait, newest first, above the menu. */
@Composable
fun NoticeList(cards: List<Card>, most: Int, actions: NoticeActions) {
    Column(Modifier.width(TOAST_WIDTH.dp).pop(Radius.lg, C.overlay)) {
        Text(
            "Notifications",
            style = ts(13, 600),
            modifier = Modifier.padding(start = Space.s16, top = Space.s12, bottom = Space.s8),
        )
        Column(Modifier.heightIn(max = (most - 40).dp).verticalScroll(rememberScrollState())) {
            for (card in cards) {
                Box(Modifier.fillMaxWidth().height(1.dp).background(C.tint2))
                Column(Modifier.fillMaxWidth().clickable { actions.act(card, null) }.padding(Space.s16)) {
                    NoticeBody(card, actions)
                }
            }
        }
    }
}
