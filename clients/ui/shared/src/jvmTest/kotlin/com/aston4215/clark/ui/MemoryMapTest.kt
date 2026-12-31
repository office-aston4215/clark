package com.aston4215.clark.ui

import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.geometry.Rect
import kotlin.random.Random
import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertNotNull
import kotlin.test.assertNull
import kotlin.test.assertTrue
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.jsonObject

class MemoryMapTest {
    private fun node(
        id: String,
        count: Int,
        owner: Boolean = false,
        type: String = "person",
        aliases: List<String> = emptyList(),
    ) = MapNode(id, if (owner) "You" else "Name $id", type, owner, count, 0, 0, aliases)

    /** [n] people and things as a real memory has them: a few large, most with one to six memories. */
    private fun many(n: Int): MapData {
        val rnd = Random(3)
        val nodes =
            listOf(node("me", 600, owner = true)) +
                List(n - 1) { node("e$it", if (it < 9) 200 - it * 20 else 8 - it * 7 / n) }
        return MapData(nodes, List(n) { it to rnd.nextInt(maxOf(1, it)) }.filter { it.first != it.second }, 90)
    }

    @Test
    fun readsTheView() {
        val m =
            mapData(
                Json.parseToJsonElement(
                        """{"loose": 4, "links": [[0, 1], [1, 9], "x"], "nodes": [
            {"id": "a", "name": "나", "type": "person", "owner": true, "count": 3},
            {"id": "b", "name": "Acme", "type": "organization", "count": 2, "recent": 1, "conflicts": 1, "aliases": ["에이크미"]}]}"""
                    )
                    .jsonObject
            )
        assertEquals(listOf("You", "Acme"), m.nodes.map { it.name })
        assertEquals(listOf(0 to 1), m.links) // one that points past the list is left out
        assertEquals(4, m.loose)
        assertEquals(listOf("b"), m.near("a").map { it.id })
        assertEquals(listOf("People", "Organizations"), kindsOf(m))
        assertEquals(listOf("b"), named(m, "에이크").map { it.id })
        assertTrue(named(m, " ").isEmpty())
    }

    @Test
    fun everyoneHasAPlaceOfTheirOwn() {
        for (n in listOf(1, 12, 418, 3000)) {
            val map = many(n)
            val at = mapPlaces(map)
            assertEquals(n, at.size)
            assertEquals(MAP_SLOTS[0], at["me"])
            assertTrue(at.values.all { it.x in 14f..632f && it.y in 136f..762f })
            assertEquals(at, mapPlaces(map)) // the same each time
        }
        val at = mapPlaces(many(418)).values.toList()
        val close = at.indices.count { i -> at.indices.any { j -> j != i && (at[i] - at[j]).getDistance() < 6f } }
        assertTrue(close < 10, "$close groups lie on another")
    }

    @Test
    fun aNewOneMovesNobody() {
        val before = mapPlaces(many(200))
        val after = mapPlaces(MapData(many(200).nodes + node("new", 1), emptyList(), 0), before)
        assertEquals(before, after - "new")
        assertNotNull(after["new"])
    }

    @Test
    fun threeThousandPlacesTakeNoTime() {
        val map = many(3000)
        mapPlaces(map)
        val t = System.nanoTime()
        mapPlaces(map)
        val ms = (System.nanoTime() - t) / 1_000_000
        assertTrue(ms < 1500, "$ms ms")
    }

    @Test
    fun namesKeepApart() {
        val board = NameBoard(Rect(0f, 0f, 300f, 200f))
        fun at() = board.name(Offset(100f, 100f), 60f, 30f, 24f, must = false)
        assertEquals(Offset(124f, 85f), at()) // right
        assertEquals(Offset(16f, 85f), at()) // left: the right is taken
        assertEquals(Offset(70f, 120f), at()) // below
        assertEquals(Offset(70f, 50f), at()) // above
        assertNull(at()) // no room: no name
        assertNotNull(board.name(Offset(100f, 100f), 60f, 30f, 24f, must = true)) // one that must show does
        assertEquals(
            234f,
            NameBoard(Rect(0f, 0f, 300f, 60f)).name(Offset(290f, 30f), 60f, 58f, 300f, must = true)!!.x,
        ) // never outside
    }

