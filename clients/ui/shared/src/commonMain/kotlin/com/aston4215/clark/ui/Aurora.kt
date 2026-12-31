package com.aston4215.clark.ui

import androidx.compose.animation.core.animateFloatAsState
import androidx.compose.foundation.Canvas
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableLongStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.produceState
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.runtime.withFrameMillis
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.blur
import androidx.compose.ui.draw.clipToBounds
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.graphics.BlendMode
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.Matrix
import androidx.compose.ui.graphics.Paint
import androidx.compose.ui.graphics.Path
import androidx.compose.ui.graphics.PathMeasure
import androidx.compose.ui.graphics.StrokeCap
import androidx.compose.ui.graphics.VertexMode
import androidx.compose.ui.graphics.Vertices
import androidx.compose.ui.graphics.drawscope.DrawScope
import androidx.compose.ui.graphics.drawscope.Stroke
import androidx.compose.ui.graphics.drawscope.clipRect
import androidx.compose.ui.graphics.drawscope.drawIntoCanvas
import androidx.compose.ui.graphics.drawscope.withTransform
import androidx.compose.ui.graphics.graphicsLayer
import androidx.compose.ui.graphics.lerp
import androidx.compose.ui.graphics.toArgb
import androidx.compose.ui.graphics.vector.PathParser
import androidx.compose.ui.unit.dp
import com.aston4215.clark.ui.res.Res
import kotlin.math.abs
import kotlin.math.ceil
import kotlin.math.floor
import kotlin.math.roundToInt
import kotlin.math.sqrt
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.delay
import kotlinx.coroutines.withContext

/*
 * The approved aurora (canvas boards W-10 and W-20): one tall strip of white strands, 948 wide, one page layer per 852,
 * read from composeResources/files/aurora.txt (written by clients/ui/design/aurora.py from the board, so the app draws
 * the strands the owner approved). The pages sit on it in rail order; [AuroraStrip] is drawn shifted by the page.
 */

const val STRIP_W = 948f
const val LAYER_H = 852f

class Spark(val x: Float, val y: Float, val r: Float, val alpha: Float, val dur: Float = 0f, val delay: Float = 0f)

/**
 * How bright the strip is behind a page: a page whose own points lie on it (the Memory map) turns it down while it is
 * shown.
 */
val stripLight = mutableStateOf(1f)
const val BEHIND_MAP = 0.3f
/** The same behind the Agents' orbs. */
const val BEHIND_ORBS = 0.22f

/** [tint]: the strand is white up to [tintFrom] of its length, then turns to [tint] at the tip. */
class Strand(
    val path: Path,
    val width: Float,
    val alpha: Float,
    top: Float = -1e5f,
    bottom: Float = 1e5f,
    val tint: Color? = null,
    val tintFrom: Float = 0.45f,
) {
    private val samples = crossSections(path)
    private val fades = FloatArray(samples.size / 4) { pageFade(samples[it * 4 + 1], top, bottom) }
    private var edge = 0f
    private var sharp = emptyList<Vertices>()
    private var glow = emptyList<Vertices>()

    /**
     * The strand's meshes (the bloom's copy is wider and brighter) for a 1 px edge of [edge] units; kept for that edge.
     */
    internal fun meshes(edge: Float, bloom: Boolean): List<Vertices> {
        if (edge != this.edge) {
            sharp = strandMesh(samples, width, alpha, edge, fades, tint, tintFrom)
            glow = strandMesh(samples, width + 2.5f, minOf(1f, alpha * 2.4f), edge, fades, tint, tintFrom)
            this.edge = edge
        }
        return if (bloom) glow else sharp
    }
}

/** [amp] scales the keyframes' sway (1: the boards'; 0: the Agent orbs' strands, which stand still with their orbs). */
class Drift(val k: Int, val dur: Float, val delay: Float, val ox: Float, val oy: Float, val amp: Float = 1f) {
    val strands = mutableListOf<Strand>()
    val sparks = mutableListOf<Spark>()
}

class Streak(
    val path: Path,
    val length: Float,
    val dur: Float,
    val delay: Float,
    val alpha: Float,
    val color: Color = Color.White,
) {
    /** Measured once: a frame only cuts the lit dash out of it. */
    internal val measure = PathMeasure().apply { setPath(path, false) }
}

