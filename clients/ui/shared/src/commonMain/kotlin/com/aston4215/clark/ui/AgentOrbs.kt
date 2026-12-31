package com.aston4215.clark.ui

import androidx.compose.foundation.interaction.MutableInteractionSource
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.BoxWithConstraints
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.offset
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.key
import androidx.compose.runtime.produceState
import androidx.compose.runtime.remember
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.drawBehind
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.graphics.Brush
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.Path
import androidx.compose.ui.graphics.drawscope.scale
import androidx.compose.ui.graphics.drawscope.withTransform
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.Dp
import androidx.compose.ui.unit.dp
import java.util.Random
import kotlin.math.hypot
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import kotlinx.serialization.json.JsonObject

/*
 * Board W-20e (D-FQ): Clark's orb in the middle, the Agents it has a route with around it, the others outside them; a
 * strand of light only where `agent_routes` has a row. Units are the page's 948 x 852.
 */

internal class Place(val slug: String, val x: Float, val y: Float, val size: Float)

/** One route: [both] when each may hand work to the other. */
internal class RouteLine(val from: String, val to: String, val both: Boolean)

internal val CENTRE = Offset(473f, 426f)
internal val INNER = listOf(290 to 218, 738 to 318, 600 to 668, 204 to 540, 248 to 382, 690 to 470)
private val OUTER =
    listOf(
        92 to 360,
        112 to 146,
        590 to 112,
        866 to 452,
        806 to 590,
        104 to 716,
        430 to 110,
        860 to 190,
        330 to 740,
        774 to 742,
        470 to 760,
        886 to 320,
    )

/**
 * The gaps between those, roomiest first, for more Agents than the two tiers hold: the owner's and the thirteen native
 * ones (D-GH) are. Taken only then, so fewer Agents stand as on the board.
 */
private val SPARE =
    listOf(
        442 to 236,
        454 to 614,
        586 to 236,
        724 to 188,
        76 to 470,
        76 to 578,
        160 to 254,
        328 to 596,
    )

/** The page header's foot, in dp, and the top of the highest place, in the field's units. */
internal const val ORB_HEADER = 72f
private val ORB_TOP = OUTER.minOf { it.second } - 36f

/** The field in a room of [w] x [h] dp: its unit and left and top corner. In the middle, no orb under the header. */
internal fun orbField(w: Float, h: Float): Triple<Float, Float, Float> {
    var unit = minOf(w / 948f, h / 852f)
    var top = maxOf((h - 852f * unit) / 2, ORB_HEADER - ORB_TOP * unit)
    if (top + 852f * unit > h + .5f) { // a low room: smaller, to fit under the header
        unit = (h - ORB_HEADER) / (852f - ORB_TOP)
        top = ORB_HEADER - ORB_TOP * unit
    }
    return Triple(unit, (w - 948f * unit) / 2, top)
}

/** [orbField] in the room there is; [content] gets the unit. What is drawn and what is clicked move together. */
@Composable
internal fun OrbField(content: @Composable (Dp) -> Unit) =
    BoxWithConstraints(Modifier.fillMaxSize()) {
        val (unit, left, top) = orbField(maxWidth.value, maxHeight.value)
        Box(Modifier.offset(left.dp, top.dp).size((948f * unit).dp, (852f * unit).dp)) { content(unit.dp) }
    }

/** A soft dark under a name and its state word, so no strand runs through them; it has no edge. */
private fun Modifier.shade() = drawBehind {
    val r = size.height / 2 + 8.dp.toPx()
    val wide = (size.width / 2 + 18.dp.toPx()) / r // a circle drawn out to the text's width
    withTransform({ scale(wide, 1f, center) }) {
        drawCircle(
            Brush.radialGradient(
                0f to C.black.copy(alpha = .92f),
                .65f to C.black.copy(alpha = .8f),
                1f to C.black.copy(alpha = 0f),
                center = center,
                radius = r,
            ),
            r,
            center,
        )
    }
}

