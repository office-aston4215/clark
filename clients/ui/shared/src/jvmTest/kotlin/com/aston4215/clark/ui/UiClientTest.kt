package com.aston4215.clark.ui

import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertIs
import kotlin.test.assertTrue
import kotlinx.coroutines.async
import kotlinx.coroutines.test.TestScope
import kotlinx.coroutines.test.advanceTimeBy
import kotlinx.coroutines.test.runCurrent
import kotlinx.coroutines.test.runTest
import kotlinx.serialization.json.JsonPrimitive

class FakeConnector : Connector {
    val sent = mutableListOf<String>()
    var opens = 0
    var main = ""

    override fun target() = main

    private var onText: (String) -> Unit = {}
    private var onClosed: (Int, String) -> Unit = { _, _ -> }

    override fun open(onText: (String) -> Unit, onClosed: (Int, String) -> Unit): Transport {
        opens++
        this.onText = onText
        this.onClosed = onClosed
        return object : Transport {
            override fun send(text: String) = sent.add(text)

            override fun close() {}
        }
    }

    fun receive(text: String) = onText(text)

    fun close(code: Int, reason: String) = onClosed(code, reason)

    fun lastApp(): AppMessage = uiWire.decodeFromString(AppMessage.serializer(), sent.last())
}

private const val WELCOME = """{"type":"welcome","seal_key":"k"}"""

class UiClientTest {
    private fun TestScope.client(c: FakeConnector) =
        UiClient(c, { Token("t", Long.MAX_VALUE / 4, "dev") }, backgroundScope).also { it.start() }

    @Test
    fun helloFirstThenWatchesAfterWelcome() = runTest {
        val c = FakeConnector()
        val client = client(c)
        val status = client.watch("status")
        runCurrent()
        assertEquals(1, c.sent.size)
        assertIs<Hello>(c.lastApp())
        c.receive(WELCOME)
        runCurrent()
        assertEquals(Connection.Connected, client.connection.value)
        val watch = c.lastApp() as Watch
        assertEquals("status", watch.view)
        c.receive("""{"type":"view","request":"${watch.request}","data":{"emergency_stop":true}}""")
        runCurrent()
        assertEquals(JsonPrimitive(true), status.value!!["emergency_stop"])
    }

    @Test
    fun aPageOpensAgainWithWhatItLastShowed() = runTest {
        val c = FakeConnector()
        val client = client(c)
        val first = client.again("agent", args("slug" to "mail"))
        assertEquals(null, first.value)
        runCurrent()
        c.receive(WELCOME)
        runCurrent()
        c.receive("""{"type":"view","request":"${(c.lastApp() as Watch).request}","data":{"n":1}}""")
        runCurrent()
        client.unwatch(first)
        val again = client.again("agent", args("slug" to "mail"))
        assertEquals(JsonPrimitive(1), again.value?.get("n"))
        assertEquals(null, client.again("agent", args("slug" to "web")).value) // another Agent's page
        assertEquals(null, client.watch("agent", args("slug" to "mail")).value) // Clark's own answer only
        runCurrent()
        val request =
            c.sent.map { uiWire.decodeFromString(AppMessage.serializer(), it) }.filterIsInstance<Watch>()[1].request
        c.receive("""{"type":"view","request":"$request","data":{"n":2}}""")
        runCurrent()
        assertEquals(JsonPrimitive(2), again.value?.get("n"))
        c.close(1006, "gone")
        runCurrent()
        assertEquals(null, client.again("agent", args("slug" to "mail")).value) // the page says it is not connected
        c.main = "another"
        client.retryNow()
        runCurrent()
        c.receive(WELCOME)
        runCurrent()
        assertEquals(null, client.again("agent", args("slug" to "mail")).value) // another Main PC's data is not shown
    }

    @Test
    fun aCallIsAnsweredByItsRequestId() = runTest {
        val c = FakeConnector()
        val client = client(c)
        runCurrent()
        c.receive(WELCOME)
        runCurrent()
        val answer = async { client.call("backup.list") }
        runCurrent()
        val call = c.lastApp() as Call
        c.receive("""{"type":"result","request":"${call.request}","ok":true,"data":{}}""")
        assertEquals(true, answer.await().ok)
    }

