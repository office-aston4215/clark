package com.aston4215.clark.ui

import androidx.compose.foundation.Canvas
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.focusable
import androidx.compose.foundation.gestures.awaitEachGesture
import androidx.compose.foundation.gestures.awaitFirstDown
import androidx.compose.foundation.gestures.calculateCentroid
import androidx.compose.foundation.gestures.calculatePan
import androidx.compose.foundation.gestures.calculateZoom
import androidx.compose.foundation.interaction.MutableInteractionSource
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.BoxWithConstraints
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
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
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.key
import androidx.compose.runtime.mutableStateMapOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.rememberUpdatedState
import androidx.compose.runtime.setValue
import androidx.compose.runtime.staticCompositionLocalOf
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.draw.clipToBounds
import androidx.compose.ui.focus.FocusRequester
import androidx.compose.ui.focus.focusRequester
import androidx.compose.ui.focus.onFocusChanged
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.geometry.Rect
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.ColorFilter
import androidx.compose.ui.graphics.ColorMatrix
import androidx.compose.ui.graphics.ImageBitmap
import androidx.compose.ui.graphics.PathEffect
import androidx.compose.ui.graphics.RectangleShape
import androidx.compose.ui.graphics.Shadow
import androidx.compose.ui.graphics.drawscope.DrawScope
import androidx.compose.ui.graphics.drawscope.Stroke
import androidx.compose.ui.graphics.drawscope.withTransform
import androidx.compose.ui.graphics.vector.PathParser
import androidx.compose.ui.input.key.Key
import androidx.compose.ui.input.key.KeyEventType
import androidx.compose.ui.input.key.key
import androidx.compose.ui.input.key.onKeyEvent
import androidx.compose.ui.input.key.type
import androidx.compose.ui.input.pointer.PointerEventType
import androidx.compose.ui.input.pointer.PointerIcon
import androidx.compose.ui.input.pointer.pointerHoverIcon
import androidx.compose.ui.input.pointer.pointerInput
import androidx.compose.ui.input.pointer.positionChanged
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.ui.platform.LocalUriHandler
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.onClick
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.drawText
import androidx.compose.ui.text.rememberTextMeasurer
import androidx.compose.ui.unit.Dp
import androidx.compose.ui.unit.IntOffset
import androidx.compose.ui.unit.IntSize
import androidx.compose.ui.unit.dp
import kotlin.math.PI
import kotlin.math.asinh
import kotlin.math.atan
import kotlin.math.ceil
import kotlin.math.cos
import kotlin.math.floor
import kotlin.math.pow
import kotlin.math.roundToInt
import kotlin.math.sinh
import kotlin.math.tan
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import kotlinx.serialization.json.JsonObject
import org.jetbrains.compose.resources.decodeToImageBitmap

// The map a place is marked on (boards W-40d, A-40d): OpenStreetMap's tiles, drawn dark by the app itself.

/** A position on the earth, in degrees. */
data class Spotted(val lat: Double, val lon: Double)

/** A place there is already. */
internal data class Marked(val name: String, val at: Spotted, val radius: Double)

/** One 256 px image of the map: there are 2^[z] in each direction. */
data class Tile(val z: Int, val x: Int, val y: Int)

/**
 * A tile's image file, null when it did not come. The server's policy: only what is on screen is asked for, and it is
 * kept.
 */
expect suspend fun mapTile(tile: Tile): ByteArray?

/** Where the tiles come from: tests draw their own, so they never use the network. */
val LocalTiles = staticCompositionLocalOf<suspend (Tile) -> ByteArray?> { ::mapTile }

/** Where this device is; null where the app cannot tell (Windows), and its answer null when it has no position. */
val LocalWhere = staticCompositionLocalOf<(suspend () -> Spotted?)?> { null }

internal const val ZOOM_FAR = 3.0
internal const val ZOOM_NEAR = 19.0 // the server's last level
private const val SIDE = 256.0

