package com.aston4215.clark.ui

import androidx.compose.animation.core.Animatable
import androidx.compose.animation.core.animateOffsetAsState
import androidx.compose.foundation.Canvas
import androidx.compose.foundation.gestures.detectTapGestures
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.offset
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.Stable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.key
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberUpdatedState
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.alpha
import androidx.compose.ui.geometry.CornerRadius
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.geometry.Size
import androidx.compose.ui.graphics.BlendMode
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.CompositingStrategy
import androidx.compose.ui.graphics.Paint
import androidx.compose.ui.graphics.Path
import androidx.compose.ui.graphics.PointMode
import androidx.compose.ui.graphics.StrokeCap
import androidx.compose.ui.graphics.drawscope.DrawScope
import androidx.compose.ui.graphics.drawscope.Stroke
import androidx.compose.ui.graphics.drawscope.drawIntoCanvas
import androidx.compose.ui.graphics.graphicsLayer
import androidx.compose.ui.input.pointer.PointerEventType
import androidx.compose.ui.input.pointer.PointerIcon
import androidx.compose.ui.input.pointer.pointerHoverIcon
import androidx.compose.ui.input.pointer.pointerInput
import androidx.compose.ui.layout.layout
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.SpanStyle
import androidx.compose.ui.text.TextStyle
import androidx.compose.ui.text.buildAnnotatedString
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.rememberTextMeasurer
import androidx.compose.ui.text.withStyle
import androidx.compose.ui.unit.IntOffset
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import kotlin.math.max
import kotlin.math.min
import kotlin.math.roundToInt

/*
 * The drawing of the Memory map (boards W-30a, A-30a): a point per memory, a thin line per relation, a ring on each
 * memory of the last hour, and the names that fit. Nothing moves but the change from one picture to the next.
 */

private const val MOVE = 620 // ms from everything to the picked one and back
private const val DIM = 0.12f // what a kind or a search leaves out

/**
 * Where every node is and how bright, in the board's units. [home]: 1 with all relations drawn, 0 around a picked one.
 */
private class Pose(
    val map: MapData,
    val x: FloatArray,
    val y: FloatArray,
    val light: FloatArray,
    val home: Float,
    val loose: Float,
)

@Stable
private class MapMotion(first: Pose) {
    var from = first
        private set

    var to by mutableStateOf(first)
        private set

    val t = Animatable(1f)

    /** The picture now, between [from] and [to]; a node that was not there yet appears in its place. */
    fun now(): Pose {
        val f = t.value
        val a = from
        val b = to
        if (f >= 1f) return b
        fun mix(p: Float, q: Float) = p + (q - p) * f
        val was = IntArray(b.map.nodes.size) { a.map.index[b.map.nodes[it].id] ?: -1 }
        fun all(p: FloatArray, q: FloatArray, none: Float?) =
            FloatArray(q.size) { i -> mix(if (was[i] < 0) none ?: q[i] else p[was[i]], q[i]) }
        return Pose(
            b.map,
            all(a.x, b.x, null),
            all(a.y, b.y, null),
            all(a.light, b.light, 0f),
            mix(a.home, b.home),
            mix(a.loose, b.loose),
        )
    }

    suspend fun go(next: Pose) {
        if (next === to) return
        from = now()
        t.snapTo(0f)
        to = next
        t.animateTo(1f, Motion.spec(MOVE))
    }
}

/** The points of each group around (0, 0), and which of them are ringed: made once per map. */
private class Points(map: MapData) {
    val groups = map.nodes.map(::groupPoints)
    val loose = loosePoints(map.loose)
}

/**
 * [picked] in the middle with [near] around it and the relations' [words] (by id), or everything with [lit] deciding
 * who is bright. [named]: how many names beside the ten largest, while only some are lit. [quiet]: no names (under the
 * phone's raised sheet).
 */
