package com.aston4215.clark.ui

import java.io.File
import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertIs
import kotlin.test.assertNull
import kotlinx.coroutines.test.TestScope
import kotlinx.coroutines.test.advanceTimeBy
import kotlinx.coroutines.test.runCurrent
import kotlinx.coroutines.test.runTest
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.jsonArray
import kotlinx.serialization.json.jsonObject

private const val OFFERS = """{"type":"welcome","seal_key":"k","patches":true}"""

class PatchTest {
    private val c = FakeConnector()

    private fun TestScope.client() =
        UiClient(c, { Token("t", Long.MAX_VALUE / 4, "dev") }, backgroundScope).also { it.start() }

    private fun TestScope.receive(text: String) {
        c.receive(text)
        runCurrent()
    }

    private fun TestScope.view(watch: Watch, data: String) =
        receive("""{"type":"view","request":"${watch.request}","data":$data}""")

    private fun TestScope.patch(watch: Watch, after: Int, edits: String) =
        receive("""{"type":"patch","request":"${watch.request}","after":$after,"edits":$edits}""")

    private fun json(text: String) = uiWire.parseToJsonElement(text)

    /** The app gave [old] up and watches the same view under a new id. */
    private fun renewed(old: Watch): Watch {
        assertEquals(Unwatch(old.request), uiWire.decodeFromString(AppMessage.serializer(), c.sent[c.sent.size - 2]))
        val new = c.lastApp() as Watch
        assertEquals(old.view, new.view)
        assertEquals(false, old.request == new.request)
        return new
    }

    @Test
    fun coresRandomChangesGiveTheWholeViewEachTime() = runTest {
        val vectors = json(File(System.getProperty("clark.uiSamples")).resolve("../patch.json").readText()).jsonObject
        val shown = client().watch("v")
        runCurrent()
        receive(OFFERS)
        val watch = c.lastApp() as Watch
        view(watch, vectors.getValue("first").toString())
        vectors.getValue("steps").jsonArray.forEachIndexed { n, step ->
            patch(watch, n + 1, step.jsonObject.getValue("edits").toString())
            assertEquals<JsonObject?>(step.jsonObject.getValue("data").jsonObject, shown.value, "step $n")
        }
        assertEquals(watch, c.lastApp()) // it never had to watch anew
    }

    @Test
    fun patchesAreAskedForOnlyWhereTheyAreOffered() = runTest {
        client().watch("v")
        runCurrent()
        receive("""{"type":"welcome","seal_key":"k"}""") // an older ui-api closes on a message it does not know
        assertEquals(2, c.sent.size) // hello, watch
        c.close(1006, "")
        advanceTimeBy(2_000)
        runCurrent()
        receive(OFFERS)
        assertEquals(Patches, uiWire.decodeFromString(AppMessage.serializer(), c.sent[c.sent.size - 2]))
        assertIs<Watch>(c.lastApp()) // after it: it counts for the watches that follow
    }

    @Test
    fun aPatchThatDoesNotFollowWhatIsHeldIsNotShown() = runTest {
        val client = client()
        val shown = client.watch("v")
        runCurrent()
        receive(OFFERS)
        var watch = c.lastApp() as Watch
        val sets = """[{"path":["n"],"set":2}]"""
        // One came between; no such key, index, or kind of value; and a patch before any view.
        for ((after, edits) in
            listOf(
                2 to sets,
                1 to """[{"path":["x","y"],"set":2}]""",
                1 to """[{"path":["x"],"drop":true}]""",
                1 to """[{"path":["l",5],"set":2}]""",
                1 to """[{"path":["l"],"at":1,"cut":3,"put":[]}]""",
                1 to """[{"path":["n"],"append":"2"}]""",
            )) {
            view(watch, """{"n":1,"l":[1]}""")
            patch(watch, after, edits)
            assertEquals<Any?>(json("""{"n":1,"l":[1]}"""), shown.value, edits)
            val old = watch
            watch = renewed(old)
            patch(old, 1, sets) // still on its way for the watch given up
            assertEquals(watch, c.lastApp())
        }
        patch(watch, 0, sets)
        watch = renewed(watch)
        view(watch, """{"n":3}""")
        patch(watch, 1, """[{"path":["n"],"set":4}]""")
        assertEquals<Any?>(json("""{"n":4}"""), shown.value)
        client.unwatch(shown)
        runCurrent()
        assertEquals(Unwatch(watch.request), c.lastApp())
    }

    @Test
    fun afterAReconnectOnlyAWholeViewCounts() = runTest {
        val shown = client().watch("v")
        runCurrent()
        receive(OFFERS)
        val watch = c.lastApp() as Watch
        view(watch, """{"n":1}""")
        c.close(1006, "")
        advanceTimeBy(2_000)
        runCurrent()
        receive(OFFERS)
        patch(watch, 1, """[{"path":["n"],"set":2}]""")
        assertEquals<Any?>(json("""{"n":1}"""), shown.value)
        renewed(watch)
    }

    @Test
    fun anErrorEndsWithTheNextPatch() = runTest {
        val client = client()
        val shown = client.watch("v")
        runCurrent()
        receive(OFFERS)
        val watch = c.lastApp() as Watch
        view(watch, """{"n":1}""")
        receive("""{"type":"view","request":"${watch.request}","data":{},"error":"db_unavailable: x"}""")
        assertEquals("db_unavailable: x", client.viewErrors.value["v"]?.why)
        patch(watch, 1, "[]")
        assertNull(client.viewErrors.value["v"])
        assertEquals<Any?>(json("""{"n":1}"""), shown.value)
    }

    @Test
    fun theFeedIsPatchedAndKeepsWhatFellOffItsPage() = runTest {
        val feed = client().feed()
        runCurrent()
        receive(OFFERS)
        val watch = c.lastApp() as Watch
        fun ids() = feed.value.items.map { it.str("id") }
        view(
            watch,
            """{"items":[{"id":"3","at":"3","body":"Hel"},{"id":"2","at":"2"},{"id":"1","at":"1"}],"state":{"core":"busy"},"whole":false}""",
        )
        patch(watch, 1, """[{"path":["items",0,"body"],"append":"lo"}]""")
        assertEquals("Hello", feed.value.items[0].str("body"))
        assertEquals("busy", feed.value.state?.str("core"))
        // "4" is new and "1" fell off the page: it stays. Then "3" is deleted: it goes.
        patch(
            watch,
            2,
            """[{"path":["items"],"at":2,"cut":1,"put":[]},{"path":["items"],"at":0,"cut":0,"put":[{"id":"4","at":"4"}]}]""",
        )
        assertEquals(listOf<String?>("4", "3", "2", "1"), ids())
        patch(watch, 3, """[{"path":["items"],"at":1,"cut":1,"put":[]}]""")
        assertEquals(listOf<String?>("4", "2", "1"), ids())
        patch(watch, 4, """[{"path":["whole"],"set":true}]""") // the page is all there is
        assertEquals(listOf<String?>("4", "2"), ids())
    }
}
