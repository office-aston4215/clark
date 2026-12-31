package com.aston4215.clark

import com.aston4215.clark.link.LinkService
import com.aston4215.clark.link.Outbox
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class FormTest {
    @Test
    fun whatATalkIsAboutIsTakenOnce() {
        Form.pending = About("critical", "1") to 1_000L
        assertEquals(About("critical", "1"), Form.takeAbout(now = 10_999))
        assertNull(Form.takeAbout(now = 10_999)) // the next opening is about nothing
    }

    @Test
    fun anOldAlarmIsNotWhatALaterTalkIsAbout() {
        Form.pending = About("critical", "1") to 1_000L
        assertNull(Form.takeAbout(now = 11_000)) // its own opening never came
        assertNull("and it is forgotten", Form.takeAbout(now = 1_000))
    }

    /** The microphone opens only by the owner's act. */
    @Test
    fun anOpeningOfClarksOwnStartsNoTalk() {
        assertTrue(Form.ownerOpens(clark = false, now = 1_000))
        assertFalse("its icon, a notification, the assistant", Form.ownerOpens(clark = true, now = 1_000))
        Form.pending = About("call", "1") to 1_000L
        assertFalse("Call back stands in a notification Clark can tap", Form.ownerOpens(clark = true, now = 1_000))
        Form.pending = About("critical", "1") to 1_000L
        assertTrue(
            "an alarm bars Clark until it is read: its Confirm is the owner's",
            Form.ownerOpens(clark = true, now = 1_000),
        )
        assertFalse(Form.ownerOpens(clark = true, now = 11_000))
        Form.pending = null
    }

    @Test
    fun clarkUsesOnlyAWatchThatIsWornOpenAndQuiet() {
        assertNull(barred(worn = true, locked = false, rings = false))
        assertEquals("not_worn", barred(worn = false, locked = false, rings = false))
        assertEquals("unknown is off", "not_worn", barred(worn = null, locked = false, rings = false))
        assertEquals("not_worn", barred(worn = false, locked = true, rings = true))
        assertEquals("locked", barred(worn = true, locked = true, rings = true))
        assertEquals("a call or an alarm keeps its buttons", "busy", barred(worn = true, locked = false, rings = true))
    }

    @Test
    fun takingTheWatchOffTakesItBack() {
        var back = 0
        LinkService.takeBack = { owner ->
            assertFalse(owner)
            back++
        }
        try {
            Form.wrist(true, Outbox())
            assertEquals(listOf(true, 0), listOf(Form.worn, back))
            Form.wrist(false, Outbox())
            assertEquals(listOf(false, 1), listOf(Form.worn, back))
        } finally {
            LinkService.takeBack = null
            Form.worn = null
        }
    }
}