@Composable
internal fun MemoryMapView(
    map: MapData,
    places: Map<String, Offset>,
    frame: MapFrame,
    picked: MapNode?,
    near: List<MapNode>,
    words: Map<String, String>,
    lit: (MapNode) -> Boolean,
    some: Boolean,
    named: Int,
    quiet: Boolean,
    onPick: (String) -> Unit,
) {
    val phone = isPhone()
    val density = LocalDensity.current
    val spots = remember(places, picked, near) { if (picked == null) places else focusPlaces(picked, near) }
    val pose =
        remember(map, spots, lit) {
            Pose(
                map,
                FloatArray(map.nodes.size) { (spots[map.nodes[it].id] ?: places.getValue(map.nodes[it].id)).x },
                FloatArray(map.nodes.size) { (spots[map.nodes[it].id] ?: places.getValue(map.nodes[it].id)).y },
                FloatArray(map.nodes.size) {
                    map.nodes[it].let { n ->
                        if (picked != null) (if (n.id in spots) 1f else 0f) else if (lit(n)) 1f else DIM
                    }
                },
                if (picked == null) 1f else 0f,
                if (picked != null) 0f else if (some) DIM else 1f,
            )
        }
    val motion = remember { MapMotion(pose) }
    LaunchedEffect(pose) { motion.go(pose) }
    val points = remember(motion.to.map) { Points(motion.to.map) }
    var hover by remember { mutableStateOf<String?>(null) }
    val focus = remember(picked, near) { picked?.let { p -> near.map { p.id to it.id } }.orEmpty() }

    val measure = rememberTextMeasurer()
    val large = T.headline.copy(fontWeight = FontWeight.Medium, lineHeight = 18.sp)
    val plain = T.bodySm.copy(fontWeight = FontWeight.Medium, lineHeight = 18.sp)
    val small = T.meta.copy(lineHeight = 15.sp)
    fun width(text: String, style: TextStyle) =
        with(density) { measure.measure(text, style, maxLines = 1).size.width.toDp().value }
    fun nameWidth(n: MapNode, big: Boolean) =
        max(width(n.name, if (big) large else plain), width(subLine(n, null), small))
    val (names, onLines) =
        remember(map, spots, frame, lit, words, quiet) {
            if (quiet) emptyList<MapName>() to emptyList()
            else
                mapNames(map, spots, frame, picked, near, lit, if (some) named else 0, words, ::nameWidth) {
                    width(it, small) + 14f
                }
        }
    val pointed =
        hover
            ?.takeIf { picked == null && !quiet }
            ?.let { map.index[it] }
            ?.let(map.nodes::get)
            ?.takeIf { h -> names.none { it.node.id == h.id } }
            ?.let { n ->
                NameBoard(frame.names)
                    .name(
                        frame.at(places.getValue(n.id)),
                        nameWidth(n, false),
                        33f,
                        nameGap(n.count, frame.k),
                        must = true,
                    )
                    ?.let { MapName(n, it, false) }
            }

    val pick by rememberUpdatedState(onPick)
    val find by rememberUpdatedState { p: Offset ->
        groupAt(
            with(density) { Offset(p.x.toDp().value, p.y.toDp().value) },
            map,
            spots,
            frame,
            if (phone) 24f else 17f,
        ) {
            if (picked != null) it.id != picked.id else lit(it)
        }
    }
    Box(
        Modifier.fillMaxSize()
            .pointerInput(Unit) {
                detectTapGestures { p ->
                    find(p)?.let {
                        hover = null
                        pick(it)
                    }
                }
            }
            .then(
                if (phone) Modifier
                else
                    Modifier.pointerInput(Unit) {
                            awaitPointerEventScope {
                                while (true) {
                                    val e = awaitPointerEvent()
                                    if (e.type == PointerEventType.Move || e.type == PointerEventType.Enter)
                                        hover = find(e.changes.first().position)
                                    else if (e.type == PointerEventType.Exit) hover = null
                                }
                            }
                        }
                        .pointerHoverIcon(if (hover != null) PointerIcon.Hand else PointerIcon.Default)
            )
    ) {
        // the lines and the points are layers of their own: pointing at a group redraws only the lines
        // both in one offscreen layer, so that a name's gap takes out lines and points but not the aurora behind them
        Box(Modifier.fillMaxSize().graphicsLayer(compositingStrategy = CompositingStrategy.Offscreen)) {
            Canvas(Modifier.fillMaxSize().graphicsLayer()) {
                drawLines(motion.now(), focus, hover.takeIf { picked == null }, frame)
            }
            Canvas(Modifier.fillMaxSize().graphicsLayer()) { drawPoints(motion.now(), points, frame) }
            for (w in onLines) key(w.text, w.at) {
                val wide = remember(w, small) { width(w.text, small) }
                Gap(w.at - Offset(wide / 2, 7.5f), wide, 15f)
            }
            for (n in names + listOfNotNull(pointed)) key(n.node.id) {
                Gap(n.at, remember(n, large, plain) { nameWidth(n.node, n.big) }, 33f)
            }
        }
        for (w in onLines) key(w.text, w.at) {
            val shown = entered(MOVE)
            Text(
                w.text,
                style = small.copy(shadow = shadowed),
                color = C.fg2,
                maxLines = 1,
                modifier = Modifier.centredOn(w.at).alpha(shown.value),
            )
        }
        for (n in names) key(n.node.id) {
            Name(n, if (n.big) large else plain, small, pointed != null && covers(pointed, n)) {
                hover = null
                onPick(n.node.id)
            }
        }
        if (pointed != null)
            Name(pointed, plain, small, false) {
                hover = null
                onPick(pointed.node.id)
            }
    }
}

