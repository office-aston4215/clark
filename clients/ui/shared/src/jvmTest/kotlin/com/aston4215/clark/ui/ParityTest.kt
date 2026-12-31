package com.aston4215.clark.ui

import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertFalse
import kotlin.test.assertTrue

/** The prototype parity rules that are plain values. */
class ParityTest {
    @Test
    fun `the conversation is a column from 1280 and folds below`() {
        assertTrue(Layout.column(1280f))
        assertFalse(Layout.column(1279f))
    }

    @Test
    fun `the folded bar is 380 and narrows with the window, the panel at most 620`() {
        assertEquals(380f, Layout.foldWidth(1000f))
        assertEquals(440f - 60f - 32f, Layout.foldWidth(440f))
        assertEquals(620f, Layout.panelHeight(900f))
        assertEquals(464f, Layout.panelHeight(520f))
    }

    @Test
    fun `Enter sends on Windows but never with Shift or during a composition`() {
        assertTrue(sendsOnEnter(keyDown = true, enter = true, shift = false, composing = false))
        assertFalse(sendsOnEnter(keyDown = true, enter = true, shift = false, composing = true)) // Hangul syllable open
        assertFalse(sendsOnEnter(keyDown = true, enter = true, shift = true, composing = false))
        assertFalse(sendsOnEnter(keyDown = false, enter = true, shift = false, composing = false))
    }

    @Test
    fun `Hangul words are joined for display and the copy leaves without the joiner`() {
        val shown = KeepWords.join("안녕하세요 Clark")
        assertTrue(KeepWords.JOINER in shown)
        assertEquals("안녕하세요 Clark", KeepWords.strip(shown))
        assertEquals("plain text", KeepWords.join("plain text"))
    }
}
