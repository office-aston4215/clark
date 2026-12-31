package com.aston4215.clark.ui

import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.geometry.Rect
import kotlin.math.PI
import kotlin.math.cos
import kotlin.math.floor
import kotlin.math.hypot
import kotlin.math.ln
import kotlin.math.max
import kotlin.math.min
import kotlin.math.sin
import kotlin.math.sqrt
import kotlin.random.Random
import kotlinx.serialization.json.JsonArray
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.intOrNull

/*
 * The Memory map without its drawing (boards W-30a, A-30a): who is on it, where each group of points sits, and which
 * names fit. Places are in the board's units (its map is 1000 x 899, the points between x 14..632 and y 136..762);
 * [MapFrame] turns them into dp.
 */

/** A person or thing: one group of [count] points. [recent] of them were learned in the last hour. */
class MapNode(
    val id: String,
    val name: String,
    val type: String,
    val owner: Boolean,
    val count: Int,
    val recent: Int,
    val conflicts: Int,
    val aliases: List<String>,
)

/**
 * View `memory.cloud`: [nodes] largest first (the owner before all), [links] by index, [loose] memories about nobody,
 * [looseRecent] of them new.
 */
class MapData(val nodes: List<MapNode>, val links: List<Pair<Int, Int>>, val loose: Int, val looseRecent: Int = 0) {
    val index: Map<String, Int> = nodes.withIndex().associate { (i, n) -> n.id to i }
    private val near: Map<Int, List<Int>> =
        buildMap<Int, MutableList<Int>> {
                for ((a, b) in links) {
                    getOrPut(a) { mutableListOf() } += b
                    getOrPut(b) { mutableListOf() } += a
                }
            }
            .mapValues { (_, l) -> l.sorted() }

    /** Those related to [id], largest first. */
    fun near(id: String): List<MapNode> = near[index[id]].orEmpty().map(nodes::get)
}

fun mapData(view: JsonObject): MapData {
    val nodes =
        view.rows("nodes").map { n ->
            MapNode(
                n.str("id").orEmpty(),
                entityName(n),
                n.str("type").orEmpty(),
                n.flag("owner"),
                n.int("count"),
                n.int("recent"),
                n.int("conflicts"),
                strings(n, "aliases"),
            )
        }
    val links =
        (view["links"] as? JsonArray).orEmpty().mapNotNull { pair ->
            (pair as? JsonArray)
                ?.mapNotNull { (it as? JsonPrimitive)?.intOrNull }
                ?.takeIf { l -> l.size == 2 && l.all { it in nodes.indices } }
                ?.let { it[0] to it[1] }
        }
    return MapData(nodes, links, view.int("loose"), view.int("loose_recent"))
}

// ---- the kinds a person can pick

/** The chips: a word for each kind that is on the map, in this order; what fits none of them is only under All. */
private val KINDS =
    listOf(
        "People" to setOf("person"),
        "Projects" to setOf("project"),
        "Events" to setOf("event"),
        "Organizations" to setOf("organization"),
        "Places" to setOf("place"),
        "Products" to setOf("product"),
        "Topics" to setOf("topic"),
        "Documents" to setOf("document"),
    )

fun kindsOf(map: MapData): List<String> =
    KINDS.filter { (_, types) -> map.nodes.any { it.type.lowercase() in types } }.map { it.first }

fun isKind(node: MapNode, kind: String?): Boolean =
    kind == null || node.type.lowercase() in KINDS.first { it.first == kind }.second

/** People and things whose name or other name holds [words], largest first. */
fun named(map: MapData, words: String): List<MapNode> =
    words.trim().lowercase().let { q ->
        if (q.isEmpty()) emptyList() else map.nodes.filter { n -> (n.aliases + n.name).any { q in it.lowercase() } }
    }

// ---- the points of a group

/** One point of a group. */
class Mote(val x: Float, val y: Float, val r: Float, val alpha: Float)

/**
 * [n] points around (cx, cy): a gaussian whose 90 % radius grows with the count as on board W-20 (12 + 2.6 sqrt n),
 * stretched along a seeded direction; radii mostly small (0.45 to 1.95), alpha .37 to .95. [k] scales the spread.
 */
fun scatter(seed: Int, cx: Float, cy: Float, n: Int, k: Float = 1f): List<Mote> {
    val rnd = Random(seed)
    val sigma = (12f + 2.6f * sqrt(n.toFloat())) / 2.146f * k
    val turn = rnd.nextFloat() * PI.toFloat()
    return List(n) {
        val g = sqrt(-2f * ln(1f - rnd.nextFloat()))
        val t = rnd.nextFloat() * 2f * PI.toFloat()
        val u = g * cos(t) * sigma * 1.25f
        val v = g * sin(t) * sigma * 0.8f
        Mote(
            cx + u * cos(turn) - v * sin(turn),
            cy + u * sin(turn) + v * cos(turn),
            0.45f + 1.5f * rnd.nextFloat().let { it * it * it },
            0.37f + 0.58f * rnd.nextFloat(),
        )
    }
}