    @Test
    fun aWordGivesWayAlongItsLine() {
        val board = NameBoard(Rect(0f, 0f, 400f, 400f))
        assertEquals(Offset(200f, 100f), board.word(Offset(0f, 100f), Offset(400f, 100f), 40f))
        assertTrue(board.word(Offset(0f, 100f), Offset(400f, 100f), 40f)!!.x != 200f)
        board.block(Rect(0f, 0f, 400f, 400f))
        assertNull(board.word(Offset(0f, 100f), Offset(400f, 100f), 40f))
    }

    @Test
    fun theMapStaysClearOfThePanel() {
        for ((w, h) in listOf(1000f to 852f, 1480f to 1080f, 880f to 700f, 1000f to 1300f)) {
            val p = MapFrame.wide(w, h).at(Offset(632f, 762f))
            assertTrue(p.x <= w - 352f && p.y <= h - 80f, "$w x $h: $p")
        }
        assertTrue(MapFrame.phone(384f, 476f).at(Offset(632f, 762f)).let { it.x < 384f && it.y <= 476f })
    }

    @Test
    fun thePickedOneSaysHowManyRelationsShow() {
        assertEquals("No relations of Acme yet.", relationsLine("Acme", 0, 0))
        assertEquals("1 relation.", relationsLine("Acme", 1, 1))
        assertEquals("The 8 largest of 75 relations are shown.", relationsLine("You", 8, 75))
        assertEquals("works with", relationWord("works_with"))
    }

    @Test
    fun thePointerFindsTheNearestGroup() {
        val map = MapData(listOf(node("a", 1), node("b", 2), node("c", 600)), emptyList(), 0)
        val places = mapOf("a" to Offset(100f, 200f), "b" to Offset(110f, 200f), "c" to Offset(300f, 400f))
        val frame = MapFrame.wide(1000f, 852f)
        fun at(x: Float, y: Float, shown: (MapNode) -> Boolean = { true }) =
            groupAt(frame.at(Offset(x, y)), map, places, frame, 17f, shown)
        assertEquals("b", at(108f, 200f))
        assertEquals("a", at(108f, 200f) { it.id != "b" })
        assertNull(at(200f, 200f))
        assertEquals("c", at(330f, 420f)) // among its points, far from its middle
    }

    @Test
    fun thePickedOneAndAllAroundItAreNamed() {
        val map = many(418)
        val picked = map.nodes[0]
        for ((frame, most) in listOf(MapFrame.wide(1000f, 852f) to 8, MapFrame.phone(384f, 476f, 30f) to 6)) {
            val near = map.near("me").take(most)
            val (names, words) =
                mapNames(
                    map,
                    focusPlaces(picked, near),
                    frame,
                    picked,
                    near,
                    { true },
                    0,
                    near.associate { it.id to "works with" },
                    { n, _ -> n.name.length * 7f },
                ) {
                    70f
                }
            assertEquals(setOf("me") + near.map { it.id }, names.map { it.node.id }.toSet())
            assertEquals(
                near.size,
                words.size + names.count { it.word != null },
            ) // each word once: on its line or after the name
        }
    }

    @Test
    fun aKindNamesWhatFits() {
        val map = many(418)
        val frame = MapFrame.wide(1000f, 852f)
        val (names, _) =
            mapNames(
                map,
                mapPlaces(map),
                frame,
                null,
                emptyList(),
                { true },
                9,
                emptyMap(),
                { n, _ -> n.name.length * 7f },
            ) {
                0f
            }
        assertEquals(map.nodes.take(10), names.take(10).map { it.node })
        assertTrue(names.size in 12..19, "${names.size}")
        assertTrue(names.all { it.at.x >= 14f && it.at.y >= 132f })
    }

    @Test
    fun aNameThatIsNotAMustKeepsOffTheRings() {
        val some = many(418)
        val map =
            MapData(
                some.nodes.map { MapNode(it.id, it.name, it.type, it.owner, it.count, 1, 0, it.aliases) },
                some.links,
                0,
            )
        val places = mapPlaces(map)
        for (frame in listOf(MapFrame.wide(1000f, 852f), MapFrame.phone(384f, 476f))) {
            val rings = map.nodes.flatMap { ringsOf(it, frame.at(places.getValue(it.id)), frame.k) }
            val (names, _) =
                mapNames(
                    map,
                    places,
                    frame,
                    null,
                    emptyList(),
                    { true },
                    9,
                    emptyMap(),
                    { n, _ -> n.name.length * 7f },
                ) {
                    0f
                }
            for (n in names.drop(10)) assertTrue(
                rings.none { it.x in n.at.x..n.at.x + n.node.name.length * 7f && it.y in n.at.y..n.at.y + 33f },
                n.node.name,
            )
        }
    }
}