/**
 * What the map shows: the point in its middle (0 to 1 across the Web Mercator square) and how near. Lengths are in dp.
 */
internal data class MapView(val x: Double, val y: Double, val zoom: Double) {
    /** The whole world's side. */
    val world
        get() = SIDE * 2.0.pow(zoom)

    fun moved(dx: Double, dy: Double) =
        copy(x = (x - dx / world).coerceIn(0.0, 1.0), y = (y - dy / world).coerceIn(0.0, 1.0))

    /** Nearer or farther by [by] levels; what lies ([dx], [dy]) off the middle stays there. */
    fun zoomed(by: Double, dx: Double = 0.0, dy: Double = 0.0): MapView {
        val to = copy(zoom = (zoom + by).coerceIn(ZOOM_FAR, ZOOM_NEAR))
        return to.copy(
            x = (x + dx / world - dx / to.world).coerceIn(0.0, 1.0),
            y = (y + dy / world - dy / to.world).coerceIn(0.0, 1.0),
        )
    }

    /** How far [at] lies from the middle. */
    fun off(at: Spotted) = (acrossOf(at.lon) - x) * world to (downOf(at.lat) - y) * world

    /** What lies ([dx], [dy]) off the middle, to five decimals: about a metre. */
    fun at(dx: Double, dy: Double) =
        Spotted(five(latOf((y + dy / world).coerceIn(0.0, 1.0))), five((x + dx / world).coerceIn(0.0, 1.0) * 360 - 180))

    /** The tiles of level [z] that a [width] x [height] window needs. */
    fun tiles(z: Int, width: Double, height: Double): List<Tile> {
        val n = 2.0.pow(z)
        fun span(mid: Double, side: Double) =
            floor((mid - side / 2 / world) * n).toInt().coerceAtLeast(0)..floor((mid + side / 2 / world) * n)
                    .toInt()
                    .coerceAtMost(n.toInt() - 1)
        return span(y, height).flatMap { ty -> span(x, width).map { tx -> Tile(z, tx, ty) } }
    }
}

internal fun acrossOf(lon: Double) = (lon + 180) / 360

internal fun downOf(lat: Double) = (1 - asinh(tan(lat.coerceIn(-85.0511, 85.0511) * PI / 180)) / PI) / 2

internal fun latOf(down: Double) = atan(sinh(PI * (1 - 2 * down))) * 180 / PI

private fun five(degrees: Double) = kotlin.math.round(degrees * 100_000) / 100_000

/** Metres as dp at [lat]: Mercator draws the same metre longer away from the equator. */
internal fun MapView.long(metres: Double, lat: Double) = metres * world / (40_075_016.686 * cos(lat * PI / 180))

internal fun viewOf(at: Spotted, zoom: Double) = MapView(acrossOf(at.lon), downOf(at.lat), zoom)

/** Grey and turned over: light streets on black, as the app's own colours. */
private val DARK by lazy {
    ColorFilter.colorMatrix(
        ColorMatrix(
            floatArrayOf(
                -0.2f,
                -0.67f,
                -0.07f,
                0f,
                236f,
                -0.2f,
                -0.67f,
                -0.07f,
                0f,
                236f,
                -0.2f,
                -0.67f,
                -0.07f,
                0f,
                236f,
                0f,
                0f,
                0f,
                1f,
                0f,
            )
        )
    )
} // lazy: they need the graphics the first window sets up
private val PIN by lazy {
    PathParser().parsePathString("M15 37C15 37 28 23.5 28 14A13 13 0 0 0 2 14C2 23.5 15 37 15 37Z").toPath()
}
private const val KEPT = 160 // tiles held in memory while the map is open, 256 KB each

/**
 * The map: a click or tap marks [pin] (read as it is now, so that quick keys add up), the pin can be dragged, the
 * ground moves under a drag, a wheel or a pinch zooms. [radius] metres are drawn round the pin and [others], the places
 * there are, dashed. The arrow keys move the pin. A new [jump] is brought to the middle. [top]: how much of the map's
 * upper edge something else covers.
 */