// ---- where each group sits

/** The board's ten places by rank: the owner (or the largest) at the aurora's knot. */
internal val MAP_SLOTS =
    listOf(
        Offset(252f, 474f),
        Offset(400f, 655f),
        Offset(452f, 262f),
        Offset(176f, 318f),
        Offset(330f, 190f),
        Offset(438f, 420f),
        Offset(96f, 206f),
        Offset(452f, 750f),
        Offset(500f, 548f),
        Offset(196f, 700f),
    )

/** The aurora's way through the map: groups without a relation gather along it. */
private val BAND =
    listOf(
        Offset(225f, 150f),
        Offset(190f, 235f),
        Offset(188f, 340f),
        Offset(250f, 470f),
        Offset(330f, 575f),
        Offset(430f, 650f),
        Offset(540f, 700f),
        Offset(640f, 735f),
    )

private val MAP_AREA = Rect(14f, 136f, 632f, 762f)
private const val CELL = 16f

private fun Random.gauss() = sqrt(-2f * ln(1f - nextFloat())) * cos(2f * PI.toFloat() * nextFloat())

private fun Random.band(): Offset {
    val s = nextFloat() * (BAND.size - 1.001f)
    val i = s.toInt()
    val f = s - i
    val wide = if (nextBoolean()) 1f else 2.1f
    return Offset(
        BAND[i].x + (BAND[i + 1].x - BAND[i].x) * f + gauss() * 62f * wide,
        BAND[i].y + (BAND[i + 1].y - BAND[i].y) * f + gauss() * 50f * wide,
    )
}

/** The points of [n]'s group around (0, 0), its newest memories last. */
internal fun groupPoints(n: MapNode) =
    scatter(n.id.hashCode(), 0f, 0f, n.count, min(1f, 0.4f + 0.1f * sqrt(n.count.toFloat())))

/** Where the rings of [n]'s newest memories are drawn, its group being [at], in dp. */
internal fun ringsOf(n: MapNode, at: Offset, k: Float): List<Offset> =
    if (n.recent == 0) emptyList()
    else groupPoints(n).takeLast(n.recent).map { Offset(at.x + it.x * k, at.y + it.y * k) }

/** The room a group of [n] points takes around its place. */
internal fun groupRadius(n: Int) = if (n < 9) 3f else 15f + 1.7f * sqrt(n.toFloat())

/**
 * A place for every node. One in [kept] stays where it is, so a new memory moves nothing. The ten largest take the
 * board's places; every other goes near the largest one it is related to, else along the aurora. Groups keep apart,
 * closer the more there are.
 */
fun mapPlaces(map: MapData, kept: Map<String, Offset> = emptyMap()): Map<String, Offset> {
    val out = LinkedHashMap<String, Offset>(map.nodes.size)
    val cells = HashMap<Pair<Int, Int>, MutableList<Offset>>()
    val large = mutableListOf<Pair<Offset, Float>>()
    fun cell(p: Offset) = floor(p.x / CELL).toInt() to floor(p.y / CELL).toInt()
    fun put(n: MapNode, p: Offset) {
        out[n.id] = p
        cells.getOrPut(cell(p)) { mutableListOf() } += p
        if (n.count >= 9) large += p to groupRadius(n.count)
    }
    for (n in map.nodes) kept[n.id]?.let { put(n, it) }
    val slots = MAP_SLOTS.filterNot { it in out.values }.toMutableList()
    for (n in map.nodes.take(MAP_SLOTS.size)) if (n.id !in out && slots.isNotEmpty()) put(n, slots.removeAt(0))
    val apart = min(CELL, sqrt(MAP_AREA.width * MAP_AREA.height * 0.4f / max(1, map.nodes.size)))
    fun free(p: Offset, d: Float): Boolean {
        if (!MAP_AREA.contains(p) || large.any { (q, r) -> (p - q).getDistance() < r * d / CELL }) return false
        val (cx, cy) = cell(p)
        for (x in cx - 1..cx + 1) for (y in cy - 1..cy + 1) if (
            cells[x to y].orEmpty().any { (p - it).getDistance() < d }
        )
            return false
        return true
    }
    for (n in map.nodes) if (n.id !in out) {
        val rnd = Random(n.id.hashCode())
        val by = map.near(n.id).firstOrNull { !it.owner && it.id in out }?.let { out.getValue(it.id) }
        var d = apart
        var p: Offset
        var t = 0
        do {
            p = if (by != null && t % 120 < 80) by + Offset(rnd.gauss(), rnd.gauss()) * (30f + t / 4f) else rnd.band()
            if (++t % 60 == 0) d *= 0.8f
        } while (!free(p, d) && t < 900)
        put(n, Offset(p.x.coerceIn(MAP_AREA.left, MAP_AREA.right), p.y.coerceIn(MAP_AREA.top, MAP_AREA.bottom)))
    }
    return out
}

