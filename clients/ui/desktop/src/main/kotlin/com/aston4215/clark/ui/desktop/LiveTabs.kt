package com.aston4215.clark.ui.desktop

import androidx.compose.foundation.Canvas
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.text.BasicTextField
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.ExperimentalComposeUiApi
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.alpha
import androidx.compose.ui.focus.FocusRequester
import androidx.compose.ui.focus.focusRequester
import androidx.compose.ui.graphics.FilterQuality
import androidx.compose.ui.graphics.ImageBitmap
import androidx.compose.ui.graphics.toComposeImageBitmap
import androidx.compose.ui.input.key.Key
import androidx.compose.ui.input.key.KeyEvent
import androidx.compose.ui.input.key.KeyEventType
import androidx.compose.ui.input.key.isAltPressed
import androidx.compose.ui.input.key.isCtrlPressed
import androidx.compose.ui.input.key.isShiftPressed
import androidx.compose.ui.input.key.key
import androidx.compose.ui.input.key.onPreviewKeyEvent
import androidx.compose.ui.input.key.type
import androidx.compose.ui.input.pointer.PointerButton
import androidx.compose.ui.input.pointer.PointerEventType
import androidx.compose.ui.input.pointer.pointerInput
import androidx.compose.ui.layout.onSizeChanged
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.input.TextFieldValue
import androidx.compose.ui.unit.IntSize
import androidx.compose.ui.unit.dp
import com.aston4215.clark.ui.C
import com.aston4215.clark.ui.Spinner
import com.aston4215.clark.ui.WebTab
import java.util.Base64
import java.util.concurrent.Executors
import kotlin.concurrent.thread
import kotlin.math.abs
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.withContext
import kotlinx.serialization.json.JsonArray
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonObjectBuilder
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.booleanOrNull
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.put
import org.jetbrains.skia.Image

/**
 * The tabs Agents have open in Clark's own browser: the `browser` process connects to the overlay channel (its side and
 * the messages: core/src/clark/browser/live.py) and sends the list, and pictures of the one tab this page watches; the
 * owner's pointer and keys go back. What is typed here goes to that page only and is never logged.
 */
class LiveTabs(private val tabs: BrowserTabs) {
    private class Frame(val tab: String, val jpeg: ByteArray)

    private val frame = MutableStateFlow<Frame?>(null)
    private val sending = Executors.newSingleThreadExecutor {
        thread(start = false, name = "clark-browser-input", isDaemon = true) { it.run() }
    }
    @Volatile private var peer: ((JsonObject) -> Unit)? = null
    @Volatile private var watched: JsonObject? = null

    /** The `browser` process is connected: [send] reaches it. */
    fun connected(send: (JsonObject) -> Unit) {
        peer = send
        watched?.let(::tell)
    }

    fun gone(send: (JsonObject) -> Unit) {
        if (peer !== send) return
        peer = null
        frame.value = null
        tabs.agentTabs(emptyList())
    }

    /** A message of the `browser` process. */
    fun take(m: JsonObject) {
        fun JsonObject.str(k: String) = (this[k] as? JsonPrimitive)?.takeIf { it.isString }?.content
        fun JsonObject.on(k: String) = (this[k] as? JsonPrimitive)?.booleanOrNull ?: false
        when (m.str("type")) {
            "tabs" ->
                tabs.agentTabs(
                    (m["tabs"] as? JsonArray).orEmpty().mapNotNull { t ->
                        val o = t as? JsonObject ?: return@mapNotNull null
                        WebTab(
                            o.str("id") ?: return@mapNotNull null,
                            o.str("title").orEmpty(),
                            o.str("url").orEmpty(),
                            agent = o.str("agent") ?: return@mapNotNull null,
                            step = o.str("step"),
                            back = true,
                            forward = true,
                        )
                    }
                )
            "signin" ->
                tabs.signedIn(
                    m.str("tab") ?: return,
                    m.str("site") ?: return,
                    m.str("user"),
                    m.str("password") ?: return,
                )
            "frame" -> frame.value = Frame(m.str("tab") ?: return, Base64.getDecoder().decode(m.str("jpeg") ?: return))
        }
    }

