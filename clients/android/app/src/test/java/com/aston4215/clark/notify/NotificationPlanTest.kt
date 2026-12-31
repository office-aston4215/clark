package com.aston4215.clark.notify

import com.aston4215.clark.ApprovalItem
import com.aston4215.clark.Critical
import com.aston4215.clark.Fcm
import com.aston4215.clark.NotifyState
import com.aston4215.clark.Reports
import com.aston4215.clark.wire
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertThrows
import org.junit.Assert.assertTrue
import org.junit.Test

private const val E1 = "00000000-0000-4000-8000-000000000001"
private const val E2 = "00000000-0000-4000-8000-000000000002"

private fun state(
    version: Long,
    reports: Int = 0,
    through: String? = if (reports > 0) "2026-12-09T08:3$reports:00Z" else null,
    critical: List<Critical> = emptyList(),
    core: Boolean = false,
) = NotifyState(version, Reports(reports, 0, through), critical, false, emptyList(), core, null)

private fun critical(id: String, body: String = "The front door is open") = Critical(id, body, "2026-12-09T08:30:00Z")

/** A push's data with every key the notifier sends (`push_data`), empty or zero unless given. */
internal fun pushData(vararg given: Pair<String, String>): Map<String, String> =
    mapOf(
        "version" to "7",
        "reports" to "0",
        "reports_through" to "",
        "high" to "0",
        "critical_id" to "",
        "core_down" to "0",
        "approvals" to "0",
        "stop" to "0",
        "call_id" to "",
        "call_state" to "",
    ) + given

class NotificationPlanTest {
    @Test
    fun reportsAreHeldWhileTheAppIsInFrontAndOnlyANewOnePostsAfter() {
        val held = plan(state(1, reports = 1), full = true, drawn = null, hold = true)!!
        assertEquals(Step.Cancel, held.reports)
        assertEquals(Step.Keep, plan(state(2, reports = 1), full = true, drawn = held.shown)!!.reports)
        assertEquals(Step.Draw(alert = true), plan(state(3, reports = 2), full = true, drawn = held.shown)!!.reports)
    }

    @Test
    fun firstNotifyAfterWelcomeResetsVersion() {
        val drawn = plan(state(900, reports = 1), full = true, drawn = null)!!.shown
        assertNull(plan(state(3, reports = 2), full = true, drawn = drawn))
        val reset = plan(state(3, reports = 2), full = true, drawn = drawn, first = true)!!
        assertEquals(3L, reset.shown.version)
        assertEquals(2, reset.shown.reports.count)
    }

    @Test
    fun aNewerStateReplacesTheSameNotificationsAndCountZeroCancels() {
        val first = plan(state(1, reports = 2, core = true), full = true, drawn = null)!!
        // Nothing drawn in this process: drawn without a forced alert (only a notification not shown yet sounds).
        assertEquals(
            listOf(Step.Draw(alert = false), Step.Cancel, Step.Draw(alert = false)),
            listOf(first.reports, first.critical, first.core),
        )
        val second = plan(state(2, reports = 3, core = true), full = true, drawn = first.shown)!!
        assertEquals(
            listOf(Step.Draw(alert = true), Step.Cancel, Step.Keep),
            listOf(second.reports, second.critical, second.core),
        )
        val third = plan(state(3), full = true, drawn = second.shown)!!
        assertEquals(listOf(Step.Cancel, Step.Cancel, Step.Cancel), listOf(third.reports, third.critical, third.core))
    }

    @Test
    fun anOlderVersionIsIgnoredAndAPushNeverReplacesTheSocketsFullTextOfTheSameVersion() {
        val drawn = plan(state(5, reports = 1), full = true, drawn = null)!!.shown
        assertNull(plan(state(4, reports = 9), full = true, drawn = drawn))
        assertNull(plan(state(5, reports = 1), full = false, drawn = drawn))
        assertNull(plan(state(5, reports = 1), full = true, drawn = drawn))
        // The push came first (its texts cut): the socket's full state of the same version is drawn over it.
        val pushed = plan(state(6, critical = listOf(critical(E1, "cut…"))), full = false, drawn = drawn)!!.shown
        val full = plan(state(6, critical = listOf(critical(E1, "cut, then the rest"))), full = true, drawn = pushed)!!
        assertEquals(
            Step.Draw(alert = false),
            full.critical,
        ) // same critical: the text changes, the alarm does not restart
    }

