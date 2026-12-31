package com.aston4215.clark.ui

import androidx.compose.foundation.Canvas
import androidx.compose.foundation.layout.size
import androidx.compose.runtime.Composable
import androidx.compose.runtime.derivedStateOf
import androidx.compose.runtime.getValue
import androidx.compose.runtime.produceState
import androidx.compose.runtime.remember
import androidx.compose.ui.Modifier
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.graphics.BlendMode
import androidx.compose.ui.graphics.Brush
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.Paint
import androidx.compose.ui.graphics.VertexMode
import androidx.compose.ui.graphics.Vertices
import androidx.compose.ui.graphics.drawscope.DrawScope
import androidx.compose.ui.graphics.drawscope.drawIntoCanvas
import androidx.compose.ui.unit.Dp
import kotlin.math.PI
import kotlin.math.cos
import kotlin.math.exp
import kotlin.math.floor
import kotlin.math.max
import kotlin.math.min
import kotlin.math.sin
import kotlin.math.sqrt
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext

// The Agent orb (board W-20e, D-FQ): a web of nodes and edges around a smaller web. The geometry is built once per
// size class from a fixed seed, so every orb is the same orb; a frame only turns and lights it. The numbers are the
// approved mockup's.

/**
 * What a state does to the web. [spin]: turn, radians a second; [sway]: it rocks about one side instead; [light]:
 * brightness; [edge]: the edges' share of it; [run]: light along the edges and a lit core; [call]: amber about one hub,
 * which keeps calling; [tear]: torn open there, in red; [still]: drawn once.
 */
internal enum class OrbState(
    val spin: Float = 0f,
    val sway: Float = 0f,
    val light: Float = 1f,
    val edge: Float = 1f,
    val run: Boolean = false,
    val call: Boolean = false,
    val tear: Boolean = false,
    val still: Boolean = false,
    val tint: Color = Color.White,
) {
    Running(spin = .24f, light = 1.3f, run = true),
    NeedsYou(sway = .22f, call = true, tint = Color(1f, .698f, .141f)),
    Idle(spin = .07f, light = .8f),
    Off(light = .42f, edge = 0f, still = true),
    Problem(sway = .1f, light = .85f, tear = true, tint = Color(1f, .271f, .227f)),
}

/** The board has five looks: what waits, is queued, is limited or has no model does no work now (Idle). */
internal fun orbState(state: String?, problem: Boolean): OrbState =
    when {
        state == "off" -> OrbState.Off
        problem -> OrbState.Problem
        state == "needs_you" -> OrbState.NeedsYou
        state == "running" -> OrbState.Running
        else -> OrbState.Idle
    }

/** 0 the finest (the largest orbs) to 4, by the orb's size in dp. */
internal fun orbDetail(dp: Float): Int =
    when {
        dp > 190 -> 0
        dp > 130 -> 1
        dp > 60 -> 2
        dp > 26 -> 3
        else -> 4
    }

private class P3(val x: Float, val y: Float, val z: Float) {
    operator fun plus(o: P3) = P3(x + o.x, y + o.y, z + o.z)

    operator fun times(k: Float) = P3(x * k, y * k, z * k)

    fun d2(o: P3): Float {
        val a = x - o.x
        val b = y - o.y
        val c = z - o.z
        return a * a + b * b + c * c
    }
}

/** The engine's own generator (mulberry32): the same seed gives the board's web. */
private class Rng(private var s: Int) {
    fun next(): Float {
        s += 0x6D2B79F5
        var t = (s xor (s ushr 15)) * (1 or s)
        t = (t + (t xor (t ushr 7)) * (61 or t)) xor t
        return ((t xor (t ushr 14)).toUInt().toDouble() / 4294967296.0).toFloat()
    }

    fun onSphere(): P3 {
        val z = 2 * next() - 1
        val a = 6.28318f * next()
        val r = sqrt(1 - z * z)
        return P3(r * cos(a), r * sin(a), z)
    }
}