@Composable
internal fun PlaceMap(
    start: MapView,
    pin: () -> Spotted?,
    radius: Double?,
    others: List<Marked>,
    onMark: (Spotted) -> Unit,
    modifier: Modifier = Modifier,
    jump: Spotted? = null,
    top: Dp = 0.dp,
) =
    BoxWithConstraints(modifier.clipToBounds().background(C.bg)) {
        var view by remember { mutableStateOf(start) }
        LaunchedEffect(jump) { if (jump != null) view = viewOf(jump, maxOf(view.zoom, CLOSE + 1)) }
        val at = pin()
        val mark by rememberUpdatedState(onMark)
        val density = LocalDensity.current.density
        val phone = isPhone()
        val load = LocalTiles.current
        val images = remember { mutableStateMapOf<Tile, ImageBitmap>() }
        var failed by remember { mutableStateOf(false) }
        var attempt by remember { mutableStateOf(0) }
        // on a dense screen the next level's tiles, drawn smaller: sharp, and their names can still be read
        val z =
            (if (density >= 1.5f) ceil(view.zoom) else floor(view.zoom + 0.5)).toInt().coerceAtMost(ZOOM_NEAR.toInt())
        val tiles = view.tiles(z, maxWidth.value.toDouble(), maxHeight.value.toDouble())
        for (t in tiles) key(t, attempt) {
            LaunchedEffect(Unit) { // ends when the tile leaves the screen
                if (t in images) return@LaunchedEffect
                val image =
                    try {
                        withContext(Dispatchers.Default) { load(t)?.decodeToImageBitmap() }
                    } catch (e: CancellationException) {
                        throw e
                    } catch (_: Exception) {
                        null
                    } // not an image
                if (image == null) {
                    failed = true
                    return@LaunchedEffect
                }
                if (images.size >= KEPT) images.keys.filter { it !in tiles }.forEach(images::remove)
                images[t] = image
            }
        }

        val measure = rememberTextMeasurer()
        val name = T.meta.copy(color = C.fg2, shadow = Shadow(Color.Black, blurRadius = 6f))
        val source = remember { MutableInteractionSource() }
        val focus = remember { FocusRequester() }
        var pointed by remember {
            mutableStateOf(false)
        } // the ring is for the keyboard: a click takes the focus without it
        Canvas(
            Modifier.fillMaxSize()
                .then(if (pointed) Modifier else Modifier.focusRing(source, RectangleShape))
                .semantics {
                    contentDescription =
                        "Map. " + (at?.let { "Marked at ${degrees(it.lat)}, ${degrees(it.lon)}" } ?: "No place marked")
                    onClick("Mark the middle of the map") {
                        mark(view.at(0.0, 0.0))
                        true
                    }
                }
                .onKeyEvent { e ->
                    val (dx, dy) =
                        when (e.key) {
                            Key.DirectionLeft -> -8.0 to 0.0
                            Key.DirectionRight -> 8.0 to 0.0
                            Key.DirectionUp -> 0.0 to -8.0
                            Key.DirectionDown -> 0.0 to 8.0
                            else -> return@onKeyEvent false
                        }
                    if (e.type == KeyEventType.KeyDown) {
                        pointed = false
                        val (x, y) = pin()?.let(view::off) ?: (0.0 to 0.0)
                        val to = view.at(x + dx, y + dy)
                        mark(to)
                        val (ox, oy) = view.off(to) // the pin stays in sight
                        if (kotlin.math.abs(ox) > maxWidth.value * 0.4 || kotlin.math.abs(oy) > maxHeight.value * 0.4)
                            view = view.moved(-ox, -oy)
                    }
                    true
                }
                .focusRequester(focus)
                .onFocusChanged { if (!it.isFocused) pointed = false }
                .focusable(interactionSource = source)
                .pointerHoverIcon(PointerIcon.Crosshair)
                .pointerInput(Unit) {
                    fun Offset.off() = (x - size.width / 2.0) / density to (y - size.height / 2.0) / density
                    awaitEachGesture {
                        val down = awaitFirstDown()
                        down.consume() // or the dialog under the map takes the focus
                        pointed = true
                        focus.requestFocus() // the arrow keys go on from here, and a phone's keyboard closes
                        val (dx, dy) = down.position.off()
                        // the pin's body stands over its tip: taken anywhere on it, it keeps that distance to the
                        // pointer
                        val held =
                            pin()
                                ?.let(view::off)
                                ?.let { (x, y) -> x - dx to y - dy }
                                ?.takeIf { (x, y) -> x in -22.0..22.0 && y in -6.0..42.0 }
                        var moved = false
                        do {
                            val e = awaitPointerEvent()
                            val fingers = e.changes.filter { it.pressed }
                            if (fingers.size > 1) {
                                moved = true
                                val (cx, cy) =
                                    e.calculateCentroid(useCurrent = false).takeIf { it != Offset.Unspecified }?.off()
                                        ?: (0.0 to 0.0)
                                val pan = e.calculatePan() / density
                                view =
                                    view
                                        .zoomed(kotlin.math.log2(e.calculateZoom().toDouble()), cx, cy)
                                        .moved(pan.x.toDouble(), pan.y.toDouble())
                            } else
                                fingers.firstOrNull()?.let { f ->
                                    if ((f.position - down.position).getDistance() > viewConfiguration.touchSlop)
                                        moved = true
                                    if (moved) {
                                        val (x, y) = f.position.off()
                                        val by = (f.position - f.previousPosition) / density
                                        if (held != null) mark(view.at(x + held.first, y + held.second))
                                        else view = view.moved(by.x.toDouble(), by.y.toDouble())
                                    }
                                }
                            e.changes.forEach { if (it.positionChanged()) it.consume() }
                        } while (e.changes.any { it.pressed })
                        if (!moved && held == null) mark(view.at(dx, dy))
                    }
                }
                .pointerInput(Unit) {
                    awaitPointerEventScope {
                        while (true) {
                            val e = awaitPointerEvent()
                            if (e.type != PointerEventType.Scroll) continue
                            val c = e.changes.first()
                            view =
                                view.zoomed(
                                    -c.scrollDelta.y * 0.5,
                                    (c.position.x - size.width / 2.0) / density,
                                    (c.position.y - size.height / 2.0) / density,
                                )
                            e.changes.forEach { it.consume() }
                        }
                    }
                }
        ) {
            for (t in tiles) tile(view, t, images)
            for ((word, spot, reach) in others) {
                val p = place(view, spot)
                val r = view.long(reach, spot.lat).toFloat().dp.toPx()
                if (!Rect(Offset.Zero, size).inflate(r).contains(p)) continue
                drawCircle(
                    C.fg2,
                    r,
                    p,
                    style =
                        Stroke(
                            1.5.dp.toPx(),
                            pathEffect = PathEffect.dashPathEffect(floatArrayOf(4.dp.toPx(), 4.dp.toPx())),
                        ),
                )
                drawCircle(C.fg2, 4.dp.toPx(), p)
                val text = measure.measure(word, name)
                drawText(text, topLeft = p + Offset(10.dp.toPx(), -text.size.height / 2f))
            }
            if (at != null) {
                val p = place(view, at)
                if (radius != null)
                    view.long(radius, at.lat).toFloat().dp.toPx().let { r ->
                        drawCircle(C.white.copy(alpha = 0.12f), r, p)
                        drawCircle(C.white, r, p, style = Stroke(1.5.dp.toPx()))
                    }
                val k = 1.dp.toPx()
                withTransform({
                    translate(p.x - 15 * k, p.y - 37 * k)
                    scale(k, k, Offset.Zero)
                }) {
                    drawPath(PIN, C.white)
                    drawPath(PIN, C.black, style = Stroke(1.5f))
                    drawCircle(C.black, 4.5f, Offset(15f, 14f))
                }
            }
        }

        val side = if (phone) 44.dp else 32.dp
        val box = RoundedCornerShape(Radius.xl)
        @Composable
        fun Knobs(content: @Composable () -> Unit) =
            Column(Modifier.clip(box).background(C.pop).border(1.dp, C.tint4, box)) { content() }
        val where = LocalWhere.current
        val scope = rememberCoroutineScope()
        var looking by remember { mutableStateOf(false) }
        Column(
            Modifier.align(if (phone) Alignment.TopEnd else Alignment.BottomEnd)
                .padding(top = if (phone) top else 0.dp)
                .padding(if (phone) Space.s12 else Space.s14),
            Arrangement.spacedBy(Space.s10),
        ) {
            Knobs {
                IconBtn(
                    I.plus,
                    "Zoom in",
                    { view = view.zoomed(1.0) },
                    size = side,
                    color = C.fg,
                    enabled = view.zoom < ZOOM_NEAR,
                )
                Box(Modifier.width(side).height(1.dp).background(C.tint3))
                IconBtn(
                    I.minus,
                    "Zoom out",
                    { view = view.zoomed(-1.0) },
                    size = side,
                    color = C.fg,
                    enabled = view.zoom > ZOOM_FAR,
                )
            }
            if (where != null)
                Knobs {
                    IconBtn(
                        I.locate,
                        "Go to where this phone is",
                        {
                            looking = true
                            scope.launch {
                                try {
                                    where()?.let { view = viewOf(it, maxOf(view.zoom, CLOSE)) }
                                        ?: Toast.show("This phone's position is not known", bad = true)
                                } finally {
                                    looking = false
                                }
                            }
                        },
                        size = side,
                        iconSize = 18.dp,
                        color = if (looking) C.fg4 else C.fg,
                        enabled = !looking,
                    )
                }
        }
        val links = LocalUriHandler.current
        Text(
            "© OpenStreetMap contributors",
            Modifier.align(Alignment.BottomStart)
                .background(C.bg.copy(alpha = 0.6f))
                .press { links.openUri("https://www.openstreetmap.org/copyright") }
                .padding(horizontal = Space.s8, vertical = Space.s4),
            style = T.caption,
            color = C.fg3,
        )
        if (failed)
            Column(
                Modifier.align(Alignment.TopStart)
                    .padding(top = top)
                    .padding(Space.s12)
                    .clip(box)
                    .background(C.pop)
                    .border(1.dp, C.tint4, box)
                    .padding(Space.s12),
                Arrangement.spacedBy(Space.s8),
            ) {
                Quiet("Part of the map did not load.", color = C.fg2)
                Btn(
                    "Try again",
                    {
                        failed = false
                        attempt++
                    },
                    size = BtnSize.Row,
                )
            }
    }

