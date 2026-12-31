package com.aston4215.clark.notify

import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class BuzzTest {
    @Test
    fun stopsOnlyWithTheLastWhoAsked() {
        assertFalse("a state without an alarm, before any ring", Buzz.last("alarm"))
        Buzz.by += "ring"
        assertFalse("a state without an alarm, during a ring", Buzz.last("alarm"))
        Buzz.by += "alarm"
        assertFalse("answered, the alarm is not read", Buzz.last("ring"))
        assertTrue(Buzz.last("alarm"))
        assertFalse(Buzz.last("alarm"))
    }
}
