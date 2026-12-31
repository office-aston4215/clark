package com.aston4215.clark.ui

import kotlin.test.Test
import kotlin.test.assertEquals
import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.test.runCurrent
import kotlinx.coroutines.test.runTest
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.jsonObject

class AgentsPageTest {
    private fun obj(text: String) = Json.parseToJsonElement(text).jsonObject

    @Test
    fun eachChangeWritesOnlyItsOwnPermission() {
        val base = obj("""{"google_accounts":["a@x.com"],"device_paths":{"d1":["/a"]},"bash":true,"memory":"read"}""")
        assertEquals(
            obj(
                """{"google_accounts":["a@x.com"],"device_paths":{"d1":["/a"]},"bash":true,"memory":"read","mcp":["github"]}"""
            ),
            listPerm(base, "mcp", "github", true),
        )
        assertEquals(
            listPerm(base, "mcp", "github", true),
            listPerm(listPerm(base, "mcp", "github", true), "mcp", "github", true),
        ) // no twice
        assertEquals(
            obj("""{"device_paths":{"d1":["/a"]},"bash":true,"memory":"read"}"""),
            listPerm(base, "google_accounts", "a@x.com", false),
        )
        assertEquals(
            obj("""{"google_accounts":["a@x.com"],"device_paths":{"d1":["/a"]},"memory":"read"}"""),
            withPerm(base, "bash", JsonPrimitive(false)),
        )
        assertEquals(
            obj("""{"google_accounts":["a@x.com"],"device_paths":{"d1":["/a"]},"bash":true}"""),
            withPerm(base, "memory", null),
        )
        assertEquals(
            obj("""{"d1":["/a","/b"],"d2":["/c"]}"""),
            devicePathPerm(devicePathPerm(base, "d1", "/b", true), "d2", "/c", true).obj("device_paths"),
        )
        assertEquals(
            null,
            devicePathPerm(base, "d1", "/a", false)["device_paths"],
        ) // the last folder takes the key with it
        assertEquals(
            obj("""{"paths":["D:\\a, b"]}"""),
            listPerm(null, "paths", "D:\\a, b", true),
        ) // a comma stays in the value
        assertEquals(
            obj("""{"memory":"read","oversee":"team"}"""),
            withPerm(obj("""{"memory":"read"}"""), "oversee", JsonPrimitive("team")),
        )
        assertEquals(
            obj("""{"memory":"read"}"""),
            withPerm(obj("""{"memory":"read","oversee":"all"}"""), "oversee", null),
        )
    }

    @Test
    fun namesAndNumbersAsTheBoardsWriteThem() {
        assertEquals("Claude Sonnet 5.5", modelName("anthropic/claude-sonnet-5-5"))
        assertEquals("Opus 5.5", modelName("anthropic/claude-opus-5-5", short = true))
        assertEquals("Local", modelName("local/kokoro", short = true))
        assertEquals("GPT 5.2", modelName("openai/gpt-5.2"))
        assertEquals("18.2M", tokens(18_234_000))
        assertEquals("200.0K", tokens(200_000))
        assertEquals("travel-plans", slugOf(" Travel plans! "))
    }

    @Test
    fun anAgentsStateSaysWhyItDoesNotWork() {
        assertEquals("No model", agentLook("no_model").word)
        assertEquals("Queued", agentLook("queued").word)
        val until = "2026-12-22T05:02:00Z"
        assertEquals("Limited until ${shortWhen(until)}", agentLook("limited", until = until).word)
        assertEquals("Problem", agentLook("running", problem = true).word)
        assertEquals("Off", agentLook("off", problem = true).word) // as its orb
    }

    @Test
    fun anApprovalSaysItsWholeState() {
        fun word(state: String) = approvalLook(obj("""{"state":"$state","decided_at":"2026-12-22T05:02:00Z"}""")).word
        assertEquals(
            listOf("Waiting", "Approved", "Declined", "Outcome unknown"),
            listOf("pending", "executed", "denied", "outcome_unknown").map(::word),
        )
    }

    @Test
    fun oneIsNotAPlural() {
        assertEquals("1 agent · 0 teams", agentCounts(obj("""{"agents":[{}],"groups":[]}""")))
    }

    @Test
    fun aCallSaysWhatBecameOfIt() {
        assertEquals("running", callOutcome(obj("""{"finished_at":null,"outcome":null}"""), null))
        assertEquals(
            "2 found",
            callOutcome(obj("""{"finished_at":"x","outcome":{"ok":true,"output":"2 found\nmore"}}"""), null),
        )
        assertEquals(
            "failed: no such file",
            callOutcome(obj("""{"finished_at":"x","outcome":{"ok":false,"output":"no such file"}}"""), "no such file"),
        )
        assertEquals(
            "outcome unknown",
            callOutcome(obj("""{"finished_at":"x","outcome":{"state":"outcome_unknown"}}"""), null),
        )
        assertEquals("no outcome recorded", callOutcome(null, null))
        assertEquals("done", callOutcome(null, "done"))
    }