    @Test
    fun aCallWhileConnectingWaitsForTheWelcome() = runTest {
        val c = FakeConnector()
        val client = client(c)
        runCurrent()
        val answer = async { client.call("backup.list") }
        runCurrent()
        assertIs<Hello>(c.lastApp()) // held, not sent before the welcome
        c.receive(WELCOME)
        runCurrent()
        val call = c.lastApp() as Call
        c.receive("""{"type":"result","request":"${call.request}","ok":true,"data":{}}""")
        assertEquals(true, answer.await().ok)
    }

    @Test
    fun aCallWhileClosedFailsAtOnce() = runTest {
        val c = FakeConnector()
        val client = client(c)
        runCurrent()
        val held = async { client.call("backup.list") }
        runCurrent()
        c.close(1006, "gone")
        runCurrent()
        assertEquals("failed", held.await().code) // a held call is refused when the socket closes first
        val answer = client.call("backup.list")
        assertEquals(false, answer.ok)
        assertEquals("failed", answer.code)
    }

    @Test
    fun aViewErrorStaysWhileAnotherViewLoads() = runTest {
        val c = FakeConnector()
        val client = client(c)
        client.watch("a")
        client.watch("b")
        runCurrent()
        c.receive(WELCOME)
        runCurrent()
        val (a, b) = c.sent.drop(1).map { uiWire.decodeFromString(AppMessage.serializer(), it) as Watch }
        c.receive("""{"type":"view","request":"${a.request}","data":{},"error":"failed: boom"}""")
        c.receive("""{"type":"view","request":"${b.request}","data":{}}""")
        runCurrent()
        assertEquals(ViewError("failed: boom", 0), client.viewErrors.value["a"])
        assertEquals(null, client.viewErrors.value["b"]) // its page shows nothing of it
        c.receive("""{"type":"view","request":"${a.request}","data":{}}""")
        runCurrent()
        assertEquals(emptyMap(), client.viewErrors.value)
    }

    @Test
    fun aClosedSocketReconnectsAndWatchesAgain() = runTest {
        val c = FakeConnector()
        val client = client(c)
        client.watch("status")
        runCurrent()
        c.receive(WELCOME)
        runCurrent()
        c.close(1006, "gone")
        runCurrent()
        val closed = client.connection.value as Connection.Closed
        assertEquals(1006 to "gone", closed.code to closed.reason)
        assertTrue(closed.retryAt != null) // the banner counts down to it
        advanceTimeBy(1_001)
        runCurrent()
        assertEquals(2, c.opens)
        c.receive(WELCOME)
        runCurrent()
        assertIs<Watch>(c.lastApp())
    }

    @Test
    fun aReloadDoesNotWaitForADeadSocketToClose() = runTest {
        val c = FakeConnector() // its close() says nothing, as a socket whose other end is gone
        val client = client(c)
        val status = client.watch("status")
        runCurrent()
        c.receive(WELCOME)
        runCurrent()
        c.receive("""{"type":"view","request":"${(c.lastApp() as Watch).request}","data":{"emergency_stop":true}}""")
        runCurrent()
        val held = async { client.call("backup.list") }
        runCurrent()
        client.reload()
        runCurrent()
        assertEquals(2, c.opens)
        assertEquals(NOT_CONNECTED, held.await().message)
        assertEquals(JsonPrimitive(true), status.value!!["emergency_stop"]) // still shown, and said to be old
        assertEquals(NOT_CONNECTED, client.viewErrors.value["status"]?.why)
        client.reload() // a wake brings several signals: the attempt under way is enough
        runCurrent()
        assertEquals(2, c.opens)
        c.receive(WELCOME)
        runCurrent()
        assertIs<Watch>(c.lastApp())
    }

