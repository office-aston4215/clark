package com.aston4215.clark.ui

import kotlin.test.Test
import kotlin.test.assertEquals

class DraftTest {
    @Test
    fun aViewOlderThanAWriteOnItsWayIsNotShown() {
        val d = Draft("")
        d.write("A")
        d.write("AB")
        d.done(true)
        d.view("A") // the first write's view, while the second is on its way
        assertEquals("AB", d.shown)
        d.write(d.shown + "C")
        d.done(true)
        d.done(true)
        assertEquals("ABC", d.shown)
        d.view("ABCD") // nothing pending: another device's change
        assertEquals("ABCD", d.shown)
    }

    @Test
    fun aRefusedWriteGoesBackToWhatTheViewHolds() {
        val d = Draft("A")
        d.write("AB")
        d.done(false)
        assertEquals("A", d.shown)
        d.write("AC")
        d.write("ACD")
        d.done(false)
        assertEquals("ACD", d.shown) // one is still on its way
        d.view("ACD")
        d.done(true)
        assertEquals("ACD", d.shown)
    }

    @Test
    fun itIsSavingUntilTheLastWriteIsAnswered() {
        val d = Draft(false)
        assertEquals(false, d.saving)
        d.write(true)
        d.write(false)
        d.done(true)
        assertEquals(true, d.saving)
        d.done(false)
        assertEquals(false to false, d.saving to d.shown)
    }
}