/** The routes of the `agents` view, each pair once: Clark first, else as the route's row runs. */
internal fun routeLines(agents: List<JsonObject>): List<RouteLine> {
    val core = agents.firstOrNull { it.flag("core") }?.str("slug")
    val all = agents.flatMap { a -> strings(a, "routes_to").map { a.str("slug").orEmpty() to it } }.toSet()
    return all.filter { (f, t) -> (t to f) !in all || f == core || (t != core && f < t) }
        .map { (f, t) -> RouteLine(f, t, (t to f) in all) }
}

/**
 * Where each Agent's orb stands; null when there is no Clark or more Agents than places (then the page shows cards).
 */
internal fun orbPlaces(agents: List<JsonObject>, routes: List<RouteLine>): List<Place>? {
    val core = agents.firstOrNull { it.flag("core") }?.str("slug") ?: return null
    val others = agents.mapNotNull { it.str("slug") }.filter { it != core }.sorted()
    val over = others.size - INNER.size - OUTER.size
    if (over > SPARE.size) return null
    val near = others.filter { s -> routes.any { (it.from == core && it.to == s) || (it.to == core && it.from == s) } }
    val out = mutableListOf(Place(core, CENTRE.x, CENTRE.y, 200f))
    near.zip(INNER) { s, (x, y) -> out += Place(s, x.toFloat(), y.toFloat(), 100f) }
    val free = (OUTER + SPARE.take(maxOf(over, 0))).toMutableList()
    val rest = (near.drop(INNER.size) + others.filter { it !in near }).toMutableList()
    // an Agent with a route to one already placed stands near it, so its strand is short; the ones without a route come
    // last
    fun parent(s: String) =
        out.drop(1).firstOrNull { p ->
            routes.any { (it.from == s && it.to == p.slug) || (it.to == s && it.from == p.slug) }
        }
    while (rest.isNotEmpty()) {
        val s =
            rest.firstOrNull { parent(it) != null } ?: rest.first() // asked anew: a tree is placed from its root out
        rest -= s
        val p = parent(s)
        if (free.isEmpty()) { // the outer places are full: the inner ones left over
            val (x, y) = INNER.first { (x, y) -> out.none { it.x == x.toFloat() && it.y == y.toFloat() } }
            out += Place(s, x.toFloat(), y.toFloat(), 72f)
        } else {
            val at = if (p == null) free.first() else free.minBy { (x, y) -> hypot(x - p.x, y - p.y) }
            free -= at
            out += Place(s, at.first.toFloat(), at.second.toFloat(), 72f)
        }
    }
    return out
}

/**
 * The strands between the orbs: straight, brighter with running light where the work is live, amber towards who needs
 * you.
 */
internal fun orbWebPiece(places: List<Place>, routes: List<RouteLine>, states: Map<String, OrbState>): Piece {
    val at = places.associateBy { it.slug }
    val piece = Piece("orbs", -1f, -1f)
    for (r in routes) {
        val a = at[r.from] ?: continue
        val b = at[r.to] ?: continue
        val rnd = Random(20261222L + (r.from + r.to).hashCode())
        val dx = b.x - a.x
        val dy = b.y - a.y
        val l = hypot(dx, dy).coerceAtLeast(1f)
        val nx = -dy / l
        val ny = dx / l
        val state = states[r.to]
        val live = state == OrbState.Running || state == OrbState.NeedsYou
        val you = state == OrbState.NeedsYou
        val wide = if (a.size >= 200f) 16f else 8f
        val end = if (r.both) wide else 3f // both ways: open at each end; one way: gathers into the receiver
        val strands =
            List(if (live) 14 else 8) {
                val u = (rnd.nextGaussian() * 0.7).coerceIn(-1.7, 1.7).toFloat()
                val v = if (r.both) u else rnd.nextFloat() * 2 - 1
                val path =
                    Path().apply {
                        moveTo(a.x + nx * u * wide, a.y + ny * u * wide)
                        lineTo(b.x + nx * v * end, b.y + ny * v * end)
                    }
                val w =
                    rnd.nextFloat().let {
                        if (it < .62f) .35f + .45f * rnd.nextFloat()
                        else if (it < .9f) .9f + .9f * rnd.nextFloat() else 2.2f + 1.2f * rnd.nextFloat()
                    }
                Strand(
                    path,
                    w * .7f,
                    (.13f + .2f * rnd.nextFloat()) * if (live) 1.7f else 1f,
                    tint = if (you) C.warn else null,
                    tintFrom = .5f,
                )
            }
        piece.drifts +=
            Drift(0, 20f, 0f, 0f, 0f, amp = 0f).also {
                it.strands += strands
            } // the orbs stand still, so do their strands
        if (live)
            piece.streaks +=
                strands.shuffled(rnd).take(3).map {
                    val dur = 5f + 4f * rnd.nextFloat()
                    Streak(it.path, l * .09f, dur, -dur * rnd.nextFloat(), .7f, if (you) C.warn else Color.White)
                }
    }
    return piece
}