/**
 * One size class: its points, its edges ([ends]: two point indices each; [edge]: width, alpha at each end, phase,
 * speed), its dots.
 */
internal class OrbWeb(val detail: Int) {
    val x: FloatArray
    val y: FloatArray
    val z: FloatArray
    val ends: IntArray
    val edge: FloatArray // 5 a line
    val dots: IntArray
    val dot: FloatArray // radius, alpha, phase a dot
    val hubs: IntArray

    init {
        val r = Rng(11)
        val points = ArrayList<P3>()
        val a = ArrayList<Int>()
        val e = ArrayList<Float>()
        val d = ArrayList<Int>()
        val df = ArrayList<Float>()
        fun line(i: Int, j: Int, w: Float, from: Float, to: Float, phase: Float = 0f, speed: Float = 0f) {
            a += i
            a += j
            e += listOf(w, from, to, phase, speed)
        }
        fun dot(i: Int, radius: Float, alpha: Float) {
            d += i
            df += listOf(radius, alpha, r.next())
        }

        fun scatter(
            n: Int,
            weight: ((P3) -> Float)? = null,
        ): List<P3> { // best of ten: even spacing, closer where the weight is high
            val pts = ArrayList<P3>(n)
            while (pts.size < n) {
                var best: P3? = null
                var top = -1f
                repeat(10) {
                    val p = r.onSphere()
                    val w = weight?.invoke(p) ?: 1f
                    var near = 9f
                    var i = 0
                    while (i < pts.size && near * w > top) {
                        near = min(near, p.d2(pts[i]))
                        i++
                    }
                    if (near * w > top) {
                        top = near * w
                        best = p
                    }
                }
                pts += best!!
            }
            return pts
        }
        fun relax(start: List<P3>): List<P3> { // pushes the points of a small orb apart until they sit evenly
            var pts = start
            repeat(60) {
                pts = pts.mapIndexed { i, p ->
                    var f = P3(0f, 0f, 0f)
                    pts.forEachIndexed { j, q ->
                        if (i != j) {
                            val k = p.d2(q)
                            f += (p + q * -1f) * (1f / (k * sqrt(k)))
                        }
                    }
                    val m = p + f * (.35f / pts.size)
                    m * (1f / sqrt(m.d2(P3(0f, 0f, 0f))))
                }
            }
            return pts
        }
        fun web(
            pts: List<P3>,
            r2: Float,
        ): List<Pair<Int, Int>> { // joins two nodes when no third lies in the ball between them
            val out = LinkedHashSet<Pair<Int, Int>>()
            val reach = 220f / pts.size * r2
            pts.forEachIndexed { i, p ->
                val near = pts.indices.filter { it != i && p.d2(pts[it]) < reach }.sortedBy { p.d2(pts[it]) }.take(14)
                for (j in near) {
                    val dist = p.d2(pts[j])
                    val m = (p + pts[j]) * .5f
                    if (near.all { it == j || pts[it].d2(m) >= dist / 4 }) out += min(i, j) to max(i, j)
                }
            }
            return out.toList()
        }

        val fine = detail < 2
        val n = intArrayOf(820, 150, 72, 32, 12)[detail]
        val hubCount = intArrayOf(26, 11, 7, 4, 2)[detail]
        val spots = scatter(4)
        val dense = { p: P3 ->
            var w = .62f
            for (s in spots) w += (if (detail > 0) .5f else 1.1f) * exp(-p.d2(s) / .24f)
            w * w
        }
        var skin = scatter(n, if (fine) dense else null)
        if (!fine) skin = relax(skin)
        val size = FloatArray(n) { if (fine && r.next() < .26f) .5f else .15f }
        val hub = scatter(hubCount).map { h -> skin.indices.minBy { skin[it].d2(h) } }
        for (h in hub) size[h] = 1f
        if (fine) skin = skin.mapIndexed { i, p -> p * (if (size[i] == 1f) 1f else .965f + .035f * r.next()) }
        points += skin
        for ((i, j) in web(skin, 1f)) {
            val w = floatArrayOf(.75f, .75f, .7f, .8f, .85f)[detail]
            line(
                i,
                j,
                w,
                if (detail > 2) .75f else .3f + .38f * size[i],
                if (detail > 2) .75f else .3f + .38f * size[j],
                r.next(),
                if (detail < 3 && r.next() < .1f) .2f else 0f,
            )
        }
        if (fine) {
            val inner = scatter(if (detail > 0) 24 else 120).map { it * (.42f + .16f * r.next()) }
            points += inner
            for ((i, j) in web(inner, .25f)) line(
                n + i,
                n + j,
                .6f,
                .3f,
                .3f,
                r.next(),
                if (r.next() < .1f) .2f else 0f,
            )
            inner.indices.forEach { dot(n + it, .7f + .8f * r.next() * r.next(), .8f) }
            for (h in hub) { // a hub throws long threads over the skin and ties the inner web to it
                for (q in skin.indices.sortedBy { skin[it].d2(skin[h]) }.subList(5, if (detail > 0) 9 else 19)) line(
                    h,
                    q,
                    .5f,
                    .42f,
                    .06f,
                )
                for (q in inner.indices.sortedBy { inner[it].d2(skin[h]) }.take(if (detail > 0) 2 else 3)) line(
                    n + q,
                    h,
                    .5f,
                    .16f,
                    .46f,
                    r.next(),
                    .16f,
                )
            }
        }
        val radii =
            arrayOf(
                floatArrayOf(.8f, 1.35f, 2.9f),
                floatArrayOf(.8f, 1.3f, 2.4f),
                floatArrayOf(.9f, .9f, 2f),
                floatArrayOf(1.05f, 1f, 1.8f),
                floatArrayOf(1.1f, 1f, 1.6f),
            )[detail]
        skin.indices.forEach {
            dot(
                it,
                radii[
                    when (size[it]) {
                        1f -> 2
                        .5f -> 1
                        else -> 0
                    }],
                .55f + .45f * size[it],
            )
        }

        x = FloatArray(points.size) { points[it].x }
        y = FloatArray(points.size) { points[it].y }
        z = FloatArray(points.size) { points[it].z }
        ends = a.toIntArray()
        edge = e.toFloatArray()
        dots = d.toIntArray()
        dot = df.toFloatArray()
        hubs = hub.toIntArray()
    }