class Piece(val name: String, val top: Float, val bottom: Float) {
    val drifts = mutableListOf<Drift>()
    val streaks = mutableListOf<Streak>()
    var minY = Float.MAX_VALUE
    var maxY = -Float.MAX_VALUE
}

class AuroraModel(val specks: List<Spark>, val pieces: List<Piece>)

/** Parses aurora.txt (format in clients/ui/design/aurora.py). */
fun parseAurora(text: String): AuroraModel {
    val specks = mutableListOf<Spark>()
    val pieces = mutableListOf<Piece>()
    var piece: Piece? = null
    var drift: Drift? = null
    val parser = PathParser()
    fun path(d: String): Path {
        parser.clear()
        return parser.parsePathString(d).toPath()
    }
    for (line in text.lineSequence()) {
        if (line.isEmpty()) continue
        val p = line.split(' ', limit = if (line[0] == 'P') 4 else if (line[0] == 'F') 5 else 8)
        fun f(i: Int) = p[i].toFloat()
        when (p[0]) {
            "X" -> specks += Spark(f(1), f(2), f(3), f(4))
            "W" -> specks += Spark(f(1), f(2), f(3), 1f, f(4), f(5))
            "S" -> piece = Piece(p[1], f(2), f(3)).also { pieces += it }
            "A" ->
                drift =
                    Drift(if (p[1] == "-") -1 else p[1].toInt(), f(2), f(3), f(4), f(5)).also { piece!!.drifts += it }
            "E" -> drift = null
            "P" -> {
                // no page above Home's top (0), none below the last's (its clip runs on): no fade there
                val strand =
                    Strand(
                        path(p[3]),
                        f(1),
                        f(2),
                        if (piece!!.top > 0) piece.top else -1e5f,
                        if (piece.bottom < 50_000) piece.bottom else 1e5f,
                    )
                drift!!.strands += strand
                val b = strand.path.getBounds()
                piece!!.minY = minOf(piece.minY, b.top)
                piece.maxY = maxOf(piece.maxY, b.bottom)
            }
            "D" -> drift!!.sparks += Spark(f(1), f(2), f(3), f(4))
            "T" -> drift!!.sparks += Spark(f(1), f(2), f(3), 1f, f(4), f(5))
            "F" -> {
                val path = path(p[4])
                val m = PathMeasure().apply { setPath(path, false) }
                piece!!.streaks += Streak(path, m.length, f(1), f(2), f(3))
            }
        }
    }
    return AuroraModel(specks, pieces)
}

/*
 * The strands as triangle meshes. A wide anti-aliased Stroke is tessellated again on every frame (about 0.6 s a pass for
 * the 500 strands on Direct3D, 2026-12-20 measurement); a mesh is only sent to the GPU. Cross-sections are taken once at
 * load; the meshes are made at the first frame of a scale (about 0.1 s), so the fading edge is 1 px at any scale.
 * Across the strand: a core of the strand's alpha and a 1 px fade to clear on each side. A strand thinner than 1 px
 * becomes 1 px wide with its alpha scaled down, so it covers what the hairline stroke covered. Ends are cut flat (the
 * strands run off the strip or fade there).
 */
private const val STEP = 6f // strip units between cross-sections: the strands bend over tens of units
private const val MAX_SAMPLES = 16_000 // 4 vertices each: a mesh's indices are shorts

/** x, y and the unit normal every [STEP] units along [path]. */
internal fun crossSections(path: Path): FloatArray {
    val m = PathMeasure().apply { setPath(path, false) }
    val n = maxOf(2, ceil(m.length / STEP).toInt() + 1)
    val out = FloatArray(n * 4)
    for (i in 0 until n) {
        val d = m.length * i / (n - 1)
        val p = m.getPosition(d)
        val t = m.getTangent(d)
        val tl = maxOf(1e-6f, sqrt(t.x * t.x + t.y * t.y))
        out[i * 4] = p.x
        out[i * 4 + 1] = p.y
        out[i * 4 + 2] = -t.y / tl
        out[i * 4 + 3] = t.x / tl
    }
    return out
}

/** Units at a page's edge where its strands are gone (the drift moves them about this far), then the fade in. */
private const val EDGE_CLEAR = 40f
private const val EDGE_FADE = 170f

