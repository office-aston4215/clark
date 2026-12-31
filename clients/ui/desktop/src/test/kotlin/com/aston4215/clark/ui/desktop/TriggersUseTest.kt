package com.aston4215.clark.ui.desktop

import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.ui.ExperimentalComposeUiApi
import androidx.compose.ui.ImageComposeScene
import androidx.compose.ui.InternalComposeUiApi
import androidx.compose.ui.Modifier
import androidx.compose.ui.semantics.SemanticsActions
import androidx.compose.ui.semantics.SemanticsNode
import androidx.compose.ui.semantics.SemanticsProperties
import androidx.compose.ui.semantics.getOrNull
import androidx.compose.ui.text.AnnotatedString
import com.aston4215.clark.ui.AgentsScreen
import com.aston4215.clark.ui.C
import com.aston4215.clark.ui.ClarkTheme
import com.aston4215.clark.ui.LocalMenuButton
import com.aston4215.clark.ui.LocalShell
import com.aston4215.clark.ui.Shell
import kotlin.test.Test
import kotlin.test.assertEquals
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.jsonPrimitive
import org.junit.Assume.assumeTrue

/** An Agent's triggers, added and edited: what each form sends. Its pictures are in `build/shots/triggers-*.png`. */
@OptIn(ExperimentalComposeUiApi::class, InternalComposeUiApi::class)
class TriggersUseTest {
    private val stored =
        listOf(
            """{"id":"t2","kind":"schedule","spec":{"cron":"0 9 * * 1-5","timezone":"Asia/Seoul"},"next":"2026-12-21T09:00:00+09:00","week":[1,1,1,1,1,0,0]}""",
            """{"id":"t1","kind":"gmail","spec":{"account":"me@gmail.com","label":"INBOX","from":["minsu@acme.com"]},"last":"2026-12-20T14:05:00+09:00","week":[14,12,16,3,2,21,18]}""",
            """{"id":"t4","kind":"device","spec":{"field":"place","value":"Gym","on":"enter","between":["07:00","10:30"],"timezone":"Asia/Seoul"},"note":"Read the plan aloud","by":"clark","week":[0,1,0,1,0,0,0]}""",
            """{"id":"t5","kind":"health","spec":{"kind":"heart_rate","above":120,"for_minutes":10},"problem":"The watch has sent no heart rate for 2 days.","week":[0,0,0,0,0,0,0]}""",
            """{"id":"t3","kind":"webhook","spec":{"auth":"hmac"},"url":"https://clark-ui.example.com/w/mail-7f2c","enabled":false,"week":[0,0,0,0,0,0,0]}""",
            """{"id":"t6","kind":"manual","spec":{},"week":[0,0,0,0,0,0,1]}""",
            """{"id":"t7","kind":"schedule","spec":{"cron":"0 9 L * *","timezone":"Asia/Seoul"},"next":"2026-12-31T09:00:00+09:00","week":[0,0,0,0,0,0,0]}""",
        )

    /** The Agent with these triggers and, when [granted], every permission a form asks for. */
    private fun fixtures(granted: Boolean = true) =
        Fixtures(
            edit = { name, text ->
                if (name != "agent@mail") text
                else {
                    val rows =
                        stored.joinToString(",") { it.replace("\"spec\"", "\"line\":\"\",\"spec\"").let(::whole) }
                    text
                        .replaceFirst("\"triggers\": [", "\"triggers\": [$rows], \"unused\": [")
                        .replace(
                            "\"web\": true,",
                            if (granted)
                                "\"web\": true, \"health\": true, \"devices\": [\"d2\"], \"mcp\": [\"tracker\"],"
                            else "\"web\": true,",
                        )
                }
            }
        )

    private fun whole(row: String): String {
        val o = Json.parseToJsonElement(row) as JsonObject
        val defaults = Json.parseToJsonElement("""{"enabled":true,"problem":null,"url":null,"last":null,"next":null}""")
        return JsonObject((defaults as JsonObject) + o).toString()
    }

    private fun ImageComposeScene.nodes(): List<SemanticsNode> = semanticsOwners.flatMap {
        all(it.unmergedRootSemanticsNode)
    }

