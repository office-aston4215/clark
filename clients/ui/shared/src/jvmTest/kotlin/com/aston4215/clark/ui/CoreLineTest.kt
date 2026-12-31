package com.aston4215.clark.ui

import kotlin.test.Test
import kotlin.test.assertEquals

class CoreLineTest {
    private fun core(state: String, working: Boolean = false) = args("state" to state, "working" to working)

    private val on = Connection.Connected
    private val off = Connection.Closed(1006, "gone")

    @Test
    fun theLineSaysOnlyWhatIsKnown() {
        assertEquals(
            listOf("Online", "Working", "Not running", "Stopped", "Connecting…"),
            listOf(core("up"), core("up", working = true), core("down"), core("stopped"), null).map {
                coreLine(on, it)
            },
        )
        assertEquals("Not connected", coreLine(off, core("up"))) // what it was before is not what it is
        assertEquals("Update needed", coreLine(Connection.Closed(OUTDATED, ""), core("up")))
        assertEquals("Stopping… not confirmed", coreLine(off, core("up"), pending = true))
        assertEquals("Resuming… not confirmed", coreLine(on, core("stopped"), pending = false))
    }

    @Test
    fun redIsForAKnownFault() {
        assertEquals(
            listOf(C.ok, C.danger, C.danger, C.fg4),
            listOf(
                coreDot(on, core("up")),
                coreDot(on, core("down")),
                coreDot(on, core("stopped")),
                coreDot(off, core("up")),
            ),
        )
    }

    @Test
    fun theOrbIsTheAgentsPagesWhileCoreIsUpAndClaimsNothingElse() {
        fun clark(state: String, problems: String = "") =
            clarkNow(
                jsonObject(
                    """{"agents": [{"slug": "mail", "state": "running"},
            {"slug": "clark", "core": true, "state": "$state", "problems": [$problems]}]}"""
                ),
                emptyMap(),
            )
        assertEquals(
            listOf(OrbState.Running, OrbState.NeedsYou, OrbState.Idle, OrbState.Problem),
            listOf(clark("running"), clark("needs_you"), clark("idle"), clark("running", "\"no usable key\"")).map {
                coreOrb(on, core("up"), it)
            },
        )
        val busy = clark("running")
        assertEquals(
            listOf(OrbState.Off, OrbState.Problem, OrbState.Off, OrbState.Off),
            listOf(core("stopped"), core("down"), core("unknown"), null).map { coreOrb(on, it, busy) },
        )
        assertEquals(OrbState.Off, coreOrb(off, core("up"), busy))
        assertEquals(
            listOf(OrbState.Running, OrbState.Idle),
            listOf(true, false).map { coreOrb(on, core("up", it), null) },
        ) // the view not here yet
        assertEquals(
            null,
            clarkNow(jsonObject("""{"agents": [{"core": true}]}"""), mapOf("agents" to ViewError("", 1))),
        )
    }

    @Test
    fun aFeedThatCannotBeReadSaysNothingAboutNow() {
        val feed = FeedSnapshot(state = jsonObject("""{"core": {"state": "up"}}"""))
        assertEquals("Online", coreLine(on, coreNow(feed, emptyMap())))
        val unread = coreNow(feed, mapOf("feed" to ViewError("Clark's database is not answering.", 1)))
        assertEquals("Unknown" to C.warn, coreLine(on, unread) to coreDot(on, unread))
    }
}