    @Test
    fun theNewestCriticalIsShownAndOnlyANewOneSoundsAgain() {
        val one = plan(state(1, critical = listOf(critical(E1))), full = true, drawn = null)!!
        assertEquals(E1, one.shown.criticalId)
        val same = plan(state(2, reports = 1, critical = listOf(critical(E1))), full = true, drawn = one.shown)!!
        assertEquals(Step.Keep, same.critical)
        val two = plan(state(3, critical = listOf(critical(E1), critical(E2))), full = true, drawn = same.shown)!!
        assertEquals(Step.Draw(alert = true), two.critical)
        assertEquals(E2, two.alarm!!.id)
        val read = plan(state(4), full = true, drawn = two.shown)!!
        assertEquals(
            Step.Cancel to null,
            read.critical to read.shown.criticalId,
        ) // read on another device: the alarm screen closes
    }

    @Test
    fun aColdStartComparesWithTheStoredDrawingSoANewCriticalSoundsAndAnOlderPushIsIgnored() {
        val before = plan(state(5, reports = 1, critical = listOf(critical(E1))), full = true, drawn = null)!!
        assertEquals(Step.Draw(alert = true), before.critical) // a new critical sounds, even with nothing drawn
        // The process dies; the next one reads what is drawn from the file.
        val saved = Saved("user-1", drawn = before.shown, read = setOf(E2))
        val restored = wire.decodeFromString(Saved.serializer(), wire.encodeToString(Saved.serializer(), saved))
        assertEquals(saved, restored)
        val push =
            plan(
                state(6, reports = 1, critical = listOf(critical(E2, "the window is open"))),
                full = false,
                drawn = restored.drawn,
            )!!
        assertEquals(Step.Draw(alert = true), push.critical)
        assertEquals(Step.Keep, push.reports)
        assertNull(plan(state(4), full = false, drawn = restored.drawn))
    }

    @Test
    fun theStoredStateHoldsNoTextAndBelongsToOneUserOnOneServer() {
        val shown =
            plan(
                    state(5, critical = listOf(critical(E1, "the owner's private text")), core = true),
                    full = true,
                    drawn = null,
                )!!
                .shown
        val stored = wire.encodeToString(Saved.serializer(), Saved("user-1", drawn = shown, read = setOf(E1)))
        assertFalse(stored, stored.contains("private"))
        val saved = Saved("user-1", drawn = shown, read = setOf(E1))
        assertEquals(saved, saved.forUser("user-1"))
        // The Main PC's former address: still the same one.
        assertEquals(
            saved.copy(url = "wss://clark.aston4215.com/devices"),
            saved
                .copy(url = "wss://clark-api.aston4215.com/devices")
                .forUser("user-1", "wss://clark.aston4215.com/devices"),
        )
        assertEquals(
            Saved("user-1", "ws://10.0.0.2/devices"),
            saved.copy(url = "ws://10.0.0.1/devices").forUser("user-1", "ws://10.0.0.2/devices"),
        )
        // Another account, or the same account on another server (versions restart there): nothing carries over.
        assertEquals(Saved("user-2"), saved.forUser("user-2"))
        assertEquals(Saved(null), saved.forUser(null))
        assertEquals(
            Saved("user-1", "wss://other.example/devices"),
            saved.forUser("user-1", "wss://other.example/devices"),
        )
    }

    @Test
    fun aPassingStoreErrorKeepsTheFilesStateAsIs() {
        val file =
            Saved("user-1", drawn = plan(state(5, reports = 1), full = true, drawn = null)!!.shown, read = setOf(E1))
        val failed = Result.failure<String?>(java.io.IOException("keystore busy"))
        assertEquals(file, working(file, failed)) // not reset: a later save writes the file's own state back
        assertNull(working(null, failed)) // no file and no user: nothing to work from may be stored
        assertEquals(Saved("user-2"), working(file, Result.success("user-2")))
        assertEquals(Saved(null), working(null, Result.success(null)))
    }