    @Test
    fun aReloadEndsTheWaitForTheNextAttempt() = runTest {
        val c = FakeConnector()
        val client = client(c)
        runCurrent()
        for (wait in listOf(1, 2, 4, 8, 16)) {
            c.close(1006, "gone")
            advanceTimeBy(wait * 1000L + 1)
            runCurrent()
        }
        assertEquals(6, c.opens)
        c.close(1006, "gone") // the next attempt would come in 30 s
        runCurrent()
        client.reload()
        runCurrent()
        assertEquals(7, c.opens)
        c.close(1006, "gone") // the network is not up yet: tried again soon, not after 30 s
        advanceTimeBy(1_001)
        runCurrent()
        assertEquals(8, c.opens)
    }

    @Test
    fun aReloadDoesNotReconnectAnOutdatedApp() = runTest {
        val c = FakeConnector()
        val client = client(c)
        runCurrent()
        c.close(OUTDATED, "update the app")
        runCurrent()
        client.reload()
        runCurrent()
        assertEquals(1, c.opens)
    }

    @Test
    fun anOutdatedAppDoesNotReconnect() = runTest {
        val c = FakeConnector()
        client(c)
        runCurrent()
        c.close(OUTDATED, "update the app")
        advanceTimeBy(60_000)
        runCurrent()
        assertEquals(1, c.opens)
    }

    @Test
    fun thePageIsAsOldAsItsOldestView() {
        val errors =
            mapOf("models" to ViewError("x", 200), "settings" to ViewError("x", 100), "home" to ViewError("x", 0))
        assertEquals(100L, staleSince(errors, listOf("models", "settings")))
        assertEquals(null, staleSince(errors, listOf("home"))) // it never loaded: the page says that instead
        assertEquals(null, staleSince(errors, listOf("agents")))
    }

    @Test
    fun aFailedOlderPageIsNotTheStartOfTheHistory() = runTest {
        val c = FakeConnector()
        val client = client(c)
        val feed = client.feed()
        runCurrent()
        c.receive(WELCOME)
        runCurrent()
        val watch = c.lastApp() as Watch
        c.receive(
            """{"type":"feed","request":"${watch.request}","items":[{"kind":"message","id":"a","at":"2026-12-19T12:00:00+00:00"}],"state":{}}"""
        )
        runCurrent()
        suspend fun answer(rest: String): Boolean? {
            val got = async { client.older(feed) }
            runCurrent()
            c.receive("""{"type":"result","request":"${(c.lastApp() as Call).request}",$rest}""")
            return got.await()
        }
        assertEquals(null, answer(""""ok":false,"code":"failed","data":{}"""))
        assertEquals(false, answer(""""ok":true,"data":{"items":[]}"""))
        assertEquals(
            true,
            answer(""""ok":true,"data":{"items":[{"kind":"message","id":"b","at":"2026-12-19T11:00:00+00:00"}]}"""),
        )
    }

    @Test
    fun aSocketServesOnlyTheMainPcItWasOpenedTo() = runTest {
        val c = FakeConnector().apply { main = "a" }
        val client = client(c)
        val status = client.watch("status")
        runCurrent()
        c.receive(WELCOME)
        runCurrent()
        val watch = c.lastApp() as Watch
        c.receive("""{"type":"view","request":"${watch.request}","data":{"emergency_stop":true}}""")
        runCurrent()
        val before = c.sent.size
        c.main = "b" // a sign-in to another one, while this socket is open
        assertEquals(NOT_CONNECTED, client.call("chat.send").message)
        assertEquals(before, c.sent.size) // nothing more goes to a
        advanceTimeBy(1_100)
        runCurrent()
        assertEquals(2, c.opens)
        assertIs<Hello>(c.lastApp())
        assertEquals("b", client.target)
        assertEquals(null, status.value) // a's data is not shown as b's
        assertEquals(null, client.sealKey)
    }

    @Test
    fun aSignInWhileTheTokenIsFetchedSendsNoHelloToTheOldMainPc() = runTest {
        val c = FakeConnector().apply { main = "a" }
        val tokens = TokenSource {
            c.main = "b"
            Token("new", Long.MAX_VALUE / 4, "dev")
        }
        UiClient(c, tokens, backgroundScope).start()
        runCurrent()
        assertEquals(emptyList(), c.sent)
        advanceTimeBy(1_100)
        runCurrent()
        assertIs<Hello>(c.lastApp())
    }
}
