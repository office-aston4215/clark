package com.aston4215.clark.ui

import kotlin.test.Test
import kotlin.test.assertEquals
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Job
import kotlinx.coroutines.cancel
import kotlinx.coroutines.test.runCurrent
import kotlinx.coroutines.test.runTest

class OpRunnerTest {
    @Test
    fun writesInOrderEachWaitForTheLastAnswer() = runTest {
        val c = FakeConnector()
        val client = UiClient(c, { Token("t", Long.MAX_VALUE / 4, "dev") }, backgroundScope).also { it.start() }
        runCurrent()
        c.receive("""{"type":"welcome","seal_key":"k"}""")
        runCurrent()
        val page = CoroutineScope(coroutineContext + Job())
        val ops = OpRunner(client, page)
        val judged = mutableListOf<Pair<Int, Boolean>>()
        fun calls() = c.sent.map { uiWire.decodeFromString(AppMessage.serializer(), it) }.filterIsInstance<Call>()
        fun sent() = calls().map { it.args }
        fun answer(ok: Boolean) {
            c.receive(
                """{"type":"result","request":"${calls().last().request}","ok":$ok,"code":${if (ok) "null" else "\"refused\""},"data":{}}"""
            )
            runCurrent()
        }
        for (n in 1..4) ops.run("agent.edit", args("n" to n), inOrder = true).invokeOnCompletion { thrown ->
            judged += n to (thrown == null && ops.problem == null)
        }
        runCurrent()
        assertEquals(listOf(args("n" to 1)), sent())
        answer(ok = false) // a refusal holds up no later write
        assertEquals(listOf(args("n" to 1), args("n" to 2)), sent())
        assertEquals(true, ops.busy)
        answer(ok = true)
        assertEquals(listOf(1 to false, 2 to true), judged)
        page.cancel() // the page is left: what was pressed there is still written
        answer(ok = true)
        assertEquals((1..4).map { args("n" to it) }, sent())
        answer(ok = true)
        assertEquals(4, judged.size)
        assertEquals(false, ops.busy)
    }
}