    companion object {
        private val made = arrayOfNulls<OrbWeb>(5)

        /** Built once for the process, off the UI thread (the finest takes some tens of milliseconds). */
        fun of(detail: Int): OrbWeb = made[detail] ?: OrbWeb(detail).also { made[detail] = it }
    }
}

private fun smooth(a: Float, b: Float, v: Float): Float {
    val t = ((v - a) / (b - a)).coerceIn(0f, 1f)
    return t * t * (3 - 2 * t)
}

private fun mix(a: Float, b: Float, t: Float) = a + (b - a) * t

private fun fract(v: Float) = v - floor(v)

/**
 * Grows one triangle list, cut into meshes before a 16-bit index runs out. Kept from frame to frame it makes no new
 * arrays: Clark's orb would else leave 2 MB behind at every one of its 30 frames a second.
 */
internal class OrbMesh {
    private var pos = FloatArray(4096)
    private var col = IntArray(2048)
    private var idx = ShortArray(8192)
    private var v = 0
    private var k = 0
    private var out = ArrayList<Vertices>()
    private var old = emptyList<Vertices>()
    private var perPoint = Array(7) { FloatArray(0) }

    /** Begins a frame that may write into the arrays of [old], a frame that is no longer drawn. */
    fun begin(old: List<Vertices>) {
        this.old = old
        out = ArrayList(2)
        v = 0
        k = 0
    }

    fun end(): List<Vertices> {
        flush()
        old = emptyList()
        return out
    }