    @Test
    fun aChildTaskFollowsItsParent() {
        val tasks =
            listOf(
                obj("""{"id":"a"}"""),
                obj("""{"id":"c","parent":"b"}"""),
                obj("""{"id":"b","parent":"a"}"""),
                obj("""{"id":"d","parent":"gone"}"""),
            )
        assertEquals(listOf("a" to 0, "b" to 1, "c" to 2, "d" to 0), taskTree(tasks).map { (t, d) -> t.str("id") to d })
    }

    @Test
    fun theFirstPageIsReadAgainOverTheRowsShown() {
        val had = listOf(obj("""{"id":"b","state":"open"}"""), obj("""{"id":"a"}"""))
        assertEquals(
            listOf("c" to null, "b" to "done", "a" to null),
            newestFirst(listOf(obj("""{"id":"c"}"""), obj("""{"id":"b","state":"done"}""")), had).map {
                it.str("id") to it.str("state")
            },
        )
        // more than a page is new: the rows shown lie behind a gap that "Older" could not reach, so they go
        val full = (1..Pages.PAGE).map { obj("""{"id":"n$it"}""") }
        assertEquals(full, newestFirst(full, had))
        assertEquals(true, gapBehind(full, had))
        assertEquals(false, gapBehind(full.drop(1) + had.first(), had))
        assertEquals(false, gapBehind(full.drop(1), had))
    }

    @Test
    fun aHeartbeatIsNoReasonToReadAgain() {
        fun v(beat: String, state: String) =
            obj("""{"agent":{"approvals_seen":1},"tasks":[{"id":"t","state":"$state","heartbeat_at":"$beat"}]}""")
        assertEquals(workStamp(v("1", "running")), workStamp(v("2", "running")))
        kotlin.test.assertNotEquals(workStamp(v("1", "running")), workStamp(v("1", "done")))
    }

    @Test
    fun whoDecidedIsInWords() {
        assertEquals("Watch", via(obj("""{"decided_via":"wear"}""")))
        assertEquals("Voice", via(obj("""{"decided_via":"voice"}""")))
        assertEquals("Task cancelled", via(obj("""{"decided_via":"cli"}""")))
    }

    @Test
    fun aTokenWebhookIsNotCalledSigned() {
        assertEquals(true, "X-Clark-Token" in secretText("token") && "sign" !in secretText("token"))
        assertEquals(true, "X-Clark-Signature" in secretText("hmac"))
    }

    @OptIn(ExperimentalCoroutinesApi::class)
    @Test
    fun aChangeDuringAReadIsReadOnceItEnds() = runTest {
        val c = FakeConnector()
        val client = UiClient(c, { Token("t", Long.MAX_VALUE / 4, "dev") }, backgroundScope).also { it.start() }
        runCurrent()
        c.receive("""{"type":"welcome","seal_key":"k"}""")
        runCurrent()
        fun calls() = c.sent.map { uiWire.decodeFromString(AppMessage.serializer(), it) }.filterIsInstance<Call>()
        fun answer(ok: Boolean) {
            c.receive(
                """{"type":"result","request":"${calls().last().request}","ok":$ok,"code":${if (ok) "null" else "\"refused\""},"data":{"approvals":[]}}"""
            )
            runCurrent()
        }
        fun pages() = Pages(OpRunner(client, this), "approvals.page", args(), "approvals", "created_at")
        /** A first read (or "Older") in flight: a second click, then a change of the work. */
        fun Pages.readWithAChange() {
            load()
            runCurrent()
            val asked = calls().size
            load() // asks for nothing
            refresh() // waits
            runCurrent()
            assertEquals(asked, calls().size)
        }
        // the read on the work's change is one too: nothing is sent beside it, so no older answer can land last
        val read = pages()
        read.load()
        runCurrent()
        answer(true)
        for (ok in listOf(true, false)) {
            read.refresh()
            runCurrent()
            val asked = calls().size
            read.refresh()
            read.refresh()
            read.load()
            runCurrent()
            assertEquals(asked, calls().size)
            answer(ok)
            assertEquals(asked + 1, calls().size)
            answer(ok)
            assertEquals(asked + 1, calls().size)
        }
        for (ok in listOf(true, false)) {
            val pages = pages()
            pages.readWithAChange()
            val asked = calls().size
            answer(ok)
            assertEquals(asked + 1, calls().size) // one more read
            answer(ok)
            assertEquals(asked + 1, calls().size) // and no loop, refused or not
        }
    }
}