/** True where [a]'s name would lie on [b]'s: [b] steps back while [a] is pointed at. */
private fun covers(a: MapName, b: MapName) =
    kotlin.math.abs(a.at.y - b.at.y) < 34f && a.at.x < b.at.x + 120f && b.at.x < a.at.x + 120f

private fun subLine(n: MapNode, word: String?) =
    grouped(n.count) + (if (n.conflicts > 0) " · conflict" else "") + word?.let { " · $it" }.orEmpty()

/** Lets the lines and points of its layer fade out behind a text at [target], moving and appearing as [Name] does. */
@Composable
private fun Gap(target: Offset, width: Float, height: Float) {
    val at by animateOffsetAsState(target, Motion.spec(MOVE))
    val shown = entered(MOVE)
    Canvas(Modifier.fillMaxSize()) {
        for (step in 8 downTo 1) {
            val d = step.toFloat()
            drawRoundRect(
                Color.Black.copy(alpha = 0.35f * shown.value),
                Offset((at.x - d).dp.toPx(), (at.y - d).dp.toPx()),
                Size((width + 2 * d).dp.toPx(), (height + 2 * d).dp.toPx()),
                CornerRadius((d + 4f).dp.toPx()),
                blendMode = BlendMode.DstOut,
            )
        }
    }
}

/** A name over its count; it goes with its group to its new place. */
@Composable
private fun Name(n: MapName, style: TextStyle, sub: TextStyle, back: Boolean, onClick: () -> Unit) {
    val at by animateOffsetAsState(n.at, Motion.spec(MOVE))
    val shown = entered(MOVE)
    Column(
        Modifier.offset { IntOffset(at.x.dp.roundToPx(), at.y.dp.roundToPx()) }
            .graphicsLayer { alpha = shown.value * if (back) 0.15f else 1f }
            .semantics(mergeDescendants = true) {
                contentDescription = "${n.node.name}, ${plural(n.node.count, "memory", "memories")}"
            }
            .press(onClick = onClick)
    ) {
        Text(n.node.name, style = style.copy(shadow = shadowed), color = C.fg, maxLines = 1)
        Text(
            buildAnnotatedString {
                append(grouped(n.node.count))
                if (n.node.conflicts > 0) {
                    append(" · ")
                    withStyle(SpanStyle(color = C.warn)) { append("conflict") }
                }
                n.word?.let { append(" · $it") }
            },
            style = sub.copy(shadow = shadowed),
            color = C.fg2,
            maxLines = 1,
        )
    }
}

private fun Modifier.centredOn(at: Offset): Modifier = layout { measurable, constraints ->
    val p = measurable.measure(constraints.copy(minWidth = 0, minHeight = 0))
    layout(p.width, p.height) { p.place(at.x.dp.roundToPx() - p.width / 2, at.y.dp.roundToPx() - p.height / 2) }
}