/**
 * How near a map opens round a place, and one without any: the streets, or Korea. A half level draws the tiles at 181
 * dp, sharp on a dense screen.
 */
internal const val CLOSE = 15.5
private val NOWHERE = MapView(acrossOf(127.8), downOf(36.4), 6.6)

/** Where the map opens: at the place itself, else at the first one known (Home first). */
internal fun openAt(at: Spotted?, known: List<Spotted>) =
    at?.let { viewOf(it, CLOSE + 1) } ?: known.firstOrNull()?.let { viewOf(it, CLOSE) } ?: NOWHERE

private fun DrawScope.place(view: MapView, at: Spotted): Offset {
    val (x, y) = view.off(at)
    return Offset(size.width / 2 + x.toFloat().dp.toPx(), size.height / 2 + y.toFloat().dp.toPx())
}

/** [t]'s image, or while it loads the part of a farther level's that covers it. */
private fun DrawScope.tile(view: MapView, t: Tile, images: Map<Tile, ImageBitmap>) {
    val k = view.world * density
    fun edge(i: Int, mid: Double, side: Float) = floor((i / 2.0.pow(t.z) - mid) * k + side / 2).roundToInt()
    val from = IntOffset(edge(t.x, view.x, size.width), edge(t.y, view.y, size.height))
    val to =
        IntOffset(edge(t.x + 1, view.x, size.width), edge(t.y + 1, view.y, size.height)) // the next one's edge: no seam
    for (up in 0..4) {
        val image = images[Tile(t.z - up, t.x shr up, t.y shr up)] ?: continue
        val part = image.width shr up
        val mask = (1 shl up) - 1
        drawImage(
            image,
            IntOffset((t.x and mask) * part, (t.y and mask) * part),
            IntSize(part, part),
            from,
            IntSize(to.x - from.x, to.y - from.y),
            colorFilter = DARK,
        )
        return
    }
}