    @Test
    fun aCriticalReadHereStaysGoneWhileTheServerStillListsIt() {
        val drawn = plan(state(1, critical = listOf(critical(E1, "cut…"))), full = false, drawn = null)!!.shown
        // The welcome's notify, sent before the queued read reached the server, has E1's full text: no alarm.
        val welcome =
            plan(
                state(1, critical = listOf(critical(E1, "cut, then the rest"))),
                full = true,
                drawn = drawn,
                read = setOf(E1),
            )!!
        assertEquals(Step.Cancel, welcome.critical)
        assertNull(welcome.shown.criticalId)
        // An older unread critical under the read one comes up with its own alarm.
        val older =
            plan(
                state(2, critical = listOf(critical(E2), critical(E1))),
                full = true,
                drawn = drawn,
                read = setOf(E1),
            )!!
        assertEquals(Step.Draw(alert = true), older.critical)
        assertEquals(E2, older.alarm!!.id)
    }

    @Test
    fun readsMadeHereStayReadUntilTheServersStateNoLongerListsThem() {
        val saved = Saved("user-1", read = setOf(E1, E2))
        // The server has E2's read but not E1's, and a newer report came: E1 is kept.
        val newer = state(3, reports = 3, critical = listOf(critical(E1)))
        assertEquals(Saved("user-1", read = setOf(E1)), saved.pruned(newer))
        // Everything applied: nothing left to send.
        assertEquals(Saved("user-1"), saved.pruned(state(4)))
    }

    @Test
    fun theSocketsCopyOfAPushedReportDoesNotSoundAgain() {
        val through = "2026-12-09T08:30:00.123400Z"
        val pushed = plan(state(4, reports = 1, through = through), full = false, drawn = null)!!.shown
        val socket = plan(state(4, reports = 1, through = through), full = true, drawn = pushed)!!
        assertEquals(Step.Keep, socket.reports)
    }

    @Test
    fun aPushKeepsTheSocketsFullTextOfTheSameCritical() {
        val drawn =
            plan(state(6, critical = listOf(critical(E1, "the full text")), core = true), full = true, drawn = null)!!
                .shown
        val push =
            plan(
                state(7, reports = 1, critical = listOf(critical(E1, "the full…")), core = true),
                full = false,
                drawn = drawn,
            )!!
        assertEquals(listOf(Step.Keep, Step.Keep), listOf(push.critical, push.core))
        assertTrue(push.shown.criticalFull && push.shown.coreDown)
    }

    @Test
    fun aPushIsReadAsAStateWithItsNewestCriticalOnly() {
        val pushed =
            pushState(
                pushData(
                    "version" to "7",
                    "reports" to "2",
                    "reports_through" to "2026-12-09T08:30:00Z",
                    "high" to "1",
                    "critical_id" to E1,
                    "approvals" to "2",
                    "stop" to "1",
                )
            )
        assertEquals(7L, pushed.version)
        assertEquals(Reports(2, 1, "2026-12-09T08:30:00Z"), pushed.reports)
        assertEquals(listOf(E1 to "Critical report"), pushed.critical.map { it.id to it.body })
        assertFalse(pushed.coreDown)
        assertEquals(listOf(2, true), listOf(pushed.approvals.size, pushed.stop))
        val empty = pushState(pushData("version" to "8", "core_down" to "1"))
        assertEquals(
            listOf(Reports(0, 0, null), emptyList<Critical>(), true),
            listOf(empty.reports, empty.critical, empty.coreDown),
        )
    }

    @Test
    fun aPushWithoutAKeyBreaksTheContract() {
        assertThrows(NoSuchElementException::class.java) { pushState(pushData() - "critical_id") }
        assertEquals(emptyList<Critical>(), pushState(pushData() + ("emergency_id" to E1) + ("extra" to "1")).critical)
    }

