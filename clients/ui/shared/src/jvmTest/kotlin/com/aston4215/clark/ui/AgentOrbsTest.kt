package com.aston4215.clark.ui

import androidx.compose.ui.graphics.Vertices
import java.lang.management.ManagementFactory
import kotlin.math.abs
import kotlin.math.hypot
import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertNull
import kotlin.test.assertTrue
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.jsonObject

class AgentOrbsTest {
    private fun agent(slug: String, vararg to: String): JsonObject =
        Json.parseToJsonElement(
                """{"slug":"$slug","core":${slug == "core"},"routes_to":[${to.joinToString(",") { "\"$it\"" }}]}"""
            )
            .jsonObject

    @Test
    fun aBranchIsDrawnOnceAndOnlyForARealRoute() {
        val lines =
            routeLines(
                listOf(
                    agent("core", "mail", "files"),
                    agent("mail", "core", "notes"),
                    agent("files"),
                    agent("notes"),
                    agent("alone"),
                )
            )
        assertEquals(
            setOf(Triple("core", "mail", true), Triple("core", "files", false), Triple("mail", "notes", false)),
            lines.map { Triple(it.from, it.to, it.both) }.toSet(),
        )
        assertEquals(
            listOf(Triple("a", "b", true)),
            routeLines(listOf(agent("b", "a"), agent("a", "b"))).map { Triple(it.from, it.to, it.both) },
        )
    }

    @Test
    fun clarksOwnAgentsStandAroundItAndTheOthersOutside() {
        val agents = listOf(agent("core", "mail"), agent("mail", "notes"), agent("notes"), agent("alone"))
        val at = orbPlaces(agents, routeLines(agents))!!.associateBy { it.slug }
        assertEquals(
            listOf(200f, 100f, 72f, 72f),
            listOf("core", "mail", "notes", "alone").map { at.getValue(it).size },
        )
        fun far(a: String, b: String) = hypot(at.getValue(a).x - at.getValue(b).x, at.getValue(a).y - at.getValue(b).y)
        assertTrue(far("mail", "notes") < far("core", "notes"))
        assertNull(orbPlaces(listOf(agent("mail")), emptyList()))
    }

    @Test
    fun anAgentStandsBySuperiorsPlacedAfterItsName() {
        val agents = listOf(agent("core", "z"), agent("a", "m"), agent("b"), agent("m", "z"), agent("z"))
        val at = orbPlaces(agents, routeLines(agents))!!.associateBy { it.slug }
        fun far(a: String, b: String) = hypot(at.getValue(a).x - at.getValue(b).x, at.getValue(a).y - at.getValue(b).y)
        assertTrue(far("a", "m") < 250, "a stands ${far("a", "m")} from its superior")
    }

    @Test
    fun everyPlaceIsFreeAndInsideThePage() {
        for ((count, near) in listOf(18 to 0, 18 to 3, 18 to 6, 18 to 18, 20 to 12, 26 to 0, 26 to 6, 26 to 26)) {
            val names = List(count) { "a%02d".format(it) }
            val agents = listOf(agent("core", *names.take(near).toTypedArray())) + names.map { agent(it) }
            val places = orbPlaces(agents, routeLines(agents))!!
            assertEquals(count + 1, places.map { it.x to it.y }.toSet().size)
            for (p in places) {
                assertTrue(
                    p.x - p.size / 2 >= 0 && p.x + p.size / 2 <= 948 && p.y + p.size / 2 + 40 <= 852,
                    "${p.slug} leaves the page",
                )
                for (q in places) if (p !== q)
                    assertTrue(hypot(p.x - q.x, p.y - q.y) > (p.size + q.size) / 2, "${p.slug} on ${q.slug}")
            }
        }
        assertNull(orbPlaces(listOf(agent("core")) + List(27) { agent("a$it") }, emptyList()))
    }

    @Test
    fun theFieldStandsInTheMiddleAndUnderTheHeader() {
        assertEquals(Triple(1f, 0f, 0f), orbField(948f, 852f))
        val names = List(26) { "a%02d".format(it) }
        val agents = listOf(agent("core")) + names.map { agent(it) }
        val places = orbPlaces(agents, emptyList())!!
        for ((w, h) in listOf(948f to 852f, 1479f to 1080f, 840f to 1024f, 840f to 720f, 1400f to 600f)) {
            val (unit, left, top) = orbField(w, h)
            assertTrue(abs(left * 2 + 948 * unit - w) < .01f && left >= 0, "$w x $h is not centred")
            assertTrue(top >= 0 && top + 852 * unit <= h + .5f, "$w x $h leaves the page")
            for (p in places) assertTrue(
                top + (p.y - p.size / 2) * unit >= minOf(ORB_HEADER, 74f) - .01f,
                "${p.slug} under the header at $w x $h",
            )
        }
        assertEquals(134f, orbField(948f, 1120f).third)
    }

    @Test
    fun anOrbIsLighterTheSmallerItIs() {
        val points = (0..4).map { OrbWeb.of(it).x.size }
        assertEquals(points.sortedDescending(), points)
        assertEquals(listOf(0, 2, 2, 3, 4), listOf(200f, 100f, 72f, 40f, 20f).map(::orbDetail))
        assertEquals(OrbState.Problem, orbState("running", problem = true))
        for (s in listOf("waiting", "queued", "limited", "no_model")) assertEquals(
            OrbState.Idle,
            orbState(s, problem = false),
        )
        assertEquals(
            listOf("Idle", "Queued", "No model", "Problem"),
            listOf("waiting" to false, "queued" to false, "no_model" to false, "no_model" to true).map { (s, p) ->
                orbLook(s, p).word
            },
        )
        assertTrue(orbLook("limited", false, "2026-12-22T05:00:00Z").word.startsWith("Limited until "))
        assertTrue(abs(OrbState.Idle.light - .8f) < 1e-6 && abs(OrbState.Running.light - 1.3f) < 1e-6)
    }

    @Test
    fun aFrameDrawnIntoTheLastOnesArraysIsTheSameAndLeavesLittleBehind() {
        val web = OrbWeb.of(0)
        val mesh = OrbMesh()
        val mx = ManagementFactory.getThreadMXBean() as com.sun.management.ThreadMXBean
        for (state in OrbState.entries) {
            var old = emptyList<Vertices>()
            var bytes = 0L
            for (i in 0 until 60) {
                val before = mx.getThreadAllocatedBytes(Thread.currentThread().threadId())
                old = orbFrame(web, state, i / 30f, 212f, 1f, mesh, old)
                if (i >= 10) bytes += mx.getThreadAllocatedBytes(Thread.currentThread().threadId()) - before
                if (i % 20 != 19) continue
                val fresh = orbFrame(web, state, i / 30f, 212f, 1f)
                assertEquals(fresh.map(::corners), old.map(::corners), "$state at frame $i")
            }
            assertTrue(bytes / 50 < 100_000, "$state: ${bytes / 50} bytes a frame")
        }
    }

    /** What the triangles with an area show: place and colour of each corner. */
    private fun corners(v: Vertices): List<Triple<Float, Float, Int>> =
        v.indices
            .toList()
            .chunked(3)
            .filter { it.toSet().size == 3 }
            .flatten()
            .map { Triple(v.positions[it * 2], v.positions[it * 2 + 1], v.colors[it.toInt()]) }
}