/** A piece's strands fade out toward its page's edges, so no page shows its neighbour's cut off (owner, 2026-12-21). */
internal fun pageFade(y: Float, top: Float, bottom: Float): Float {
    val d = minOf(y - top, bottom - y) - EDGE_CLEAR
    val f = (d / EDGE_FADE).coerceIn(0f, 1f)
    return f * f * (3 - 2 * f)
}

internal fun strandMesh(
    samples: FloatArray,
    width: Float,
    alpha: Float,
    edge: Float,
    fades: FloatArray = FloatArray(samples.size / 4) { 1f },
    tint: Color? = null,
    tintFrom: Float = 0.45f,
): List<Vertices> {
    val n = samples.size / 4
    val a = if (width < edge) alpha * width / edge else alpha
    val half = maxOf(width, edge) / 2
    val offsets = floatArrayOf(-half - edge / 2, -half + edge / 2, half - edge / 2, half + edge / 2)
    val meshes = mutableListOf<Vertices>()
    var first = 0
    while (first < n - 1) {
        val last = minOf(n - 1, first + MAX_SAMPLES - 1)
        val count = last - first + 1
        val pos = FloatArray(count * 8)
        val colors = IntArray(count * 4)
        for (i in 0 until count) {
            val o = (first + i) * 4
            val f =
                if (tint == null) 0f
                else ((first + i).toFloat() / (n - 1) - tintFrom).coerceIn(0f, 1f - tintFrom) / (1f - tintFrom)
            val base = if (tint == null) Color.White else lerp(Color.White, tint, f)
            val core = base.copy(alpha = a * fades[first + i]).toArgb()
            val clear = base.copy(alpha = 0f).toArgb()
            for (j in 0..3) {
                pos[i * 8 + j * 2] = samples[o] + samples[o + 2] * offsets[j]
                pos[i * 8 + j * 2 + 1] = samples[o + 1] + samples[o + 3] * offsets[j]
            }
            colors[i * 4] = clear
            colors[i * 4 + 1] = core
            colors[i * 4 + 2] = core
            colors[i * 4 + 3] = clear
        }
        val idx = ShortArray((count - 1) * 18)
        var w = 0
        for (i in 0 until count - 1) for (band in 0..2) {
            val a0 = (i * 4 + band).toShort()
            val a1 = (a0 + 1).toShort()
            val b0 = (a0 + 4).toShort()
            val b1 = (a0 + 5).toShort()
            idx[w++] = a0
            idx[w++] = a1
            idx[w++] = b0
            idx[w++] = a1
            idx[w++] = b1
            idx[w++] = b0
        }
        meshes += Vertices(VertexMode.Triangles, pos, FloatArray(pos.size), colors, idx)
        first = last
    }
    return meshes
}

private val meshPaint by lazy { Paint().apply { color = Color.White } }

/** CSS ease-in-out, cubic-bezier(.42, 0, .58, 1). */
internal fun easeInOut(x: Float): Float = bezier(0.42f, 0f, 0.58f, 1f, x)

internal fun bezier(x1: Float, y1: Float, x2: Float, y2: Float, x: Float): Float {
    if (x <= 0f) return 0f
    if (x >= 1f) return 1f
    var t = x
    repeat(8) { // Newton on x(t)
        val cx = 3 * x1
        val bx = 3 * (x2 - x1) - cx
        val ax = 1 - cx - bx
        val xt = ((ax * t + bx) * t + cx) * t - x
        val dx = (3 * ax * t + 2 * bx) * t + cx
        if (abs(dx) < 1e-6f) return@repeat
        t = (t - xt / dx).coerceIn(0f, 1f)
    }
    val cy = 3 * y1
    val by = 3 * (y2 - y1) - cy
    val ay = 1 - cy - by
    return ((ay * t + by) * t + cy) * t
}