    /** Seven numbers for each of [n] points; what the last frame left is still in them. */
    fun scratch(n: Int): Array<FloatArray> {
        if (perPoint[0].size < n) perPoint = Array(7) { FloatArray(n) }
        return perPoint
    }

    /** Room for a shape of [n] vertices; its first vertex's index. */
    fun shape(n: Int): Int {
        if (v + n > 32_000) flush()
        if ((v + n) * 2 > pos.size) {
            pos = pos.copyOf(pos.size * 2)
            col = col.copyOf(col.size * 2)
        }
        return v
    }

    fun vertex(x: Float, y: Float, argb: Int) {
        pos[v * 2] = x
        pos[v * 2 + 1] = y
        col[v++] = argb
    }

    fun triangle(a: Int, b: Int, c: Int) {
        if (k + 3 > idx.size) idx = idx.copyOf(idx.size * 2)
        idx[k++] = a.toShort()
        idx[k++] = b.toShort()
        idx[k++] = c.toShort()
    }

    private fun flush() {
        if (k > 0) {
            val was =
                old.getOrNull(out.size)?.takeIf { it.colors.size in v..v * 5 / 4 && it.indices.size in k..k * 5 / 4 }
            val m =
                was
                    ?: (v + v / 8).let {
                        Vertices(
                            VertexMode.Triangles,
                            FloatArray(it * 2),
                            FloatArray(it * 2),
                            IntArray(it),
                            ShortArray(k + k / 8),
                        )
                    }
            pos.copyInto(m.positions, 0, 0, v * 2)
            col.copyInto(m.colors, 0, 0, v)
            idx.copyInto(m.indices, 0, 0, k)
            m.indices.fill(0, k) // the spare triangles have no area
            out += m
        }
        v = 0
        k = 0
    }
}

/**
 * The web in [state] at [t] seconds, [px] wide, as meshes from (0, 0) to ([px], [px]). [dpr]: pixels in a dp. [mesh]
 * and [old] are for a caller that draws frame after frame (see [OrbMesh.begin]).
 */