/** The picked one in the middle and those related to it around it. */
fun focusPlaces(node: MapNode, near: List<MapNode>): Map<String, Offset> = buildMap {
    put(node.id, Offset(300f, 452f))
    val many = near.size > 5
    near.forEachIndexed { i, n ->
        val a = ((if (many) -130f else -150f) + i * 360f / max(near.size, 3)) * PI.toFloat() / 180f
        val r = 1.5f * sqrt(n.count.toFloat())
        put(n.id, Offset(300f + cos(a) * (180f + r), 452f + sin(a) * ((if (many) 225f else 200f) + r)))
    }
}

/** The points of memories about nobody: along the aurora, on their own. */
internal fun loosePoints(n: Int): List<Mote> =
    Random(20261222).let { rnd ->
        List(n) {
            val p = rnd.band()
            Mote(
                p.x.coerceIn(MAP_AREA.left, MAP_AREA.right),
                p.y.coerceIn(MAP_AREA.top, MAP_AREA.bottom),
                0.5f + 0.6f * rnd.nextFloat(),
                0.3f + 0.4f * rnd.nextFloat(),
            )
        }
    }

/** From the board's units to dp: a place moves with the window, a group of points keeps its size (times [k]). */
class MapFrame(
    private val sx: Float,
    private val sy: Float,
    private val dx: Float,
    private val dy: Float,
    val names: Rect,
    val k: Float,
) {
    fun at(p: Offset) = Offset(p.x * sx + dx, p.y * sy + dy)

    companion object {
        /**
         * Windows: over the aurora as it is scaled there, but never under the panel at the right or past the bottom.
         */
        fun wide(w: Float, h: Float): MapFrame {
            val s = max(w / 1000f, h / 899f)
            val sx = min(s, (w - 360f) / 640f)
            val sy = min(s, (h - 88f) / 764f)
            return MapFrame(sx, sy, 0f, 0f, Rect(14f, 132f, w - 362f, h - 80f), min(sx, sy).coerceIn(0.7f, 1.3f))
        }

        /** The phone: the part above the sheet, whose top is at [sheet]. */
        fun phone(w: Float, sheet: Float, foot: Float = 4f): MapFrame {
            val s = w / 384f * 0.6f
            return MapFrame(s, (sheet - 12f) / 773f, -2f, 12f, Rect(10f, 98f, w - 8f, sheet - foot), 0.7f)
        }
    }
}

// ---- which names fit

/** How far a group's name starts from its middle, in dp. */
internal fun nameGap(count: Int, k: Float) = 14f + 1.75f * sqrt(count.toFloat()) * k

/** Names (and the relations' words) that keep out of each other's way. */
class NameBoard(private val area: Rect) {
    private val taken = mutableListOf<Rect>()

    fun block(r: Rect) {
        taken += r
    }

    private fun free(r: Rect) = taken.none { it.overlaps(r) }

    private fun inside(r: Rect) =
        r.left >= area.left && r.top >= area.top && r.right <= area.right && r.bottom <= area.bottom

    /**
     * Where a [w] x [h] name goes: right of [p], else left, below, above; null when none is free, unless it [must]
     * show.
     */
    fun name(p: Offset, w: Float, h: Float, gap: Float, must: Boolean): Offset? {
        val spots =
            listOf(
                Offset(p.x + gap, p.y - h / 2),
                Offset(p.x - gap - w, p.y - h / 2),
                Offset(p.x - w / 2, p.y + gap - 4f),
                Offset(p.x - w / 2, p.y - gap - h + 4f),
            )
        fun box(o: Offset) = Rect(o.x, o.y, o.x + w + 6f, o.y + h)
        val at =
            spots.firstOrNull { inside(box(it)) && free(box(it)) }
                ?: if (!must) null
                else
                    spots.firstOrNull { inside(box(it)) }
                        ?: Offset(
                            min(spots[0].x, area.right - w - 6f),
                            spots[0].y.coerceIn(area.top, max(area.top, area.bottom - h)),
                        )
        if (at != null) block(box(at))
        return at
    }