    private fun all(n: SemanticsNode): List<SemanticsNode> = listOf(n) + n.children.flatMap(::all)

    private fun SemanticsNode.says(text: String) =
        config.getOrNull(SemanticsProperties.Text)?.any { it.text == text } == true ||
            config.getOrNull(SemanticsProperties.ContentDescription)?.contains(text) == true

    /** Presses the smallest thing that can be pressed and holds [text]; of several, the last (a dialog is on top). */
    private fun ImageComposeScene.tap(text: String) {
        val hit =
            nodes().filter { n -> n.config.getOrNull(SemanticsActions.OnClick) != null && all(n).any { it.says(text) } }
        val node = hit.filter { n -> n.children.flatMap(::all).none { it in hit } }.lastOrNull() ?: error("no '$text'")
        node.config[SemanticsActions.OnClick].action!!.invoke()
    }

    /** Types over the [n]th of the fields named [label] by their description, or every field when it is null. */
    private fun ImageComposeScene.write(text: String, label: String?, n: Int = 0) {
        val fields =
            nodes().filter {
                it.config.getOrNull(SemanticsActions.SetText) != null && (label == null || it.says(label))
            }
        fields[n].config[SemanticsActions.SetText].action!!.invoke(AnnotatedString(text))
    }

    private fun use(
        name: String,
        phone: Boolean = false,
        fixtures: Fixtures = fixtures(),
        height: Int = if (phone) 844 else 900,
        act: suspend (ImageComposeScene, suspend (String?) -> Unit) -> Unit = { _, _ -> },
    ): Fixtures {
        shot("triggers-$name", if (phone) 390 else 948, height, 1500, fixtures, act) { client ->
            ClarkTheme {
                CompositionLocalProvider(
                    LocalShell provides Shell(client, client.watch("status"), !phone, {}, emptyList(), { true }),
                    LocalMenuButton provides if (phone) ({}) else null,
                ) {
                    Box(Modifier.fillMaxSize().background(C.bg)) { AgentsScreen(client, "mail", 3) }
                }
            }
        }
        return fixtures
    }

    private fun Fixtures.sent(op: String) =
        calls.filter { it["op"]?.jsonPrimitive?.content == op }.map { (it["args"] as JsonObject).toString() }

    /** Opens the form of a new trigger. */
    private suspend fun ImageComposeScene.form(kind: String, settle: suspend (String?) -> Unit) {
        tap("Add")
        settle(null)
        if (kind == "Webhook") {
            tap("For developers: webhook")
            settle(null)
        }
        tap(kind)
        settle(null)
        tap("Next")
        settle(null)
        settle(null) // a schedule asks for its next times
    }

    @Test
    fun aScheduleIsChosenAndSentAsCron() {
        val f =
            use("schedule") { scene, settle ->
                scene.form("Schedule", settle)
                scene.tap("Chosen days")
                settle(null)
                scene.tap("Fri")
                scene.write("17", "Time, hour")
                settle(null)
                scene.tap("Advanced")
                settle(null)
                settle("triggers-schedule")
                scene.tap("Add")
                settle(null)
            }
        assertEquals(
            listOf("""{"agent":"mail","kind":"schedule","spec":{"cron":"0 17 * * 5"}}"""),
            f.sent("trigger.add"),
        )
    }

    @Test
    fun aCronWithoutControlsIsSavedAsItWas() {
        val f =
            use("cron") { scene, settle ->
                scene.tap("Edit: Schedule 0 9 L * *")
                settle(null)
                settle("triggers-cron")
                scene.write("Pay the rent", null, 1) // after the cron: the instructions
                settle(null)
                scene.tap("Save")
                settle(null)
            }
        assertEquals(
            listOf("""{"id":"t7","spec":{"cron":"0 9 L * *","timezone":"Asia/Seoul"},"note":"Pay the rent"}"""),
            f.sent("trigger.edit"),
        )
    }