    private fun tell(m: JsonObject) {
        val to = peer ?: return
        sending.execute { runCatching { to(m) } }
    }

    private fun tell(type: String, tab: String, more: JsonObjectBuilder.() -> Unit = {}) =
        tell(
            buildJsonObject {
                put("type", type)
                put("tab", tab)
                more()
            }
        )

    /** back, forward, reload, close, or go to [url]. */
    fun act(tab: String, what: String, url: String? = null) =
        tell("act", tab) {
            put("act", what)
            if (url != null) put("url", url)
        }

    /** Pictures of [tab] from now on, [ratio] = height by width of the place they fill; null: none. */
    private fun watch(tab: String?, ratio: Float = 0f) {
        if (tab == null) frame.value = null
        watched =
            buildJsonObject {
                    put("type", "watch")
                    put("tab", tab)
                    put("ratio", ratio)
                }
                .also(::tell)
    }

    @OptIn(ExperimentalComposeUiApi::class) // the pointer's button
    @Composable
    fun View(tab: WebTab, shown: Boolean, modifier: Modifier) {
        var size by remember { mutableStateOf(IntSize.Zero) }
        var image by remember { mutableStateOf<ImageBitmap?>(null) }
        val focus = remember { FocusRequester() }
        LaunchedEffect(tab.id, shown, size) {
            if (shown && size.width > 0 && size.height > 0) watch(tab.id, size.height.toFloat() / size.width)
        }
        DisposableEffect(tab.id, shown) { onDispose { watch(null) } }
        LaunchedEffect(tab.id) {
            frame.collect { f ->
                if (f?.tab == tab.id)
                    image =
                        withContext(Dispatchers.Default) {
                            runCatching { Image.makeFromEncoded(f.jpeg).toComposeImageBitmap() }.getOrNull()
                        } ?: image
            }
        }
        Box(
            modifier
                .onSizeChanged { size = it }
                .semantics { contentDescription = "Page opened by an Agent" }
                .pointerInput(tab.id) {
                    awaitPointerEventScope {
                        var moved = 0L
                        var clicks = Clicks()
                        while (true) {
                            val e = awaitPointerEvent()
                            val c = e.changes.firstOrNull() ?: continue
                            val shownAt = drawn(image ?: continue, size)
                            val x = c.position.x / shownAt.width
                            val y = c.position.y / shownAt.height
                            val button =
                                when (e.button) {
                                    PointerButton.Secondary -> "right"
                                    PointerButton.Tertiary -> "middle"
                                    else -> "left"
                                }
                            fun mouse(kind: String, more: JsonObjectBuilder.() -> Unit = {}) =
                                tell("mouse", tab.id) {
                                    put("kind", kind)
                                    put("x", x.coerceIn(0f, 1f))
                                    put("y", y.coerceIn(0f, 1f))
                                    more()
                                }
                            when (e.type) {
                                PointerEventType.Press ->
                                    if (x <= 1f && y <= 1f) {
                                        focus.requestFocus()
                                        clicks = clicks.next(c.uptimeMillis, c.position.x, c.position.y)
                                        mouse("down") {
                                            put("button", button)
                                            put("clicks", clicks.count)
                                        }
                                    }
                                PointerEventType.Release ->
                                    mouse("up") {
                                        put("button", button)
                                        put("clicks", clicks.count.coerceAtLeast(1))
                                    }
                                PointerEventType.Move ->
                                    if (c.uptimeMillis - moved >= 30) {
                                        moved = c.uptimeMillis
                                        mouse("move")
                                    }
                                PointerEventType.Scroll ->
                                    mouse("wheel") {
                                        put("dx", c.scrollDelta.x * 100)
                                        put("dy", c.scrollDelta.y * 100)
                                    }
                            }
                            e.changes.forEach { it.consume() }
                        }
                    }
                }
        ) {
            Typing(tab.id, focus)
            val now = image
            if (now == null) Box(Modifier.fillMaxSize(), Alignment.Center) { Spinner(20.dp, C.fg3) }
            else
                Canvas(Modifier.fillMaxSize()) {
                    drawImage(now, dstSize = drawn(now, size), filterQuality = FilterQuality.Medium)
                }
        }
    }