    /** The middle of a word on the line from [a] to [b], or null when it is covered all along. */
    fun word(a: Offset, b: Offset, w: Float): Offset? = WORD_AT.firstNotNullOfOrNull { f ->
        val p = a + (b - a) * f
        Rect(p.x - w / 2, p.y - 9f, p.x + w / 2, p.y + 9f).takeIf(::free)?.let {
            block(it)
            p
        }
    }
}

private val WORD_AT = listOf(.5f, .46f, .54f, .42f, .58f, .38f, .62f, .34f, .66f, .3f, .7f, .26f, .74f, .22f, .78f)

/** The group under the pointer: the nearest within [reach] dp of its middle, or of the thick of its points. */
fun groupAt(
    p: Offset,
    map: MapData,
    places: Map<String, Offset>,
    frame: MapFrame,
    reach: Float,
    shown: (MapNode) -> Boolean,
): String? =
    map.nodes
        .filter { it.id in places && shown(it) }
        .map { n ->
            val at = frame.at(places.getValue(n.id))
            n.id to hypot(at.x - p.x, at.y - p.y) - (if (n.count < 9) 0f else 0.5f * groupRadius(n.count) * frame.k)
        }
        .filter { it.second < reach }
        .minByOrNull { it.second }
        ?.first

/** What stands under the map while one is picked. */
fun relationsLine(name: String, shown: Int, all: Int): String =
    when {
        all == 0 -> "No relations of $name yet."
        shown < all -> "The $shown largest of $all relations are shown."
        else -> plural(all, "relation") + "."
    }

/** "works_with" -> "works with". */
fun relationWord(predicate: String?): String = predicate.orEmpty().replace('_', ' ').trim()

/** A name on the map, at its top left corner in dp. [word]: a relation's word that found no room on its line. */
class MapName(val node: MapNode, val at: Offset, val big: Boolean, val word: String? = null)

/** A relation's word, centred on its line. */
class MapWord(val text: String, val at: Offset)

/**
 * The names (and, around a [picked] one, the relations' [words] by id) that fit: the picked one and those around it, or
 * the ten largest of the [lit] groups; with [more] also the next largest that find room. [width]: a text's width in dp,
 * the large style when true.
 */
fun mapNames(
    map: MapData,
    places: Map<String, Offset>,
    frame: MapFrame,
    picked: MapNode?,
    near: List<MapNode>,
    lit: (MapNode) -> Boolean,
    more: Int,
    words: Map<String, String>,
    width: (MapNode, Boolean) -> Float,
    wordWidth: (String) -> Float,
): Pair<List<MapName>, List<MapWord>> {
    val board = NameBoard(frame.names)
    fun at(n: MapNode) = frame.at(places.getValue(n.id))
    fun put(n: MapNode, big: Boolean, must: Boolean) =
        board
            .name(
                at(n),
                width(n, big),
                if (big) 36f else 33f,
                nameGap(n.count, frame.k) + (if (n.recent > 0) 8f else 0f),
                must,
            )
            ?.let { MapName(n, it, big) }
    fun keepClear(n: MapNode, r: Float) = at(n).let { board.block(Rect(it.x - r, it.y - r, it.x + r, it.y + r)) }

    if (picked == null) {
        val large = map.nodes.take(MAP_SLOTS.size).filter(lit)
        val out = large.mapNotNull { n ->
            put(n, big = n === map.nodes[0], must = true).also {
                if (n === map.nodes[0]) keepClear(n, 0.5f * groupRadius(n.count) * frame.k)
            }
        }
        if (more > 0) for (n in map.nodes) if (lit(n)) for (r in ringsOf(n, at(n), frame.k)) board.block(Rect(r, 7f))
        val next =
            if (more == 0) emptySequence()
            else
                map.nodes
                    .asSequence()
                    .drop(MAP_SLOTS.size)
                    .filter(lit)
                    .mapNotNull { put(it, big = false, must = false) }
                    .take(more)
        return out + next to emptyList()
    }
    val first = put(picked, big = true, must = true)
    keepClear(picked, 0.4f * groupRadius(picked.count) * frame.k)
    val around = near.mapNotNull { put(it, big = false, must = true) }
    val onLine =
        near
            .mapNotNull { n ->
                words[n.id]?.let { w -> board.word(at(picked), at(n), wordWidth(w))?.let { n.id to MapWord(w, it) } }
            }
            .toMap()
    return listOfNotNull(first) +
        around.map { if (it.node.id in onLine) it else MapName(it.node, it.at, false, words[it.node.id]) } to
        onLine.values.toList()
}
