package com.aston4215.clark.ui

import kotlin.test.Test
import kotlin.test.assertEquals
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.jsonObject

/** Tool calls in words, and what the Agents page makes of the tool list and a draft. */
class ToolWordsTest {
    private fun obj(text: String) = Json.parseToJsonElement(text).jsonObject

    @Test
    fun aCallIsASentence() {
        val mail = obj("""{"to":"minsu@acme.com","subject":"Re: contract","body":"Hi"}""")
        assertEquals("Send email to minsu@acme.com", toolSentence("gmail_send", mail))
        assertEquals("Sent email to minsu@acme.com", toolSentence("gmail_send", mail, done = true))
        assertEquals("Delete a file named a.txt", toolSentence("file_delete", obj("""{"path":"D:\\x\\a.txt"}""")))
        assertEquals("Read an email", toolSentence("gmail_read", null))
        assertEquals("Create page in Notion", toolSentence("mcp.notion.create-page", EMPTY))
        assertEquals("Create page in Notion", toolSentence("mcp__notion__create_page", EMPTY))
        assertEquals("new_tool", toolSentence("new_tool", EMPTY)) // one without words keeps its own name
        assertEquals("Other", toolService("new_tool"))
    }

    @Test
    fun whatAnAgentWroteCannotTurnOrStretchTheSentence() {
        val rm = obj("""{"command":"del \u202Etxt.exe\nformat ${"x".repeat(100)}"}""")
        val said = toolSentence("bash", rm)
        assertEquals("Run a command “del txt.exe format x", said.take(35))
        assertEquals(true, said.length < 80 && said.endsWith("…"), said)
    }

    @Test
    fun aSummaryKeepsEveryArgument() {
        val summary = """gmail_send: {"to": "a@b.c", "cc": "boss@b.c", "body": "Hi\nthere"}"""
        assertEquals("Send email to a@b.c", summarySentence(summary))
        assertEquals("Send email to a@b.c\nTo: a@b.c\nCc: boss@b.c\nHi\nthere", summaryText(summary))
        for (other in listOf("delete old dumps", "note: not json", "bash: [1]")) {
            assertEquals(other, summarySentence(other))
            assertEquals(other, summaryText(other))
        }
    }

    @Test
    fun aDecisionSaysWhatWasDoneOnlyWhenItWas() {
        val row =
            """"tool":"gmail_send","args":{"to":"a@b.c"},"decided_via":"android","decided_at":"2026-12-20T10:15:00Z""""
        assertEquals("Sent email to a@b.c", decidedWords(obj("""{"state":"executed",$row}""")).first)
        assertEquals("Send email to a@b.c", decidedWords(obj("""{"state":"denied",$row}""")).first)
        assertEquals("Send email to a@b.c", decidedWords(obj("""{"state":"failed",$row}""")).first)
        assertEquals("Declined · Phone", decidedWords(obj("""{"state":"denied",$row}""")).second.take(16))
    }

    @Test
    fun thePolicyOffersWhatTheAgentHasAndKeepsWhatIsRequired() {
        fun tool(name: String, held: Boolean) = obj("""{"name":"$name","effect":true,"held":$held}""")
        val tools = listOf(tool("gmail_send", true), tool("bash", false), tool("mcp.notion.create", false))
        assertEquals(listOf("gmail_send", "gone"), policyPills(tools, listOf("gone")))
        assertEquals(listOf("gmail_send", "bash"), policyPills(tools, listOf("bash")))
        assertEquals(listOf("gmail_send", "bash"), policyPills(tools, emptyList(), anyway = true))
        assertEquals(listOf("Gmail"), policyGroups(tools, "send EMAIL").map { it.first })
        assertEquals(listOf("Notion"), policyGroups(tools, "mcp.notion").map { it.first })
    }

    @Test
    fun aDraftsTriggersBringThePermissionsTheyNeed() {
        val triggers =
            listOf(
                obj("""{"kind":"gmail","spec":{"account":"me@x.com"}}"""),
                obj("""{"kind":"file_watch","spec":{"folder":"D:\\In"}}"""),
                obj("""{"kind":"health","spec":{"kind":"steps"}}"""),
                obj("""{"kind":"schedule","spec":{"cron":"0 9 * * *"}}"""),
            )
        assertEquals(
            obj("""{"google_accounts":["me@x.com"],"paths":["D:\\In"],"health":true}"""),
            triggerNeeds(null, triggers),
        )
        assertEquals(null, triggerNeeds(null, triggers.takeLast(1)))
        val granted = triggerNeeds(null, triggers)!!
        assertEquals(listOf(null, null, null, null), triggers.map { triggerLacks(granted, it) })
        assertEquals(3, triggers.count { triggerLacks(EMPTY, it) != null })
        val phone = obj("""{"kind":"notification","spec":{}}""")
        assertEquals("Requires a phone under Device use", triggerLacks(granted, phone))
        assertEquals(null, triggerLacks(listPerm(granted, "devices", "d1", true), phone))
    }

    @Test
    fun copiedPermissionsKeepWhatTheFormAdds() {
        val from = obj("""{"paths":["D:\\a"],"memory":"read"}""")
        val form = withPerm(listPerm(null, "paths", "D:\\b", true), "web", JsonPrimitive(true))
        assertEquals(obj("""{"paths":["D:\\a","D:\\b"],"memory":"read","web":true}"""), copied(from, form))
        assertEquals(form, copied(null, form))
    }
}