    /**
     * What the keyboard gives: text through an unseen field, so Korean composes as anywhere, and the other keys by
     * name.
     */
    @Composable
    private fun Typing(tab: String, focus: FocusRequester) {
        var value by remember { mutableStateOf(TextFieldValue("")) }
        val typed = remember {
            Typed({ tell("text", tab) { put("text", it) } }, { tell("compose", tab) { put("text", it) } })
        }
        BasicTextField(
            value,
            { value = typed.take(it) },
            Modifier.size(1.dp).alpha(0f).focusRequester(focus).onPreviewKeyEvent { e ->
                val key = keyName(e) ?: return@onPreviewKeyEvent false
                if (e.type == KeyEventType.KeyDown) tell("key", tab) { put("key", key) }
                true
            },
        )
    }

    companion object {
        /** The picture's size on the page: as wide as it, or as high. */
        internal fun drawn(image: ImageBitmap, place: IntSize): IntSize {
            val k = minOf(place.width.toFloat() / image.width, place.height.toFloat() / image.height)
            return IntSize((image.width * k).toInt().coerceAtLeast(1), (image.height * k).toInt().coerceAtLeast(1))
        }

        private val NAMED =
            mapOf(
                Key.Enter to "Enter",
                Key.NumPadEnter to "Enter",
                Key.Backspace to "Backspace",
                Key.Delete to "Delete",
                Key.Tab to "Tab",
                Key.Escape to "Escape",
                Key.DirectionLeft to "ArrowLeft",
                Key.DirectionRight to "ArrowRight",
                Key.DirectionUp to "ArrowUp",
                Key.DirectionDown to "ArrowDown",
                Key.MoveHome to "Home",
                Key.MoveEnd to "End",
                Key.PageUp to "PageUp",
                Key.PageDown to "PageDown",
            )
        private val EDITS = mapOf(Key.A to "a", Key.C to "c", Key.V to "v", Key.X to "x", Key.Z to "z", Key.Y to "y")

        /** The key as Playwright names it, with what is held; null: it gives text, or is the app's. */
        internal fun keyName(e: KeyEvent): String? {
            val name = NAMED[e.key] ?: EDITS[e.key]?.takeIf { e.isCtrlPressed && !e.isAltPressed } ?: return null
            return (if (e.isCtrlPressed) "Control+" else "") +
                (if (e.isAltPressed) "Alt+" else "") +
                (if (e.isShiftPressed) "Shift+" else "") +
                name
        }
    }
}

/** Presses near each other in place and time are a double or triple click. */
internal class Clicks(
    val count: Int = 0,
    private val at: Long = 0,
    private val x: Float = 0f,
    private val y: Float = 0f,
) {
    fun next(now: Long, nx: Float, ny: Float) =
        Clicks(if (count in 1..2 && now - at < 500 && abs(nx - x) < 6 && abs(ny - y) < 6) count + 1 else 1, now, nx, ny)
}

/**
 * Tells the new text of an unseen field from what was sent: [text] once it is final, [compose] while the IME still
 * changes it.
 */
internal class Typed(private val text: (String) -> Unit, private val compose: (String) -> Unit) {
    private var sent = 0
    private var composing = ""

    fun take(v: TextFieldValue): TextFieldValue {
        val c = v.composition
        val final =
            v.text.substring(minOf(sent, v.text.length), maxOf(minOf(sent, v.text.length), c?.min ?: v.text.length))
        if (final.isNotEmpty()) {
            text(final)
            composing = ""
        }
        val now = if (c == null) "" else v.text.substring(c.min, c.max)
        if (now != composing) {
            compose(now)
            composing = now
        }
        if (c == null) {
            sent = 0
            return TextFieldValue("")
        } // the field is emptied only between compositions: that would end one
        sent = c.min
        return v
    }
}