/** rotate(deg) scale(sx, sy) translate(tx, ty) of the boards' keyframes aurK0..3, at 0 %, 50 %, 100 %. */
private val KEYS =
    arrayOf(
        arrayOf(
            floatArrayOf(-2.5f, 1f, .94f, 0f, 0f),
            floatArrayOf(1.5f, 1.04f, 1.06f, 12f, -8f),
            floatArrayOf(3.5f, .97f, 1.02f, -8f, 5f),
        ),
        arrayOf(
            floatArrayOf(3f, 1.03f, 1.05f, -10f, 6f),
            floatArrayOf(-1f, .96f, .98f, 0f, 0f),
            floatArrayOf(-3.5f, 1.02f, 1.07f, 8f, -4f),
        ),
        arrayOf(
            floatArrayOf(0f, .95f, 1.08f, 6f, 0f),
            floatArrayOf(-2f, 1.05f, .95f, -14f, 10f),
            floatArrayOf(2f, 1f, 1.03f, 0f, 0f),
        ),
        arrayOf(
            floatArrayOf(-4f, 1f, 1f, 0f, -10f),
            floatArrayOf(.5f, 1.06f, 1.02f, 0f, 0f),
            floatArrayOf(2.5f, .98f, 1.05f, 10f, 8f),
        ),
    )

/** A drift's transform at [t] seconds: alternate iterations, ease-in-out per keyframe segment, about its origin. */
internal fun driftMatrix(d: Drift, t: Float): Matrix {
    val m = Matrix()
    if (d.k < 0) return m
    val cycles = (t - d.delay) / d.dur
    val n = floor(cycles)
    var f = cycles - n
    if (n.toInt() % 2 != 0) f = 1f - f
    val (a, b, u) =
        if (f < 0.5f) Triple(KEYS[d.k][0], KEYS[d.k][1], f * 2) else Triple(KEYS[d.k][1], KEYS[d.k][2], (f - 0.5f) * 2)
    val e = easeInOut(u)
    fun lerp(i: Int) = a[i] + (b[i] - a[i]) * e
    fun sway(i: Int) = 1f + (lerp(i) - 1f) * d.amp
    m.translate(d.ox, d.oy)
    m.rotateZ(lerp(0) * d.amp)
    m.scale(sway(1), sway(2))
    m.translate(lerp(3) * d.amp, lerp(4) * d.amp)
    m.translate(-d.ox, -d.oy)
    return m
}

/** aurTwinkle: opacity .25 -> 1 -> .25 over [Spark.dur], ease-in-out. */
internal fun twinkle(s: Spark, t: Float): Float {
    if (s.dur <= 0f) return s.alpha
    val c = (t - s.delay) / s.dur
    val f = c - floor(c)
    return 0.25f + 0.75f * easeInOut(if (f < 0.5f) f * 2 else (1 - f) * 2)
}

/** Parsed once for the process and shared by every screen that draws it (meshes of the pieces drawn: up to ~40 MB). */
private var loaded: AuroraModel? = null

@Composable
fun rememberAurora(): AuroraModel? =
    produceState(loaded) {
            if (value == null)
                value =
                    withContext(Dispatchers.Default) {
                        loaded ?: parseAurora(Res.readBytes("files/aurora.txt").decodeToString()).also { loaded = it }
                    }
        }
        .value

/** The drift moves a few units over many seconds: 30 frames a second look the same as 60 or 120 at half the cost. */
private const val FRAME_MS = 33L

/**
 * Seconds the strip has moved, ticking while the window is in view ([inView]) at 30 frames a second; held where it is
 * under [still] (the emergency stop, board W-83).
 */
@Composable
fun rememberClock(still: Boolean = false): () -> Float {
    var ms by remember { mutableLongStateOf(0L) }
    val ticking = !still && inView()
    LaunchedEffect(ticking) {
        if (!ticking) return@LaunchedEffect
        val start = withFrameMillis { it } - ms
        // a frame, then a sleep: asking for every vsync would keep the window drawing at 60-144 Hz for a 30 Hz drift
        while (true) {
            withFrameMillis { ms = it - start } // set in the frame: set after it, the change would take a second one
            delay(FRAME_MS)
        }
    }
    return { ms / 1000f }
}

/**
 * The strip, scaled to cover the box and shifted up by [offset] layers (0 = Home, 1 = Agents, ...; fractions while
 * moving). Only the pieces in view are drawn and animated. Bloom: a blurred, brighter copy under the sharp strands
 * (ponytail: the board's feComponentTransfer alpha boost is approximated by a denser copy).
 */
