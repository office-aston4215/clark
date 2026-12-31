package com.aston4215.clark.notify

import com.aston4215.clark.state.Fix
import com.aston4215.clark.state.PhoneLocation
import java.io.File
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

private fun msg(
    pkg: String = "com.chat",
    title: CharSequence? = "Ann",
    big: CharSequence? = null,
    text: CharSequence? = "hi",
    reply: Boolean = false,
    time: Long = 1_765_000_000_000,
    flags: Int = 0,
) = toMessage(7, "0|com.chat|1|null|10", pkg, "com.aston4215.clark", "Chat", title, big, text, time, reply, flags)

private const val R1 = "00000000-0000-4000-8000-0000000000a1"
private const val R2 = "00000000-0000-4000-8000-0000000000a2"

class PhoneNotificationsTest {
    @Test
    fun toMessageSkipsOwnPackage() {
        assertNull(msg(pkg = "com.aston4215.clark"))
        assertNotNull(msg())
    }

    @Test
    fun toMessageSkipsOngoingAndGroupSummaries() {
        assertNull(msg(flags = android.app.Notification.FLAG_ONGOING_EVENT))
        assertNull(
            msg(flags = android.app.Notification.FLAG_GROUP_SUMMARY or android.app.Notification.FLAG_AUTO_CANCEL)
        )
        assertNotNull(msg(flags = android.app.Notification.FLAG_AUTO_CANCEL))
    }

    @Test
    fun toMessageUsesBigText() {
        assertEquals("the long text", msg(big = "the long text")!!.text)
        assertEquals("hi", msg(big = null)!!.text)
        assertEquals("hi", msg(big = "")!!.text)
        val m = msg(title = null, text = null)!!
        assertEquals("", m.title)
        assertEquals("", m.text)
        assertEquals("2025-12-06T05:46:40Z", msg()!!.postedAt)
        assertEquals(7, m.seq)
        assertEquals("Chat", m.app)
    }

    @Test
    fun canReplyNeedsRemoteInput() {
        assertFalse(canReply(emptyList()))
        assertFalse(canReply(listOf(0, 0)))
        assertTrue(canReply(listOf(0, 1)))
        assertTrue(msg(reply = true)!!.canReply)
    }

    @Test
    fun locationErrorTexts() {
        val off = PhoneLocation.answer(3, "r", permitted = false, fix = null)
        assertEquals("Location permission is off on this device.", off.error)
        assertNull(off.lat)
        assertEquals("No location fix.", PhoneLocation.answer(3, "r", true, null).error)
        val ok = PhoneLocation.answer(3, "r", true, Fix(37.5, 127.0, 12.0, 1_765_000_000_000))
        assertNull(ok.error)
        assertEquals(37.5, ok.lat!!, 0.0)
        assertEquals(12.0, ok.accuracyM!!, 0.0)
        assertEquals("2025-12-06T05:46:40Z", ok.at)
        assertEquals("r", ok.request)
    }

    @Test
    fun keyIsStrippedLikeTheServer() {
        assertEquals("ab", storable("a\u0000b"))
        assertEquals("a?b", storable("a\uD800b")) // a lone surrogate: Python's encode("replace") gives "?"
        assertEquals("a😀b", storable("a😀b")) // a pair stays
    }

    @Test
    fun repeatedPostIsSkippedUntilRemoved() {
        val seen = Seen()
        val a = msg()!!
        assertTrue(seen.fresh("k", a))
        assertFalse(seen.fresh("k", a.copy(seq = 8))) // the seq is not part of the content
        assertTrue(seen.fresh("k", msg(text = "hello")!!))
        assertTrue(seen.fresh("k", msg(text = "hello", reply = true)!!))
        assertTrue(seen.fresh("k", msg(text = "hello", reply = true, time = 5)!!))
        seen.removed("k")
        assertTrue(seen.fresh("k", msg(text = "hello", reply = true, time = 5)!!))
    }

    @Test
    fun whatIsShownIsSentAgainOnlyWhenSomethingSentIsGone() {
        val shown = OnServer()
        shown.gone(setOf("a")) // the listener connected with "a" up
        assertFalse(shown.gone(setOf("a"))) // an ongoing one went: it was never sent
        shown.posted("b")
        assertTrue(shown.gone(setOf("a"))) // back to what was sent last, but "b" was sent in between
        assertFalse(shown.gone(setOf("a", "c"))) // "c" is up, its own message is on the way
        assertTrue(shown.gone(emptySet()))
        assertFalse(shown.gone(emptySet()))
    }

    @Test
    fun answeredRequestIsRecordedBeforeActing() {
        val file = File.createTempFile("answered", ".json").also { it.delete() }
        try {
            var now = 1_000L
            val log = Answered(file) { now }
            assertTrue(log.first(R1)) // recorded now, on disk, before the caller acts
            assertFalse(Answered(file) { now }.first(R1)) // a restart still knows it
            assertFalse(log.first(R1))
            assertTrue(log.first(R2))
            now += Answered.LIFE_MS + 1 // the notification's 3 days are over
            assertTrue(Answered(file) { now }.first(R1))
        } finally {
            file.delete()
            File(file.path + ".tmp").delete()
        }
    }

    @Test
    fun detailIsShortPlainText() {
        assertEquals(
            "Reply failed (IllegalStateException).",
            failed("Reply", IllegalStateException("secret " + "x".repeat(300))),
        )
    }

    @Test
    fun answeredRejectsNonUuidAndLeavesNoTemp() {
        val file = File.createTempFile("answered", ".json").also { it.delete() }
        val log = Answered(file) { 1L }
        for (bad in listOf("r1", "a b", "$R1\nx")) assertTrue(
            runCatching { log.first(bad) }.exceptionOrNull() is IllegalArgumentException
        )
        assertFalse(file.exists())
        assertFalse(File(file.path + ".tmp").exists())
    }
}
