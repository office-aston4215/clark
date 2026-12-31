package com.aston4215.clark.ui

import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertNotNull
import kotlin.test.assertNull
import kotlinx.coroutines.test.runCurrent
import kotlinx.coroutines.test.runTest
import kotlinx.coroutines.yield

class StopSwitchTest {
    private val op = "estop.set"

    @Test
    fun aStopPressedOfflineOutlivesTheAppAndGoesOutWithItsFirstTime() = runTest {
        val store = MemoryStore()
        val first = AppRun(this)
        val pressed = StopSwitch(first.client, store, backgroundScope)
        first.drop()
        pressed.set(true)
        assertEquals(true, pressed.pending.value)
        assertNotNull(store.read("stop"))

        val run = AppRun(this)
        val stop = StopSwitch(run.client, store, backgroundScope)
        assertEquals(true, stop.pending.value)
        run.connect()
        run.drop() // the answer is lost
        assertEquals(true, stop.pending.value)
        run.reconnect()
        val sent = run.calls(op).map { it.args }
        assertEquals(listOf(sent[0], sent[0]), sent) // the same time: the first press
        run.answer(op, """"ok":true,"data":{"applied":true,"on":true}""")
        assertNull(stop.pending.value)
        assertNull(stop.problem.value)
        assertNull(store.read("stop"))
    }

    @Test
    fun aStopThatFailedGoesOutAgainAndAClearThatFailedSaysWhy() = runTest {
        val run = AppRun(this)
        val stop = StopSwitch(run.client, MemoryStore(), backgroundScope)
        run.connect()
        stop.set(true)
        runCurrent()
        run.answer(op, """"ok":false,"code":"failed","message":"estop.set failed."""")
        assertEquals(true, stop.pending.value)
        assertEquals("estop.set failed.", stop.problem.value)
        testScheduler.advanceTimeBy(5_001)
        assertEquals(2, run.calls(op).size)
        run.answer(op, """"ok":true,"data":{"applied":true,"on":true}""")
        assertNull(stop.pending.value)

        stop.set(false)
        runCurrent()
        run.answer(op, """"ok":true,"data":{"applied":false,"on":true}""")
        assertNull(stop.pending.value)
        assertEquals("A newer stop is on.", stop.problem.value)
    }

    /**
     * The answer to the first press can be read just as the next one is made, before the first delivery is cancelled.
     */
    @Test
    fun aPressMadeAsTheLastOnesAnswerArrivesIsKept() = runTest {
        for (steps in 0..8) {
            val run = AppRun(this)
            val store = MemoryStore()
            val stop = StopSwitch(run.client, store, backgroundScope)
            run.connect()
            stop.set(false)
            runCurrent()
            run.c.receive(
                """{"type":"result","request":"${run.calls(op).last().request}","ok":true,"data":{"applied":true,"on":false}}"""
            )
            repeat(steps) { yield() }
            stop.set(true)
            runCurrent()
            assertEquals(true, stop.pending.value, "after $steps steps")
            assertNotNull(store.read("stop"))
            assertEquals(listOf(false, true), run.calls(op).map { it.args.flag("on") })
        }
    }

    @Test
    fun aClearPressedWhileTheStopWaitsReplacesIt() = runTest {
        val run = AppRun(this)
        val stop = StopSwitch(run.client, MemoryStore(), backgroundScope)
        run.drop()
        stop.set(true)
        stop.set(false)
        run.reconnect()
        assertEquals(listOf(false), run.calls(op).map { it.args.flag("on") })
    }
}
