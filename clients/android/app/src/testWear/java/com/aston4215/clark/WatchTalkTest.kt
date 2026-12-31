package com.aston4215.clark

import com.aston4215.clark.voice.CallShown
import com.aston4215.clark.voice.Talking
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class WatchTalkTest {
    private fun talk(id: String = "a", call: String? = null, muted: Boolean = false, moved: String? = null) =
        Talking(id, call, 0, "listening", muted, null, moved)

    @Test
    fun aMicrophoneNoScreenShowsIsUnseen() {
        assertTrue(unseen(talk(), call = null, screen = false))
        assertTrue("a ringing call is not this talk's screen", unseen(talk(), call = "c", screen = false))
        assertTrue("its call is gone", unseen(talk(call = "c"), call = null, screen = false))
        assertFalse(unseen(talk(), call = null, screen = true))
        assertFalse(
            "a call goes on without its screen, as on a phone",
            unseen(talk(call = "c"), call = "c", screen = false),
        )
        assertFalse("heard on another device", unseen(talk(moved = "Phone"), call = null, screen = false))
        assertFalse(unseen(null, call = null, screen = false))
    }

    @Test
    fun anAlarmConfirmedInACallIsTold() {
        val alarm = About("critical", "1")
        val call = CallShown("c", answered = true, since = null, speaker = false, bluetooth = null)
        assertEquals(alarm, besideCall(call, alarm))
        assertEquals(
            "a ringing call has no talk to tell, and no microphone opens",
            null,
            besideCall(call.copy(answered = false), alarm),
        )
    }

    private val sent = mutableListOf<Boolean>()
    private val mute = PageMute { sent += it }

    @Test
    fun settingsMutesAndTheTalkComesBackAsTheOwnerLeftIt() {
        mute.show(false, talk())
        mute.show(true, talk())
        assertEquals(listOf(true), sent)
        mute.show(true, talk(muted = true))
        mute.show(false, talk(muted = true))
        assertEquals("not muted by hand", listOf(true, false), sent)

        mute.show(false, talk(muted = false))
        mute.show(false, talk(muted = true)) // by hand
        sent.clear()
        mute.show(true, talk(muted = true))
        mute.show(false, talk(muted = true))
        assertEquals("muted by hand stays muted", listOf(true), sent)
    }

    @Test
    fun aTalkThatOpensOrIsUnmutedUnderSettingsIsMuted() {
        mute.show(false, talk("a", muted = true)) // by hand, in an earlier talk
        mute.show(true, null)
        mute.show(true, talk("b"))
        assertEquals(listOf(true), sent)
        mute.show(true, talk("b", muted = true))
        mute.show(true, talk("b", muted = false)) // Unmute on its notification
        assertEquals(listOf(true, true), sent)
        mute.show(false, talk("b", muted = true))
        assertEquals("the new talk was never muted by hand", false, sent.last())
    }
}