internal fun orbFrame(
    web: OrbWeb,
    state: OrbState,
    t: Float,
    px: Float,
    dpr: Float,
    mesh: OrbMesh = OrbMesh(),
    old: List<Vertices> = emptyList(),
): List<Vertices> {
    mesh.begin(old)
    val turn = .5f + state.spin * t + state.sway * sin(t * .5f)
    val tilt = .34f + if (state.spin > 0) .1f * sin(t * .11f) else 0f
    val ct = cos(turn)
    val st = sin(turn)
    val cx = cos(tilt)
    val sx = sin(tilt)
    val half = px / 2
    val reach = if (web.detail > 2) 4f else 1.15f
    val called = state.call || state.tear
    val f = web.focus()
    val n = web.x.size
    val s = mesh.scratch(n)
    val sxs = s[0]
    val sys = s[1]
    val zs = s[2]
    val ks = s[3]
    val near = s[4]
    val lit = s[5]
    val stain = s[6]
    near.fill(0f)
    lit.fill(0f)
    stain.fill(0f)
    val wave = fract(t * .42f)
    for (i in 0 until n) {
        val ox = web.x[i]
        val oy = web.y[i]
        val oz = web.z[i]
        val r = sqrt(ox * ox + oy * oy + oz * oz)
        // a slow swell, the same for every edge at a node, that keeps the orb round
        var x = ox + .05f * sin(oy * 3.1f + t * .50f)
        var y = oy + .05f * sin(oz * 2.7f + t * .43f + 1f)
        var z = oz + .05f * sin(ox * 3.3f + t * .37f + 2f)
        val k0 = r / sqrt(x * x + y * y + z * z)
        x *= k0
        y *= k0
        z *= k0
        if (called) {
            val d =
                sqrt(
                    (ox - web.x[f]).let { it * it } + (oy - web.y[f]).let { it * it } + (oz - web.z[f]).let { it * it }
                )
            near[i] = d
            stain[i] = 1f - smooth(.3f, 1f, d / reach)
            if (state.call) {
                val w = (d - wave * 2.1f) / .13f
                lit[i] = exp(-w * w) * (1 - wave)
            }
            if (state.tear) {
                val q = (1f - smooth(.25f, .85f, d)) * .22f
                val a = x
                val b = y
                val c = z
                x += q * sin(b * 23f + t * .7f)
                y += q * sin(c * 19f + t * .6f)
                z += q * sin(a * 21f + t * .8f)
            }
        }
        val x1 = ct * x + st * z
        val z1 = ct * z - st * x
        val y2 = cx * y - sx * z1
        val z2 = sx * y + cx * z1
        val px3 = .949f * x1 - .315f * y2
        val py3 = .315f * x1 + .949f * y2
        val k = 3.2f / (3.2f - z2)
        sxs[i] = half + px3 * k * .80f * half
        sys[i] = half - py3 * k * .80f * half
        zs[i] = z2
        ks[i] = k
    }
    fun depth(z: Float) = mix(.07f, 1f, smooth(-1f, .8f, z))
    fun argb(alpha: Float, tint: Float): Int {
        val a = (alpha.coerceIn(0f, 1f) * 255).toInt()
        val c = state.tint
        fun ch(v: Float) = ((1 + (v - 1) * tint.coerceIn(0f, 1f)) * 255).toInt()
        return (a shl 24) or (ch(c.red) shl 16) or (ch(c.green) shl 8) or ch(c.blue)
    }
    /** A soft-edged strip from A to B: its middle line lit, its rims clear. */
    fun strip(ax: Float, ay: Float, bx: Float, by: Float, wa: Float, wb: Float, ca: Int, cb: Int) {
        val dx = bx - ax
        val dy = by - ay
        val l = sqrt(dx * dx + dy * dy)
        if (l < 1e-3f) return
        val nx = -dy / l
        val ny = dx / l
        val ha = max(wa, 1f) / 2 + .5f
        val hb = max(wb, 1f) / 2 + .5f
        val v = mesh.shape(6)
        mesh.vertex(ax + nx * ha, ay + ny * ha, ca and 0xFFFFFF)
        mesh.vertex(ax, ay, ca)
        mesh.vertex(ax - nx * ha, ay - ny * ha, ca and 0xFFFFFF)
        mesh.vertex(bx + nx * hb, by + ny * hb, cb and 0xFFFFFF)
        mesh.vertex(bx, by, cb)
        mesh.vertex(bx - nx * hb, by - ny * hb, cb and 0xFFFFFF)
        mesh.triangle(v, v + 1, v + 3)
        mesh.triangle(v + 1, v + 4, v + 3)
        mesh.triangle(v + 1, v + 2, v + 4)
        mesh.triangle(v + 2, v + 5, v + 4)
    }
    if (state.edge > 0f)
        for (e in 0 until web.ends.size / 2) {
            val a = web.ends[e * 2]
            val b = web.ends[e * 2 + 1]
            val o = e * 5
            val h = fract(web.edge[o + 3] * 61.7f)
            var cut = 1f
            if (state.tear) {
                val mx = (web.x[a] + web.x[b]) / 2 - web.x[f]
                val my = (web.y[a] + web.y[b]) / 2 - web.y[f]
                val mz = (web.z[a] + web.z[b]) / 2 - web.z[f]
                val m = sqrt(mx * mx + my * my + mz * mz) / if (reach > 2f) 1.7f else 1f
                cut = if (m < .5f) (if (h < .7f) 0f else .42f) else if (m < .78f && h < .55f) .4f else 1f
            }
            if (cut == 0f) continue
            fun alpha(i: Int, base: Float) =
                min(1f, base * depth(zs[i]) * state.light * state.edge * (1 + 2 * lit[i]) + .5f * lit[i] * depth(zs[i]))
            fun width(i: Int) = web.edge[o] * mix(.65f, 1.2f, smooth(-1f, 1f, zs[i])) * dpr * (1 + .5f * lit[i])
            val aa = alpha(a, web.edge[o + 1])
            val ab = alpha(b, web.edge[o + 2])
            val wa = width(a)
            val wb = width(b)
            val tb = mix(stain[a] + lit[a], stain[b] + lit[b], cut)
            fun atX(s: Float) = sxs[a] + (sxs[b] - sxs[a]) * s
            fun atY(s: Float) = sys[a] + (sys[b] - sys[a]) * s
            strip(
                sxs[a],
                sys[a],
                atX(cut),
                atY(cut),
                wa,
                mix(wa, wb, cut),
                argb(aa * min(wa, 1f), stain[a] + lit[a]),
                argb(mix(aa, ab, cut) * min(wb, 1f), tb),
            )
            // light that runs along the edge: a head with a tail of .28 behind it
            val goes = if (state.run) h < .42f else web.edge[o + 4] > 0f && !called && state.light > .45f
            if (!goes) continue
            val head = fract(t * (if (state.run) .42f else web.edge[o + 4]) + web.edge[o + 3]) * 1.3f
            val from = max(0f, head - .28f)
            val to = min(1f, head)
            if (from >= to) continue
            val power = 1.8f * if (state.run) 2.2f else .8f
            fun glow(s: Float) =
                argb(mix(aa, ab, s) * power * smooth(-.28f, 0f, s - head) * min(mix(wa, wb, s), 1f), 0f)
            strip(atX(from), atY(from), atX(to), atY(to), mix(wa, wb, from), mix(wa, wb, to), glow(from), glow(to))
        }
    for (d in web.dots.indices) {
        val i = web.dots[d]
        val o = d * 3
        val me = if (state.call) 1f - smooth(0f, .05f, near[i]) else 0f
        val r = web.dot[o] * ks[i] * mix(.45f, 1.1f, smooth(-1f, 1f, zs[i])) * dpr * (1 + .9f * me + .5f * lit[i])
        val beat = if (state.edge > 0f) .85f + .15f * sin(t * 1.1f + web.dot[o + 2] * 6.283f) else 1f
        val al = min(1f, web.dot[o + 1] * depth(zs[i]) * (state.light + lit[i]) + me) * beat
        val tint = stain[i] + lit[i]
        // a disk, then its glow out to two and a half radii
        val c = argb(al, tint)
        val rim = argb(al * .15f, tint)
        val clear = c and 0xFFFFFF
        val v = mesh.shape(13)
        mesh.vertex(sxs[i], sys[i], c)
        for (q in 0 until 6) mesh.vertex(sxs[i] + HEX[q * 2] * (r + .5f), sys[i] + HEX[q * 2 + 1] * (r + .5f), rim)
        for (q in 0 until 6) mesh.vertex(
            sxs[i] + HEX[q * 2] * (r * 2.5f + .5f),
            sys[i] + HEX[q * 2 + 1] * (r * 2.5f + .5f),
            clear,
        )
        for (q in 0 until 6) {
            val u = (q + 1) % 6
            mesh.triangle(v, v + 1 + q, v + 1 + u)
            mesh.triangle(v + 1 + q, v + 7 + q, v + 1 + u)
            mesh.triangle(v + 1 + u, v + 7 + q, v + 7 + u)
        }
    }
    return mesh.end()
}

