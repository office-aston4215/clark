package com.aston4215.clark.ui

import kotlin.math.hypot
import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertTrue
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.jsonObject

class MemoryTest {
    @Test
    fun writersAndCountsReadAsTheBoardsSayThem() {
        assertEquals(
            listOf("You", "Mail", "Claude Code", ""),
            listOf("owner", "agent:mail", "client:Claude Code", null).map(::writerLabel),
        )
        assertEquals(listOf("7", "2,384", "1,000,000"), listOf(7, 2384, 1_000_000).map(::grouped))
    }

    @Test
    fun aCloudIsOnePointPerMemoryAroundItsEntity() {
        val a = scatter(42, 214f, 442.5f, 612)
        assertEquals(612, a.size)
        assertEquals(a.map { it.x }, scatter(42, 214f, 442.5f, 612).map { it.x }) // the same each redraw
        val far = a.map { hypot(it.x - 214f, it.y - 442.5f) }.sorted()[(a.size * 0.9).toInt()]
        assertTrue(far in 55f..100f, "90 % radius $far") // board W-20: about 76 for 612 memories
    }

    @Test
    fun aReviewThatDidNotLoadNamesItsCause() {
        fun status(up: Boolean) =
            Json.parseToJsonElement("""{"processes":[{"name":"memory","at":null,"up":$up}]}""").jsonObject
        assertEquals("Memory is not running", reviewTitle(status(false)))
        assertEquals("The review did not load", reviewTitle(status(true)))
        assertEquals("The review did not load", reviewTitle(null))
    }

    @Test
    fun aSourceSaysHowItIsRead() {
        fun line(text: String) = sourceSub(Json.parseToJsonElement(text).jsonObject)
        assertEquals(
            "a@b.c · not checked yet",
            line("""{"kind":"drive","account":"a@b.c","enabled":true,"checked_at":null}"""),
        )
        assertTrue(
            line("""{"kind":"drive","account":"a@b.c","enabled":true,"checked_at":"2026-12-01T14:02:00+09:00"}""")
                .startsWith("a@b.c · checked ")
        )
        assertEquals("Main PC · off", line("""{"kind":"local","enabled":false}"""))
        assertEquals("gone", line("""{"kind":"local","enabled":true,"problem":"gone"}"""))
    }

    @Test
    fun aMergeSaysWhichOneStays() {
        assertTrue(mergeLine("Minsu", null).startsWith("The entry you select stays."))
        assertTrue(mergeLine("Minsu", "Minsu Kim").startsWith("Minsu Kim stays. Minsu is removed"))
    }

    @Test
    fun aDriveFolderHasItsName() {
        fun name(text: String) = sourceName(Json.parseToJsonElement(text).jsonObject)
        assertEquals("Notes", name("""{"location":"1aB","name":"Notes"}"""))
        assertEquals("1aB", name("""{"location":"1aB","name":null}"""))
    }

    @Test
    fun aFullPageOfResultsIsNotTheirNumber() {
        assertEquals("First 10", resultCount(10, 10))
        assertEquals("7 found", resultCount(7, 10))
    }
}