@Composable
fun AuroraStrip(model: AuroraModel, offset: () -> Float, modifier: Modifier = Modifier, still: Boolean = false) {
    val clock = rememberClock(still)
    val light by animateFloatAsState(stripLight.value, Motion.spec(Motion.PANEL))
    Box(modifier.fillMaxSize().clipToBounds().graphicsLayer { alpha = light }) {
        Canvas(Modifier.fillMaxSize().blur(7.dp)) { drawStrip(model, offset(), clock(), glow = true) }
        Canvas(Modifier.fillMaxSize()) { drawStrip(model, offset(), clock(), glow = false) }
    }
}

/** 1 px in strip units at [scale], a quarter step per scale. */
private fun pixel(scale: Float) = 4f / maxOf(1f, (scale * 4).roundToInt().toFloat())

private fun DrawScope.drawStrip(model: AuroraModel, offset: Float, t: Float, glow: Boolean) {
    val s = maxOf(size.width / STRIP_W, size.height / LAYER_H)
    val edge = pixel(s)
    val top = offset * LAYER_H // strip coordinates at the top of the view
    val bottom = top + size.height / s
    withTransform({
        scale(s, s, Offset.Zero)
        translate(0f, -top)
    }) {
        if (!glow) {
            for (k in model.specks) if (k.y in top..bottom)
                drawCircle(Color.White.copy(alpha = twinkle(k, t)), k.r, Offset(k.x, k.y))
        }
        for (piece in model.pieces) {
            if (piece.maxY + 60 < top || piece.minY - 60 > bottom) continue
            if (piece.top >= 0 && (piece.bottom < top || piece.top > bottom)) continue
            val clipTop = if (piece.top >= 0) piece.top else -1e5f
            val clipBottom = if (piece.top >= 0) piece.bottom else 1e5f
            clipRect(-200f, clipTop, STRIP_W + 200f, clipBottom) { drawPiece(piece, t, edge, glow) }
        }
    }
}

internal fun DrawScope.drawPiece(piece: Piece, t: Float, edge: Float, glow: Boolean) {
    for (d in piece.drifts) {
        val m = driftMatrix(d, t)
        withTransform({ transform(m) }) {
            drawIntoCanvas { c ->
                for (st in d.strands) for (v in st.meshes(edge, glow)) c.drawVertices(v, BlendMode.Modulate, meshPaint)
            }
            if (!glow) for (k in d.sparks) drawCircle(Color.White.copy(alpha = twinkle(k, t)), k.r, Offset(k.x, k.y))
        }
    }
    if (!glow) for (st in piece.streaks) streak(st, t)
}

/**
 * One piece in a page's own 948 x 852 units, scaled to fit the box, anchored top-left (bloom copy under sharp); the
 * Agent orbs' strands.
 */
@Composable
fun PieceCanvas(piece: Piece, still: Boolean = false, bloom: Boolean = true) {
    val clock = rememberClock(still)
    Box(Modifier.fillMaxSize().clipToBounds()) {
        for (glow in if (bloom) listOf(true, false) else listOf(false)) Canvas(
            Modifier.fillMaxSize().let { if (glow) it.blur(7.dp) else it }
        ) {
            val s = minOf(size.width / STRIP_W, size.height / LAYER_H)
            withTransform({ scale(s, s, Offset.Zero) }) { drawPiece(piece, clock(), pixel(s), glow) }
        }
    }
}

private val seg = Path()

/**
 * aurFlow: a 90-in-1000 dash running the strand's length once per [Streak.dur] (dash 90, gap 1000, offset 1090 -> 0).
 */
private fun DrawScope.streak(st: Streak, t: Float) {
    val c = (t - st.delay) / st.dur
    val f = c - floor(c)
    val unit = st.length / 1000f
    for (k in 0..1) {
        val a = (1090f * f - 1090f * (1 - k)).coerceAtLeast(0f)
        val b = (1090f * f - 1090f * (1 - k) + 90f).coerceAtMost(1000f)
        if (b <= a) continue
        seg.reset()
        if (st.measure.getSegment(a * unit, b * unit, seg, true)) {
            drawPath(seg, st.color.copy(alpha = st.alpha), style = Stroke(1.6f, cap = StrokeCap.Round))
        }
    }
}