    @Test
    fun fcmOnlyCriticalHasFixedBody() {
        val pushed = pushState(pushData("critical_id" to E1, "core_down" to "1"))
        val push = plan(pushed, full = false, drawn = null)!!
        assertEquals(Step.Draw(alert = true), push.critical)
        assertEquals("Critical report", push.alarm!!.body) // a push never shows an empty text
        val socket = plan(state(7, critical = listOf(critical(E1)), core = true), full = true, drawn = push.shown)!!
        assertEquals(
            listOf(Step.Draw(alert = false), Step.Keep),
            listOf(socket.critical, socket.core),
        ) // Core's has no text to complete
    }

    private fun full(version: Long, stop: Boolean = false, approvals: List<ApprovalItem> = emptyList()) =
        NotifyState(version, Reports(0, 0, null), emptyList(), stop, approvals, false, null)

    private fun approval(id: String, agent: String = "backup", summary: String = "delete old dumps") =
        ApprovalItem(id, agent, summary, "2026-12-12T08:00:00Z")

    private fun push(approvals: Int) = pushState(pushData("approvals" to "$approvals"))

    @Test
    fun stopDrawnAndCancelled() {
        val on = plan(full(1, stop = true), full = true, drawn = null)!!
        assertEquals(Step.Draw(alert = false), on.stop)
        assertEquals(Step.Keep, plan(full(2, stop = true), full = true, drawn = on.shown)!!.stop)
        val off = plan(full(3), full = true, drawn = on.shown)!!
        assertEquals(Step.Cancel, off.stop)
        assertEquals(Step.Draw(alert = true), plan(full(4, stop = true), full = true, drawn = off.shown)!!.stop)
    }

    @Test
    fun approvalsFromPushShowCountOnly() {
        val pushed = push(2)
        assertEquals(2, pushed.approvals.size)
        assertNull(approvalsBody(pushed.approvals)) // no agent, no summary: the title "Approvals waiting: 2" only
        val shown = plan(pushed, full = false, drawn = null)!!
        assertEquals(Step.Draw(alert = false), shown.approvals)
        assertEquals(2, shown.shown.approvals)
        val again = plan(pushed.copy(version = 8), full = false, drawn = shown.shown)!!
        assertEquals(Step.Keep, again.approvals)
    }

    @Test
    fun approvalsFromSocketShowOldestSummary() {
        val items = listOf(approval("a1"), approval("a2", "mail", "send the report"))
        assertEquals("delete old dumps", approvalsBody(items))
        assertEquals("2 approvals needed · backup", approvalsTitle(items))
        assertEquals("Approval needed", approvalsTitle(push(1).approvals)) // a push has no agent
        val pushed = plan(push(2), full = false, drawn = null)!!
        // the socket's full state over a push's: drawn again with the text, without sounding
        assertEquals(
            Step.Draw(alert = false),
            plan(full(7, approvals = items), full = true, drawn = pushed.shown)!!.approvals,
        )
        val socket = plan(full(8, approvals = items), full = true, drawn = null)!!
        // the oldest was decided and another came: the same count, a new oldest, drawn again
        val next = plan(full(9, approvals = items.drop(1) + approval("a3")), full = true, drawn = socket.shown)!!
        assertEquals(Step.Draw(alert = false), next.approvals)
        assertEquals(Step.Cancel, plan(full(10), full = true, drawn = next.shown)!!.approvals)
        assertEquals(
            Step.Draw(alert = true),
            plan(full(11, approvals = items + approval("a9")), full = true, drawn = socket.shown)!!.approvals,
        )
    }

    @Test
    fun boardTitles() { // board A-35 and A-32's words
        assertEquals("1 new report", reportsTitle(Reports(1, 0, null)))
        assertEquals("3 new reports · 2 high", reportsTitle(Reports(3, 2, null)))
        assertEquals(
            "Signed in from a new device" to "Frankfurt, just now.",
            criticalText("Signed in from a new device\nFrankfurt, just now.\n"),
        )
        assertEquals("One line" to null, criticalText("One line"))
    }

    @Test
    fun highReportsUseHighChannel() {
        assertEquals("reports_high", reportsChannel(Reports(3, 1, "2026-12-12T08:00:00Z")))
        assertEquals("reports", reportsChannel(Reports(3, 0, "2026-12-12T08:00:00Z")))
    }

    @Test
    fun fcmToStringHidesTheToken() {
        assertFalse(Fcm("secret-token").toString().contains("secret-token"))
    }
}