private val HEX =
    FloatArray(12) {
        val a = it / 2 * PI.toFloat() / 3
        if (it % 2 == 0) cos(a) else sin(a)
    }

/** The hub that faces the viewer at the start, a little up and right: where a call or a tear shows. */
private fun OrbWeb.focus(): Int {
    val c = cos(.5f)
    val n = sin(.5f)
    val cx = cos(.34f)
    val sx = sin(.34f)
    return hubs.maxBy { h ->
        val a = c * x[h] + n * z[h]
        val d = c * z[h] - n * x[h]
        val b = cx * y[h] - sx * d
        val w = sx * y[h] + cx * d
        .25f * (.949f * a - .315f * b) + .2f * (.315f * a + .949f * b) + .95f * w
    }
}

private val paint by lazy { Paint().apply { color = Color.White } }

/** Orbs of one size and state are the same picture: the last frame of each is kept and drawn again. UI thread only. */
private object Frames {
    private class Kept(val tick: Int, val meshes: List<Vertices>)

    private val last = HashMap<String, Kept>()
    private val mesh = OrbMesh()

    fun get(web: OrbWeb, state: OrbState, tick: Int, rate: Float, px: Float, dpr: Float): List<Vertices> {
        val key = "${web.detail}/$state/$px/$dpr"
        val kept = last[key]
        if (kept?.tick == tick) return kept.meshes
        // drawVertices copies what it is given, so the frame before may be written over
        return orbFrame(web, state, 4f + tick / rate, px, dpr, mesh, kept?.meshes.orEmpty()).also {
            if (last.size > 40) last.clear()
            last[key] = Kept(tick, it)
        }
    }
}

