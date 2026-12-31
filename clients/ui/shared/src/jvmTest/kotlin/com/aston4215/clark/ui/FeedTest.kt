package com.aston4215.clark.ui

import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertNull
import kotlinx.coroutines.test.runCurrent
import kotlinx.coroutines.test.runTest
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.jsonObject

private fun item(json: String): JsonObject = Json.parseToJsonElement(json).jsonObject

class FeedTest {
    private val a = item("""{"kind":"message","id":"a","at":"2026-12-19T12:00:00+00:00","from":"owner","body":"hi"}""")
    private val b =
        item(
            """{"kind":"message","id":"b","at":"2026-12-19T12:00:01.5+00:00","from":"core","label":"report","body":"done","read":false,"streaming":false}"""
        )

    @Test
    fun mergeReplacesByIdAndKeepsNewestFirst() {
        val first = FeedSnapshot().merge(listOf(a, b), item("""{"emergency_stop":false}"""))
        assertEquals(listOf("b", "a"), first.items.map { it.str("id") })
        val edited =
            item("""{"kind":"message","id":"a","at":"2026-12-19T12:00:00+00:00","from":"owner","body":"hi there"}""")
        val second = first.merge(listOf(edited), null)
        assertEquals(listOf("b", "a"), second.items.map { it.str("id") })
        assertEquals("hi there", second.items[1].str("body"))
        assertEquals(first.state, second.state) // no state in an increment keeps the last
    }

    @Test
    fun unreadReports() {
        assertEquals("2026-12-19T12:00:01.5+00:00", unreadThrough(listOf(a, b)))
        assertNull(unreadThrough(listOf(a)))
    }

    @Test
    fun aFeedMessageIsMergedIntoTheWatchedFlow() = runTest {
        val c = FakeConnector()
        val client = UiClient(c, { Token("t", Long.MAX_VALUE / 4, "dev") }, backgroundScope).also { it.start() }
        val feed = client.feed()
        runCurrent()
        c.receive("""{"type":"welcome","seal_key":"k"}""")
        runCurrent()
        val watch = c.lastApp() as Watch
        assertEquals("feed", watch.view)
        c.receive("""{"type":"feed","request":"${watch.request}","items":[$a],"state":{"emergency_stop":true}}""")
        c.receive("""{"type":"feed","request":"${watch.request}","items":[$b],"state":null}""")
        runCurrent()
        assertEquals(listOf("b", "a"), feed.value.items.map { it.str("id") })
        assertEquals(true, feed.value.state?.flag("emergency_stop"))
        client.unwatch(feed)
        runCurrent()
        assertEquals(watch.request, (c.lastApp() as Unwatch).request)
    }

    @Test
    fun aTalkHoldsWhatWasSaidInIt() {
        fun m(id: String, at: String, from: String, more: String = "") =
            item(
                """{"kind":"message","id":"$id","at":"2026-12-19T12:$at+00:00","from":"$from","label":"conversation"$more}"""
            )
        val talk =
            item(
                """{"kind":"talk","id":"talk:1","at":"2026-12-19T12:01:00+00:00","ended_at":"2026-12-19T12:03:00+00:00"}"""
            )
        val spoken = ""","spoken":true"""
        val items =
            listOf(
                    m("before", "00:30", "owner"),
                    m("greeting", "00:58", "core"),
                    talk,
                    m("said", "01:10", "owner", spoken),
                    m("answer", "01:15", "core"),
                    item(
                        """{"kind":"message","id":"report","at":"2026-12-19T12:01:20+00:00","from":"core","label":"report"}"""
                    ),
                    m("typed", "01:30", "owner"),
                    m("written", "01:35", "core"),
                    m("again", "02:00", "owner", spoken),
                    m("last", "03:00", "core"),
                    m("after", "03:30", "core"),
                    m("now", "05:10", "owner", spoken),
                    m("reply", "05:12", "core", ""","streaming":true"""),
                )
                .reversed()
        val (rows, live) = chatRows(items, item("""{"id":"2","since":"2026-12-19T12:05:00+00:00"}"""))
        // rows made again of the same items are equal: a streamed word draws only its own row again
        assertEquals(rows, chatRows(items, item("""{"id":"2","since":"2026-12-19T12:05:00+00:00"}""")).first)
        assertEquals(
            listOf("before", "talk:1", "report", "typed", "written", "after"),
            rows.map { it.item.str("id") }.reversed(),
        )
        assertEquals(
            listOf("greeting", "said", "answer", "again", "last"),
            rows.first { it.item === talk }.said.map { it.str("id") },
        )
        assertEquals(listOf("now", "reply"), live.map { it.str("id") })
    }

    @Test
    fun whatIsGoneLeavesTheFeedAlsoWhenItWentDuringADisconnect() = runTest {
        assertEquals(
            listOf("a"),
            FeedSnapshot().merge(listOf(a, b), null).merge(emptyList(), null, listOf("b")).items.map { it.str("id") },
        )
        val c = FakeConnector()
        val client = UiClient(c, { Token("t", Long.MAX_VALUE / 4, "dev") }, backgroundScope).also { it.start() }
        val feed = client.feed()
        fun answer(items: String) {
            runCurrent()
            c.receive("""{"type":"welcome","seal_key":"k"}""")
            runCurrent()
            c.receive("""{"type":"feed","request":"${(c.lastApp() as Watch).request}","items":[$items],"state":{}}""")
            runCurrent()
        }
        answer("$a,$b")
        c.close(1006, "gone")
        testScheduler.advanceTimeBy(1_001)
        answer("$a")
        assertEquals(
            listOf("a"),
            feed.value.items.map { it.str("id") },
        ) // deleted meanwhile: the new watch cannot name it
        assertEquals(emptyMap(), client.viewErrors.value)
    }
}
