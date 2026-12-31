package com.aston4215.clark.ui

import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertNull
import kotlin.test.assertTrue
import kotlinx.coroutines.test.TestScope
import kotlinx.coroutines.test.runCurrent
import kotlinx.coroutines.test.runTest

/** A client over a [FakeConnector], as one run of an app. */
internal class AppRun(private val scope: TestScope) {
    val c = FakeConnector()
    val client = UiClient(c, { Token("t", Long.MAX_VALUE / 4, "dev") }, scope.backgroundScope).also { it.start() }

    fun connect() {
        scope.runCurrent()
        c.receive("""{"type":"welcome","seal_key":"k"}""")
        scope.runCurrent()
    }

    fun drop() {
        scope.runCurrent()
        c.close(1006, "gone")
        scope.runCurrent()
    }

    fun reconnect() {
        scope.testScheduler.advanceTimeBy(2_001)
        connect()
    }

    fun calls(op: String) =
        c.sent
            .map { uiWire.decodeFromString(AppMessage.serializer(), it) }
            .filterIsInstance<Call>()
            .filter { it.op == op }

    fun answer(op: String, body: String) {
        c.receive("""{"type":"result","request":"${calls(op).last().request}",$body}""")
        scope.runCurrent()
    }
}

class ChatStateTest {
    @Test
    fun aMessageWrittenOfflineOutlivesTheAppAndIsSentUnderOneId() = runTest {
        val store = MemoryStore()
        val first = AppRun(this)
        val before = ChatState(first.client, backgroundScope, store)
        first.drop()
        before.send("hello")
        val id = before.outbox.single().str("id")
        assertTrue(before.outbox.single().flag("waits"))

        val next = AppRun(this) // the app was closed and opened again
        val chat = ChatState(next.client, backgroundScope, store)
        next.connect()
        assertEquals(args("id" to id, "body" to "hello"), next.calls("chat.send").single().args)
        next.drop() // the answer is lost: it may have arrived, and the same id tells
        assertTrue(chat.outbox.single().flag("waits"))
        next.reconnect()
        assertEquals(listOf(id, id), next.calls("chat.send").map { it.args.str("id") })
        next.answer("chat.send", """"ok":true,"data":{"id":"$id"}""")
        assertTrue(chat.outbox.single().flag("sent"))
        chat.settle(listOf(args("id" to id)))
        assertTrue(chat.outbox.isEmpty())
        assertNull(store.read("outbox"))
    }

    @Test
    fun aRefusedMessageStaysWithItsReasonUntilItIsRemoved() = runTest {
        val store = MemoryStore()
        val run = AppRun(this)
        val chat = ChatState(run.client, backgroundScope, store)
        run.connect()
        chat.send("hello")
        runCurrent()
        run.answer("chat.send", """"ok":false,"code":"refused","message":"no"""")
        assertEquals("No.", ChatState(run.client, backgroundScope, store).outbox.single().str("refused"))
        chat.remove(chat.outbox.single())
        assertNull(store.read("outbox"))
    }

    @Test
    fun whatWaitsForOneMainPcIsNotSentToAnother() = runTest {
        val store = MemoryStore()
        val run = AppRun(this)
        run.c.main = "a"
        val chat = ChatState(run.client, backgroundScope, store)
        val stop = StopSwitch(run.client, store, backgroundScope)
        run.connect()
        run.drop()
        chat.send("for a")
        stop.set(true)
        run.c.main = "b"
        run.reconnect()
        assertEquals(emptyList(), run.calls("chat.send") + run.calls("estop.set"))
        assertTrue(chat.outbox.isEmpty())
        assertNull(stop.pending.value)
        assertNull(store.read("outbox") ?: store.read("stop"))
    }
}