/** The page's middle. False: the orbs do not fit, show the cards. */
@Composable
internal fun AgentOrbs(view: JsonObject, onOpen: (String) -> Unit): Boolean {
    val agents = view.rows("agents")
    val routes = routeLines(agents)
    val places = orbPlaces(agents, routes) ?: return false
    val rows = agents.associateBy { it.str("slug").orEmpty() }
    val states = rows.mapValues { (_, a) -> orbState(a.str("state"), strings(a, "problems").isNotEmpty()) }
    val signature = places.map { it.slug to states[it.slug] } to routes.map { Triple(it.from, it.to, it.both) }
    // Built off the UI thread; the last web stays drawn until the new one is made.
    val piece by
        produceState<Piece?>(null, signature) {
            value = withContext(Dispatchers.Default) { orbWebPiece(places, routes, states) }
        }
    val still = shellState().first || Motion.reduced.value
    val clock = rememberClock(still)
    OrbField { unit ->
        piece?.let { PieceCanvas(it, still = still, bloom = false) }
        for (p in places) key(p.slug) {
            val a = rows.getValue(p.slug)
            val name = a.str("name").orEmpty()
            val look = orbLook(a.str("state"), strings(a, "problems").isNotEmpty(), a.str("until"))
            val d = unit * p.size
            val open = { onOpen(p.slug) }
            val source = remember { MutableInteractionSource() }
            Box(
                Modifier.offset(unit * p.x - d / 2, unit * p.y - d / 2)
                    .size(d)
                    .pressRow(open, CircleShape, source)
                    .semanticsLabel("$name, ${look.word}")
            ) {
                Orb(states.getValue(p.slug), d, clock)
            }
            val wide = 200.dp
            Column(
                Modifier.offset(
                        unit * p.x - wide / 2,
                        unit * (p.y + p.size / 2) + (if (p.size >= 200f) (-2).dp else 4.dp),
                    )
                    .width(wide),
                horizontalAlignment = Alignment.CenterHorizontally,
            ) {
                Column(Modifier.shade(), horizontalAlignment = Alignment.CenterHorizontally) {
                    Text(
                        name,
                        style = (if (p.size >= 200f) T.title3 else T.label).copy(shadow = shadowed),
                        color = C.fg,
                        maxLines = 1,
                        overflow = TextOverflow.Ellipsis,
                    )
                    Text(look.word, style = T.meta.copy(shadow = shadowed), color = look.color, maxLines = 1)
                }
            }
        }
    }
    return true
}

/**
 * The word and colour under an orb: the page's five (D-FQ); of those that only look Idle, no model, queued and limited
 * say so, as `agentLook` words them. The detail says why in its own line.
 */
internal fun orbLook(state: String?, problem: Boolean, until: String? = null): Look =
    when (orbState(state, problem)) {
        OrbState.Running -> Look(C.ok, "Running", C.fg2)
        OrbState.NeedsYou -> Look(C.warn, "Needs you", C.warn)
        OrbState.Problem -> Look(C.danger, "Problem", C.dangerFg)
        OrbState.Off -> Look(C.fg5, "Off", C.fg5)
        OrbState.Idle ->
            if (state == "no_model" || state == "queued" || state == "limited") agentLook(state, until = until)
            else Look(C.fg4, "Idle", C.fg4)
    }
