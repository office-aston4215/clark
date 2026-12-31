package com.aston4215.clark.ui

import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertTrue

class PhoneSetupTest {
    @Test
    fun youAreSetOnlyWhenNothingIsMissing() {
        fun perm(title: String, allowed: Boolean) = PhonePerm(title, "", allowed)
        assertEquals("You are set", setWords("Galaxy", listOf(perm("Files", true))).first)
        val (title, text) =
            setWords("Galaxy", listOf(perm("Files", true), perm("Location", false), perm("Microphone", false)))
        assertEquals("Signed in, 2 permissions missing", title)
        assertTrue("later" in text && "Clark stop" in text)
    }
}