/**
 * An address or a name to a position, over the map's upper edge. It asks (through Core, OpenStreetMap's Nominatim) only
 * on Enter or Search: the service forbids to complete what is being typed.
 */
@Composable
internal fun PlaceSearch(client: UiClient, modifier: Modifier = Modifier, onPick: (String, Spotted) -> Unit) {
    var text by remember { mutableStateOf("") }
    var found by remember { mutableStateOf<List<JsonObject>?>(null) }
    var failed by remember { mutableStateOf<String?>(null) }
    var busy by remember { mutableStateOf(false) }
    val scope = rememberCoroutineScope()
    fun search() {
        if (busy || text.isBlank()) return
        busy = true
        scope.launch {
            try {
                val a = client.call("device.place.search", args("text" to text.trim()))
                failed = if (a.ok) null else a.message ?: a.code ?: "Clark did not answer."
                found = if (a.ok) a.data?.rows("places").orEmpty() else null
            } finally {
                busy = false
            }
        }
    }
    val box = RoundedCornerShape(Radius.xl)
    Column(modifier, Arrangement.spacedBy(Space.s6)) {
        Row(
            Modifier.clip(box).background(C.pop).border(1.dp, C.tint4, box).padding(Space.s6),
            Arrangement.spacedBy(Space.s6),
            Alignment.CenterVertically,
        ) {
            Input(
                text,
                {
                    text = it.take(200)
                    found = null
                    failed = null
                },
                Modifier.weight(1f),
                placeholder = "Search for an address or a name",
                field = Field.Search,
                onSubmit = ::search,
            )
            Btn(if (busy) "Searching…" else "Search", ::search, enabled = text.isNotBlank() && !busy)
        }
        val rows = found
        if (rows != null || failed != null)
            Column(
                Modifier.fillMaxWidth()
                    .clip(box)
                    .background(C.pop)
                    .border(1.dp, C.tint4, box)
                    .heightIn(max = 240.dp)
                    .verticalScroll(rememberScrollState())
                    .padding(horizontal = Space.s12)
            ) {
                failed?.let { Quiet(it, Modifier.padding(vertical = Space.s10), C.dangerFg, lines = 3) }
                if (rows != null && rows.isEmpty())
                    Quiet(
                        "No match. Mark the place on the map instead.",
                        Modifier.padding(vertical = Space.s10),
                        lines = 2,
                    )
                rows.orEmpty().forEachIndexed { i, r ->
                    val name = r.str("name").orEmpty()
                    Box(
                        Modifier.fillMaxWidth()
                            .hairline(i > 0)
                            .pressRow({
                                val lat = r.num("lat")
                                val lon = r.num("lon")
                                if (lat != null && lon != null) onPick(name, Spotted(lat, lon))
                                found = null
                            })
                            .heightIn(min = if (isPhone()) 48.dp else 40.dp)
                            .padding(vertical = Space.s8),
                        Alignment.CenterStart,
                    ) {
                        Plain(name, lines = 2)
                    }
                }
            }
    }
}
