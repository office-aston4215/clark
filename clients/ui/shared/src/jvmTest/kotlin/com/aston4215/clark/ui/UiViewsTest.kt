package com.aston4215.clark.ui

import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertNotNull
import kotlin.test.assertNull
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.test.TestScope
import kotlinx.coroutines.test.runCurrent
import kotlinx.coroutines.test.runTest
import kotlinx.serialization.json.jsonObject

class UiViewsTest {
    private val sent =
        """{"google":[{"email":"a@x.com","pubsub":true,"fcm":false,"services":["Gmail"],"checked_at":null,"sign_in":false,"used_by":["core"],"triggers":[]}],
        "mcp":[{"name":"linear","transport":"http","where":"https://x.example/mcp","args":[],"enabled":true,
        "env_keys":["TOKEN"],"pinned":null,"tools":[],"testing":false,"used_by":[],"later":1}]}"""
    private val misfit = """{"google":[]}"""

    @Test
    fun aViewIsReadAsItsClass() {
        val view = decoded<ConnectionsView>(uiWire.parseToJsonElement(sent).jsonObject)!!
        assertEquals(listOf("core"), view.google.single().usedBy)
        assertEquals("linear", view.mcp.single().name) // the unknown field is ignored
        assertNull(view.mcp.single().pinned)
    }

    @Test
    fun aViewOfAnotherShapeIsNone() = assertNull(decoded<ConnectionsView>(uiWire.parseToJsonElement(misfit).jsonObject))

    /** A connected client watching the typed `connections` and another view "b"; [view] and [failed] answer them. */
    private class Watching(private val scope: TestScope) {
        val c = FakeConnector()
        val client = UiClient(c, { Token("t", Long.MAX_VALUE / 4, "dev") }, scope.backgroundScope).also { it.start() }
        val typed: StateFlow<ConnectionsView?> = client.watch("connections", read = ::decoded)
        private val other = client.watch("b")

        init {
            welcome()
        }

        fun welcome() {
            scope.runCurrent()
            c.receive("""{"type":"welcome","seal_key":"k"}""")
            scope.runCurrent()
        }

        private fun request(view: String) =
            c.sent
                .map { uiWire.decodeFromString(AppMessage.serializer(), it) }
                .filterIsInstance<Watch>()
                .last { it.view == view }
                .request

        fun view(name: String, data: String) {
            c.receive("""{"type":"view","request":"${request(name)}","data":$data}""")
            scope.runCurrent()
        }

        fun why(view: String) = client.viewErrors.value[view]?.why

        fun failed(name: String, why: String) {
            c.receive("""{"type":"view","request":"${request(name)}","data":{},"error":"$why"}""")
            scope.runCurrent()
        }
    }

    @Test
    fun aMisfitIsAnErrorUntilAFittingViewComes() = runTest {
        val w = Watching(this)
        w.view("connections", misfit)
        assertEquals(MISFIT, w.why("connections"))
        w.view("b", "{}") // another view's data does not wipe it
        assertEquals(MISFIT, w.why("connections"))
        w.view("connections", sent)
        assertNull(w.why("connections"))
        assertNotNull(w.typed.value)
        w.view("connections", misfit) // Core changed under a page already shown: no old data as if it were new
        assertNull(w.typed.value)
        assertEquals(MISFIT, w.why("connections"))
    }

    @Test
    fun aMisfitSentAgainAfterAReconnectStaysAnError() = runTest {
        val w = Watching(this)
        w.view("connections", misfit)
        w.c.close(1006, "gone")
        testScheduler.advanceTimeBy(1_001)
        w.welcome()
        w.view("connections", misfit) // the same data again
        assertEquals(MISFIT, w.why("connections"))
    }

    @Test
    fun leavingAMisfittingPageClearsItsErrorOnly() = runTest {
        val w = Watching(this)
        w.view("connections", misfit)
        w.failed("b", "failed: boom")
        w.client.unwatch(w.typed)
        runCurrent()
        assertEquals(listOf(null, "failed: boom"), listOf(w.why("connections"), w.why("b")))
    }

    @Test
    fun aMisfitDoesNotHideTheErrorOfAnotherView() = runTest {
        val w = Watching(this)
        w.failed("b", "failed: boom")
        w.view("connections", misfit)
        assertEquals(listOf(MISFIT, "failed: boom"), listOf(w.why("connections"), w.why("b")))
        w.view("b", "{}")
        assertEquals(listOf(MISFIT, null), listOf(w.why("connections"), w.why("b")))
    }

    @Test
    fun dataIsOldFromTheMomentItsLinkClosesUntilItIsReadAgain() = runTest {
        val w = Watching(this)
        w.view("connections", sent)
        w.c.close(1006, "gone")
        runCurrent()
        val lost = w.client.viewErrors.value["connections"]!!
        assertEquals(NOT_CONNECTED, lost.why)
        assertEquals(true, lost.since > 0)
        assertNull(w.why("b")) // it never brought anything: its page says "Not connected"
        testScheduler.advanceTimeBy(1_001)
        w.welcome()
        assertEquals(lost, w.client.viewErrors.value["connections"]) // connected, but not read yet
        w.failed("connections", "failed: boom")
        assertEquals(ViewError("failed: boom", lost.since), w.client.viewErrors.value["connections"])
        assertNotNull(w.typed.value) // the old data stays
        w.view("connections", sent)
        assertNull(w.why("connections"))
    }
}
