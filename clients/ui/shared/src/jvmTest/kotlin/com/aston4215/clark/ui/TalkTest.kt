package com.aston4215.clark.ui

import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertTrue

/** The small rules the chat's voice parts draw by. */
class TalkTest {
    @Test
    fun aShortTalkIsCountedInSeconds() {
        assertEquals("10 s", lasted("2026-12-20T12:40:00+09:00", "2026-12-20T12:40:10+09:00"))
        assertEquals("1 min", lasted("2026-12-20T12:40:00+09:00", "2026-12-20T12:41:10+09:00"))
        assertEquals("3 min", lasted("2026-12-20T12:40:00+09:00", "2026-12-20T12:42:40+09:00"))
    }

    @Test
    fun theFirstApprovalIsFoundInTheNewestFirstList() {
        // on screen: Thinking (lead 1), row 12:05, approval 12:04, row 12:03, approval 12:01, row 12:00
        assertEquals(4, approvalIndex(1, listOf("12:05", "12:03", "12:00"), listOf("12:01", "12:04")))
        assertEquals(0, approvalIndex(0, emptyList(), listOf("12:01")))
        // a message that was not sent (11:00) stays on top: both approvals above it
        assertEquals(1, approvalIndex(0, listOf("11:00", "12:05", "12:00"), listOf("12:01", "12:06")))
    }

    @Test
    fun theTalkSaysItsState() =
        assertEquals(
            listOf("Connecting…", "Listening", "Muted", "Clark is speaking", "Paused"),
            listOf("connecting", "listening", "muted", "speaking", "paused").map(::talkLabel),
        )

    @Test
    fun theChatNamesWhatTheToolDoes() =
        assertEquals(
            listOf(
                Doing.Thinking,
                Doing.Searching,
                Doing.Searching,
                Doing.Reading,
                Doing.Writing,
                Doing.Working,
                Doing.Working,
            ),
            listOf(null, "web_search", "WebSearch", "file_read", "calendar_create", "bash", "device_task").map(::doing),
        )

    @Test
    fun barsStandStillInSilenceAndGrowWithTheSound() {
        assertEquals(List(6) { 0.2f }, List(6) { barScale(0f, it) })
        assertTrue(
            (0..5).all {
                barScale(0.1f, it) > 0.2f && barScale(0.2f, it) > barScale(0.1f, it) && barScale(1f, it) == 1f
            }
        )
    }

    @Test
    fun theOlderSideIsTheOneToUpdate() {
        assertEquals(true, coreIsOlder("update the app (protocol 0.9.0)"))
        assertEquals(true, coreIsOlder("update the app (protocol 9)")) // counted, before 0.9.0
        assertEquals(false, coreIsOlder("update the app (protocol 1.0.1)"))
        assertEquals(false, coreIsOlder("update the app"))
    }

    @Test
    fun aCompleteMessageIsThereWithinAQuarterOfASecond() {
        // The first step runs after 50 ms; the speed holds, so all of it is out 150 ms later.
        for (length in listOf(20, 400, 100_000)) assertTrue(
            length / revealSpeed(60f, length, streaming = false) <= 0.15f + 0.001f
        )
        assertEquals(60f, revealSpeed(60f, 20, streaming = true)) // live output keeps its pace
        assertEquals(800f, revealSpeed(60f, 400, streaming = true))
    }
}