/** One path per tenth of light: thousands of lines are a handful of draws. */
private fun DrawScope.drawLines(pose: Pose, focus: List<Pair<String, String>>, hover: String?, frame: MapFrame) {
    val paths = arrayOfNulls<Path>(LEVELS + 1)
    val far = pose.map.nodes.size.coerceAtMost(MAP_SLOTS.size)
    fun at(i: Int) = frame.at(Offset(pose.x[i], pose.y[i])).let { Offset(it.x.dp.toPx(), it.y.dp.toPx()) }
    fun line(a: Int, b: Int, light: Float, bend: Float) {
        val level = (min(pose.light[a], pose.light[b]) * light * LEVELS).roundToInt()
        if (level == 0) return
        val p = at(a)
        val q = at(b)
        val d = q - p
        val m = (p + q) / 2f
        paths[level] =
            (paths[level] ?: Path()).apply {
                moveTo(p.x, p.y)
                quadraticTo(m.x - d.y * bend, m.y + d.x * bend, q.x, q.y)
            }
    }
    val pointed = hover?.let { pose.map.index[it] }
    if (pose.home > 0f)
        for ((a, b) in pose.map.links) line(
            a,
            b,
            pose.home * (if (a == pointed || b == pointed) 0.7f else if (a < far && b < far) 0.2f else 0.13f),
            0.12f,
        )
    for ((a, b) in focus) line(
        pose.map.index[a] ?: continue,
        pose.map.index[b] ?: continue,
        (1f - pose.home) * 0.34f,
        0f,
    )
    paths.forEachIndexed { i, p ->
        if (p != null) drawPath(p, Color.White.copy(alpha = i / LEVELS.toFloat()), style = Stroke(1.dp.toPx()))
    }
}

private const val LEVELS = 50
private const val SIZES = 4 // of .45 to 1.95
private const val LIGHTS = 6

/**
 * Every point, gathered by size and light so that thousands are some fifty draws: a soft wide copy, then the point.
 * ponytail: gathered anew on each frame of a move (10,000 points take about a millisecond); keep the arrays if a phone
 * lags.
 */
private fun DrawScope.drawPoints(pose: Pose, points: Points, frame: MapFrame) {
    val buckets = Array(SIZES * LIGHTS) { Floats() }
    val px = 1.dp.toPx()
    fun put(m: Mote, x: Float, y: Float, light: Float) {
        val l = (m.alpha * light * LIGHTS).roundToInt()
        if (l > 0)
            buckets[((m.r - 0.45f) / 0.38f).toInt().coerceIn(0, SIZES - 1) * LIGHTS + min(l, LIGHTS) - 1].add(
                (x + m.x * frame.k) * px,
                (y + m.y * frame.k) * px,
            )
    }
    pose.map.nodes.forEachIndexed { i, _ ->
        val light = pose.light[i]
        if (light > 0.01f) {
            val at = frame.at(Offset(pose.x[i], pose.y[i]))
            for (m in points.groups[i]) put(m, at.x, at.y, light)
        }
    }
    if (pose.loose > 0.01f)
        for (m in points.loose) frame.at(Offset(m.x, m.y)).let {
            put(Mote(0f, 0f, m.r, m.alpha), it.x, it.y, pose.loose)
        }
    val paint =
        Paint().apply {
            strokeCap = StrokeCap.Round
            isAntiAlias = true
        }
    drawIntoCanvas { c ->
        buckets.forEachIndexed { i, b ->
            if (b.size == 0) return@forEachIndexed
            val r = 0.45f + 0.38f * (i / LIGHTS + 0.5f)
            val light = (i % LIGHTS + 1) / LIGHTS.toFloat()
            val at = b.toArray()
            for ((wide, share) in listOf(2.6f to 0.16f, 1f to 1f)) {
                paint.color = Color.White.copy(alpha = light * share)
                paint.strokeWidth = 2 * r * wide * px
                c.drawRawPoints(PointMode.Points, at, paint)
            }
        }
    }
    fun ring(x: Float, y: Float, light: Float) =
        drawCircle(Color.White.copy(alpha = light), 6.dp.toPx(), Offset(x * px, y * px), style = Stroke(1.2.dp.toPx()))
    if (pose.loose > 0.01f)
        for (m in points.loose.takeLast(pose.map.looseRecent)) frame.at(Offset(m.x, m.y)).let {
            ring(it.x, it.y, pose.loose)
        }
    pose.map.nodes.forEachIndexed { i, n ->
        val light = pose.light[i]
        if (n.recent == 0 || light < 0.01f) return@forEachIndexed
        val at = frame.at(Offset(pose.x[i], pose.y[i]))
        for (m in points.groups[i].takeLast(n.recent)) // the newest are the last points of a group
        ring(at.x + m.x * frame.k, at.y + m.y * frame.k, light)
    }
}

private class Floats {
    private var all = FloatArray(64)
    var size = 0
        private set

    fun add(x: Float, y: Float) {
        if (size + 2 > all.size) all = all.copyOf(all.size * 2)
        all[size++] = x
        all[size++] = y
    }

    fun toArray() = all.copyOf(size)
}
