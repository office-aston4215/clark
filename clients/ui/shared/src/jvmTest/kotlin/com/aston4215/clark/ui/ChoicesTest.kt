package com.aston4215.clark.ui

import kotlin.test.Test
import kotlin.test.assertEquals

class ChoicesTest {
    @Test
    fun aLengthIsSaidInTheLargestWholeUnit() {
        val all = listOf(TimeUnit.Minutes, TimeUnit.Hours, TimeUnit.Days)
        assertEquals(90 to TimeUnit.Minutes, spanOf(5400, all))
        assertEquals(2 to TimeUnit.Hours, spanOf(7200, all))
        assertEquals(1 to TimeUnit.Days, spanOf(86400, all))
        assertEquals(0 to TimeUnit.Minutes, spanOf(0, all))
    }

    @Test
    fun onlyDigitsAreKept() {
        assertEquals("120", wholeDigits("1a2.0", 4))
        assertEquals("1234", wholeDigits("12345", 4))
    }

    @Test
    fun aClockTimeIsReadOnlyWhenItExists() {
        assertEquals(9 to 5, clockParts("09:05"))
        assertEquals(null, clockParts("24:00"))
        assertEquals(null, clockParts("9:5"))
        assertEquals(null, clockParts(null))
    }
}
