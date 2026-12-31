package com.aston4215.clark.notify

import kotlin.math.PI
import kotlin.math.cos
import kotlin.math.sin
import kotlin.math.sqrt
import org.junit.Assert.assertTrue
import org.junit.Test

/** The Prototype's tone: 853 + 960 Hz, one second that loops without a click. */
class AlarmToneTest {
    private fun power(data: ShortArray, hz: Int): Double {
        var re = 0.0
        var im = 0.0
        data.forEachIndexed { n, s ->
            re += s * cos(2 * PI * hz * n / AlarmTone.RATE)
            im += s * sin(2 * PI * hz * n / AlarmTone.RATE)
        }
        return sqrt(re * re + im * im) / data.size
    }

    @Test
    fun soundsTheTwoAttentionTones() {
        val data = AlarmTone.buffer()
        assertTrue(data.size == AlarmTone.RATE)
        assertTrue(power(data, 853) > 5000 && power(data, 960) > 5000)
        assertTrue(power(data, 1000) < 1)
        assertTrue(data[0].toInt() == 0) // whole cycles per second: the loop starts where the last sample leads
    }
}