    @Test
    fun anUntouchedFormSavesTheSpecItWasOpenedWith() {
        for ((name, id) in
            listOf(
                "Weekdays at 09:00" to 0,
                "New email from minsu@acme.com" to 1,
                "Arrival at Gym" to 2,
                "Heart rate above 120 bpm for 10 minutes" to 3,
                "Webhook" to 4,
            )) {
            val f =
                use("edit-$id") { scene, settle ->
                    scene.tap("Edit: $name")
                    settle(null)
                    settle("triggers-edit-$id")
                    scene.tap("Save")
                    settle(null)
                }
            val row = Json.parseToJsonElement(stored[id]) as JsonObject
            val sent = Json.parseToJsonElement(f.sent("trigger.edit").single()) as JsonObject
            assertEquals(row["spec"], sent["spec"], name)
            assertEquals(null, sent["note"], name) // unchanged: not sent, so it stays the words of who wrote it
        }
    }

    @Test
    fun aMissingPermissionIsGrantedInTheForm() {
        val f =
            use("missing", fixtures = fixtures(granted = false)) { scene, settle ->
                scene.form("Health metric", settle)
                scene.write("120", "Heart rate")
                settle("triggers-missing")
                scene.tap("Add") // not allowed yet: the button does nothing
                scene.tap("Allow")
                settle(null)
            }
        val given = Json.parseToJsonElement(f.sent("agent.edit").single()) as JsonObject
        val permissions = (given["values"] as JsonObject)["permissions"] as JsonObject
        assertEquals("true", permissions["health"]?.jsonPrimitive?.content)
        assertEquals("true", permissions["web"]?.jsonPrimitive?.content) // the others stay
    }

    @Test
    fun aMonitorIsSetUpFromWords() {
        val f =
            use("monitor", height = 1000) { scene, settle ->
                scene.form("Monitor", settle)
                scene.write("A new issue assigned to me", null, 0)
                settle(null)
                scene.tap("Select tool")
                settle(null)
                settle("triggers-monitor")
                scene.tap("Add")
                settle(null)
            }
        assertEquals(
            listOf("""{"agent":"mail","server":"tracker","text":"A new issue assigned to me"}"""),
            f.sent("trigger.draft_monitor"),
        )
        assertEquals(
            listOf(
                """{"agent":"mail","kind":"monitor","spec":{"server":"tracker","tool":"list_issues","args":{"assignee":"me"},"every":300}}"""
            ),
            f.sent("trigger.add"),
        )
    }

    /** Every form as it opens, on both widths, beside the boards E-01 to E-12 and E-110 to E-112. */
    @Test
    fun pictures() {
        assumeTrue("CLARK_SHOTS is not set", System.getenv("CLARK_SHOTS") != null)
        for (phone in listOf(false, true)) {
            val w = if (phone) "phone" else "win"
            use("$w-list", phone, height = if (phone) 1000 else 900)
            use("$w-add", phone) { scene, settle ->
                scene.tap("Add")
                settle(null)
                settle("triggers-$w-add")
            }
            for ((i, kind) in
                listOf(
                        "Schedule",
                        "New email",
                        "Calendar event",
                        "Location",
                        "Device state",
                        "App notification",
                        "New file",
                        "Health metric",
                        "Monitor",
                        "Manual",
                        "Webhook",
                    )
                    .withIndex()) {
                use("$w-form-$i", phone, height = if (phone) 844 else 900) { scene, settle ->
                    scene.form(kind, settle)
                    settle("triggers-$w-form-$i")
                    if (kind !in listOf("Device state", "Health metric", "Manual", "Webhook")) {
                        scene.tap("Advanced")
                        settle(null)
                        settle("triggers-$w-form-$i-advanced")
                    }
                }
            }
            if (phone) // the sentence is the row; Windows' forms are saved in the test above
                for ((i, title) in listOf(2 to "Arrival at Gym", 4 to "Webhook")) use("$w-edit-$i", true) {
                    scene,
                    settle ->
                    scene.tap(title)
                    settle(null)
                    settle("triggers-$w-edit-$i")
                }
            use("$w-missing", phone, fixtures(granted = false)) { scene, settle ->
                scene.form("App notification", settle)
                settle("triggers-$w-missing")
            }
        }
    }
}