/**
 * One Agent's orb. [clock]: the page's one clock (`rememberClock`), so equal orbs share a frame. Large orbs move at 30
 * frames a second, small ones, which move under a pixel a frame, at 15 and 10. [mini]: a small orb with a large one's
 * web in strokes half as wide, on a plain ground: no dark body, which would show as a disc there.
 */
@Composable
internal fun Orb(state: OrbState, size: Dp, clock: () -> Float, modifier: Modifier = Modifier, mini: Boolean = false) {
    val detail = if (mini) 1 else orbDetail(size.value)
    val web by produceState<OrbWeb?>(null, detail) { value = withContext(Dispatchers.Default) { OrbWeb.of(detail) } }
    val rate =
        when {
            mini || detail == 2 -> 15f
            detail < 2 -> 30f
            else -> 10f
        }
    val tick by remember(state, rate, clock) { derivedStateOf { if (state.still) 0 else (clock() * rate).toInt() } }
    Canvas(modifier.size(size)) { web?.let { orb(it, state, tick, rate, mini) } }
}

/** The orb of a talk: still while Clark listens, moving while he speaks (the watch's talk screens). */
@Composable
fun TalkOrb(speaking: Boolean, size: Dp, modifier: Modifier = Modifier) =
    Orb(if (speaking) OrbState.Running else OrbState.Idle, size, rememberClock(still = !speaking), modifier)

private fun DrawScope.orb(web: OrbWeb, state: OrbState, tick: Int, rate: Float, mini: Boolean) {
    val stroke = if (mini) density / 2 else density
    val half = size.minDimension / 2
    val middle = Offset(half, half)
    // a dark body keeps the aurora behind out of the web
    if (!mini)
        drawCircle(
            Brush.radialGradient(
                0f to Color.Black.copy(alpha = .86f),
                .81f to Color.Black.copy(alpha = .86f),
                1f to Color.Transparent,
                center = middle,
                radius = half * .84f,
            ),
            half * .84f,
            middle,
        )
    if (state.run) {
        val q = max(.03f * half, 2.2f * stroke)
        val k = .8f + .2f * sin((4f + tick / rate) * 2.4f)
        drawCircle(
            Brush.radialGradient(
                0f to Color.White.copy(alpha = .55f * k),
                .35f to Color.White.copy(alpha = .2f * k),
                1f to Color.Transparent,
                center = middle,
                radius = q * 5,
            ),
            q * 5,
            middle,
        )
        drawCircle(Color.White.copy(alpha = k), q, middle)
    }
    drawIntoCanvas { c ->
        for (v in Frames.get(web, state, tick, rate, half * 2, stroke)) c.drawVertices(v, BlendMode.Modulate, paint)
    }
}
