package com.aston4215.clark.notify

import android.app.Notification
import android.media.AudioAttributes
import android.media.AudioManager
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class RingsTest {
    @Test
    fun eachNewRingEndsControlOnceAndBarsUntilTheLastEnds() {
        val told = mutableListOf<Boolean>()
        lateinit var ringing: Ringing
        ringing = Ringing { told += ringing.on } // by then a new start is refused already
        ringing.set("sound", false)
        assertEquals(emptyList<Boolean>(), told)
        ringing.set("sound", true)
        ringing.set("sound", true) // the same ring told again
        ringing.set("notice a", true)
        assertEquals(listOf(true, true), told)
        ringing.set("sound", false)
        assertTrue(ringing.on)
        ringing.drop("notice ") // the listener went
        assertFalse(ringing.on)
        ringing.set("sound", true) // the next ring
        assertEquals(3, told.size)
    }

    @Test
    fun aRingIsACallsOrAnAlarmsAndNoOtherSoundOrNotice() {
        assertTrue(ringSound(AudioAttributes.USAGE_NOTIFICATION_RINGTONE) && ringSound(AudioAttributes.USAGE_ALARM))
        for (usage in
            listOf(
                AudioAttributes.USAGE_MEDIA,
                AudioAttributes.USAGE_NOTIFICATION,
                AudioAttributes.USAGE_ASSISTANT,
            )) assertFalse(ringSound(usage))
        assertTrue(ringNotice(Notification.CATEGORY_CALL, true) && ringNotice(Notification.CATEGORY_ALARM, true))
        assertFalse("a call going on, an alarm to come", ringNotice(Notification.CATEGORY_CALL, false))
        assertFalse(ringNotice(Notification.CATEGORY_MESSAGE, true) || ringNotice(null, true))
    }

    @Test
    fun aCallGoingOnIsNotClarksOwnTalk() {
        assertTrue(inCall(AudioManager.MODE_IN_CALL, clarks = true))
        assertTrue(inCall(AudioManager.MODE_IN_COMMUNICATION, clarks = false))
        assertFalse(inCall(AudioManager.MODE_IN_COMMUNICATION, clarks = true))
        assertFalse(inCall(AudioManager.MODE_NORMAL, clarks = false))
    }
}
