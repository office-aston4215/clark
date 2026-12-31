package com.aston4215.clark.ui.desktop

import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.runtime.Composable
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.ui.ExperimentalComposeUiApi
import androidx.compose.ui.ImageComposeScene
import androidx.compose.ui.Modifier
import androidx.compose.ui.semantics.SemanticsActions
import androidx.compose.ui.semantics.SemanticsNode
import androidx.compose.ui.semantics.SemanticsProperties
import androidx.compose.ui.semantics.getOrNull
import com.aston4215.clark.ui.AgentsScreen
import com.aston4215.clark.ui.App
import com.aston4215.clark.ui.AuroraStrip
import com.aston4215.clark.ui.C
import com.aston4215.clark.ui.ClarkTheme
import com.aston4215.clark.ui.LocalMenuButton
import com.aston4215.clark.ui.LocalShell
import com.aston4215.clark.ui.Page
import com.aston4215.clark.ui.Shell
import com.aston4215.clark.ui.Toast
import com.aston4215.clark.ui.UiClient
import com.aston4215.clark.ui.rememberAurora
import com.aston4215.clark.ui.slugOf
import kotlin.test.Test
import org.junit.Assume.assumeTrue

/**
 * The Agents page beside its boards; runs only with CLARK_SHOTS set (`gradlew :ui-desktop:test --tests
 * *AgentsShotTest*`).
 */
class AgentsShotTest {
    private val on = System.getenv("CLARK_SHOTS") != null
    private val tabs = listOf("tasks", "approvals", "usage", "triggers", "model", "settings")

    /** One page on the aurora's Agents layer, as the shell lays it out (Windows: the 948 x 852 page column). */
    @Composable
    private fun Framed(client: UiClient, phone: Boolean, content: @Composable () -> Unit) = ClarkTheme {
        val shell = Shell(client, client.watch("status"), !phone, {}, emptyList(), { true })
        CompositionLocalProvider(LocalShell provides shell, LocalMenuButton provides if (phone) ({}) else null) {
            Box(Modifier.fillMaxSize().background(C.bg)) {
                rememberAurora()?.let { AuroraStrip(it, { Page.Agents.ordinal.toFloat() }) }
                content()
            }
        }
    }

    /** Health on the Agent's page: the permission with its note, and a trigger. */
    @Test
    fun health() {
        assumeTrue("CLARK_SHOTS is not set", on)
        fun fixtures() =
            Fixtures(
                edit = { name, text ->
                    if (name != "agent@mail") text
                    else
                        text
                            .replace("\"web\": true,", "\"web\": true, \"health\": true,")
                            .replaceFirst(
                                "\"triggers\": [",
                                """"triggers": [
                {"id": "t0", "kind": "health", "spec": {"kind": "heart_rate", "above": 120, "for_minutes": 10}, "enabled": true, "problem": null, "line": "", "url": null,
                 "week": [0, 1, 0, 0, 2, 0, 1], "last": "2026-12-20T10:40:00+09:00", "next": null},""",
                            )
                }
            )
        for ((i, t) in listOf(5 to "settings", 3 to "triggers")) {
            shot("health-$t-win", 948, if (i == 3) 1000 else 852, fixtures = fixtures()) {
                Framed(it, phone = false) { AgentsScreen(it, "mail", i) }
            }
            shot("health-$t-phone", 390, if (i == 5) 1500 else 844, fixtures = fixtures()) {
                Framed(it, phone = true) { AgentsScreen(it, "mail", i) }
            }
        }
    }

    /** The dialogs of the page, each reached as the owner does, on both widths (E-14, E-15, E-16, E-17, E-18). */
    @Test
    fun dialogs() {
        assumeTrue("CLARK_SHOTS is not set", on)
        val settings = listOf("folders" to listOf("Folders"), "delegates" to listOf("Delegates to"))
        for (phone in listOf(false, true)) {
            val side = if (phone) "phone" else "win"
            val (w, h) = if (phone) 390 to 844 else 948 to 852
            for ((name, row) in settings) shot(
                "agent-$side-$name",
                w,
                if (phone) 1900 else h,
                use = { scene, settle ->
                    scene.pressBeside(row.first(), "Change")
                    settle("agent-$side-$name")
                    if (name == "folders") {
                        scene.press("Add folder…")
                        settle("agent-$side-folder-picker")
                    }
                },
            ) {
                Framed(it, phone) { AgentsScreen(it, "mail", 5) }
            }
            shot(
                "agent-$side-policy",
                w,
                if (phone) 1900 else h,
                use = { scene, settle ->
                    scene.press("All actions…")
                    settle("agent-$side-policy")
                    scene.press("Advanced", last = true)
                    settle("agent-$side-policy-advanced")
                },
            ) {
                Framed(it, phone) { AgentsScreen(it, "mail", 5) }
            }
            shot(
                "agents-$side-teams",
                w,
                h,
                use = { scene, settle ->
                    scene.press("Teams")
                    settle("agents-$side-teams")
                    scene.press("Edit")
                    settle("agents-$side-team")
                },
            ) {
                Framed(it, phone) { AgentsScreen(it) }
            }
            for ((name, refused) in
                listOf("new-review" to null, "new-manual" to "agent.draft", "new-partly" to "trigger.add")) shot(
                "agents-$side-$name",
                w,
                if (phone) h else 1000,
                fixtures = Fixtures(refuses = refused),
                use = { scene, settle ->
                    scene.press("Research", last = true) // the first is the Agent behind the dialog
                    settle("agents-$side-new-template")
                    scene.press("Next")
                    settle("agents-$side-$name") // the draft has come
                    if (name == "new-partly") {
                        scene.press("Create and turn on")
                        settle("agents-$side-$name")
                        scene.press("Open agent") // the Agent was made, though its trigger was refused
                    }
                },
            ) {
                Framed(it, phone) { AgentsScreen(it, newAgent = true) }
            }
        }
    }

    /** The owner's Agents and the thirteen native ones in their tree (D-GH): more than the two tiers hold. */
    private fun withNative(text: String): String {
        val tree =
            listOf(
                "Intelligence Director" to "clark",
                "Secretariat Director" to "clark",
                "R&D Director" to "clark",
                "Device Manager" to "intelligence-director",
                "Information Manager" to "intelligence-director",
                "PC Agent" to "device-manager",
                "Phone Agent" to "device-manager",
                "Financial Manager" to "secretariat-director",
                "Schedule Manager" to "secretariat-director",
                "Research Manager" to "r-d-director",
                "System Manager" to "r-d-director",
                "Advisor" to "research-manager",
                "Research Agent" to "research-manager",
            )
        val rows = tree.map { (name, parent) ->
            val slug = slugOf(name)
            val below = tree.filter { it.second == slug }.map { slugOf(it.first) }
            val to = (below + parent).joinToString { "\"$it\"" }
            """{"slug":"$slug","name":"$name","core":false,"enabled":false,"model":null,"group":"Native",
                    "description":"","routes_to":[$to],"problems":[],"state":"off","activity":"","today":0,
                    "last":null}"""
        }
        return text.replaceFirst(Regex("\"agents\":\\s*\\["), "\"agents\": [" + rows.joinToString() + ",")
    }

    @Test
    fun agents() {
        assumeTrue("CLARK_SHOTS is not set", on)
        shot("agents-win", 1440, 900, settleMs = 6000) {
            App(it, wide = true, start = Page.Agents)
        } // the first scene also warms the JVM
        shot("agents-win-1920", 1920, 1080) { App(it, wide = true, start = Page.Agents) }
        shot("agents-win-1280", 1280, 1024) { App(it, wide = true, start = Page.Agents) }
        val many =
            AgentsShotTest::class
                .java
                .getResource("/shots/agents-many.json")!!
                .readText() // 9 others: more than the inner tier holds
        shot(
            "agents-win-many",
            1440,
            900,
            fixtures = Fixtures(edit = { name, text -> if (name == "agents") many else text }),
        ) {
            App(it, wide = true, start = Page.Agents)
        }
        for ((name, w, h) in
            listOf(Triple("agents-win-native", 1440, 900), Triple("agents-win-native-1280", 1280, 1024))) {
            val native = Fixtures(edit = { view, text -> if (view == "agents") withNative(text) else text })
            shot(name, w, h, fixtures = native) { App(it, wide = true, start = Page.Agents) }
        }
        shot("agents-phone", 390, 844) { App(it, wide = false, start = Page.Agents) }
        shot("agents-win-new", 948, 852) { Framed(it, phone = false) { AgentsScreen(it, newAgent = true) } }
        tabs.forEachIndexed { i, t ->
            shot("agent-win-$t", 948, 852) { Framed(it, phone = false) { AgentsScreen(it, "mail", i) } }
        }
        // a task done on its second run (board d2)
        shot(
            "agent-win-tasks-runs",
            948,
            852,
            fixtures =
                Fixtures(
                    edit = { name, text ->
                        if (name != "calls/task.record") text
                        else
                            text
                                .replace(
                                    "\"runs\": [",
                                    "\"runs\": [{\"id\":\"s0\",\"started_at\":\"2026-12-20T13:00:00+09:00\",\"ended_at\":\"2026-12-20T13:02:00+09:00\"},",
                                )
                                .replace("\"state\": \"waiting\"", "\"state\": \"done\"")
                                .replace("\"closed_at\": null", "\"closed_at\": \"2026-12-20T14:06:00+09:00\"")
                                .replace("\"approvals\"", "\"unused\"")
                    }
                ),
        ) {
            Framed(it, phone = false) { AgentsScreen(it, "mail", 0) }
        }
        // Clark's own page: the conversation first (board d3), and one of its tasks, which has no run of its own
        fun read(name: String) = AgentsShotTest::class.java.getResource("/shots/$name.json")!!.readText()
        fun clark(text: String) =
            text
                .replace("\"conversation\": null", "\"conversation\": \"s1\"")
                .replace("\"human_channel\": false", "\"human_channel\": true")
                .replace("\"name\": \"Mail\"", "\"name\": \"Clark\"")
        shot(
            "agent-win-tasks-clark",
            948,
            852,
            fixtures =
                Fixtures(
                    edit = { name, text ->
                        when (name) {
                            "agent@mail" -> clark(text)
                            "calls/task.record" ->
                                text
                                    .replace("\"task\": {", "\"task\": null, \"unused\": {")
                                    .replace("\"approvals\"", "\"unused2\"")
                                    .replace("\"cause\"", "\"unused3\"")
                            "calls/transcript.page" -> read("clark-talk")
                            else -> text
                        }
                    }
                ),
        ) {
            Framed(it, phone = false) { AgentsScreen(it, "mail", 0) }
        }
        shot(
            "agent-win-tasks-clark-task",
            948,
            852,
            fixtures =
                Fixtures(
                    edit = { name, text ->
                        when (name) {
                            "agent@mail" -> clark(text)
                            "calls/task.record" -> read("clark-task.record")
                            else -> text
                        }
                    }
                ),
        ) {
            Framed(it, phone = false) { AgentsScreen(it, "mail", 0) }
        }
        // every state a provider can be in, and a model that is gone (board d8)
        shot(
            "agent-win-model-states",
            948,
            852,
            fixtures =
                Fixtures(
                    edit = { name, text ->
                        when (name) {
                            "catalog" -> {
                                var n = 0
                                val states = listOf("ok", "not_reached", "no_key", "stopped")
                                Regex("\"state\":\\s*\"[a-z_]+\"").replace(text) { "\"state\": \"${states[n++]}\"" }
                            }
                            "agent@mail" ->
                                text
                                    .replace("\"model_gone\": null", "\"model_gone\": \"2026-12-20T10:00:00+09:00\"")
                                    .replace("claude-sonnet-5-5", "claude-sonnet-4-5")
                            else -> text
                        }
                    }
                ),
        ) {
            Framed(it, phone = false) { AgentsScreen(it, "mail", 4) }
        }
        Toast.show("Saved") // a permission written: the toast over the page (2.5 s, longer than the settle)
        shot("agent-win-settings-saved", 948, 852, settleMs = 1500) {
            Framed(it, phone = false) {
                AgentsScreen(it, "mail", 5)
                Toast.Host()
            }
        }
        // after Windows' tabs comes the phone's own, Sessions
        for ((i, t) in
            listOf(
                0 to "tasks",
                5 to "settings",
                3 to "triggers",
                6 to "sessions",
                2 to "usage",
                1 to "approvals",
                4 to "model",
            )) {
            shot("agent-phone-$t", 390, if (i == 5) 1900 else 844) {
                Framed(it, phone = true) { AgentsScreen(it, "mail", i) }
            }
        }
    }
}

@OptIn(ExperimentalComposeUiApi::class)
private fun ImageComposeScene.clickable(): List<SemanticsNode> {
    fun all(n: SemanticsNode): List<SemanticsNode> = listOf(n) + n.children.flatMap(::all)
    return semanticsOwners
        .flatMap { all(it.rootSemanticsNode) }
        .filter { it.config.getOrNull(SemanticsActions.OnClick) != null }
}

private fun SemanticsNode.words() = config.getOrNull(SemanticsProperties.Text)?.joinToString(" ") { it.text }.orEmpty()

/** Clicks the first (or the [last]) thing that says [text]. */
internal fun ImageComposeScene.press(text: String, last: Boolean = false) {
    val found = clickable().filter { it.words().startsWith(text) }
    val node = checkNotNull(if (last) found.lastOrNull() else found.firstOrNull()) { "nothing to click says $text" }
    node.config[SemanticsActions.OnClick].action!!.invoke()
}

/** Clicks the [button] on the line of [label]. */
internal fun ImageComposeScene.pressBeside(label: String, button: String) {
    fun all(n: SemanticsNode): List<SemanticsNode> = listOf(n) + n.children.flatMap(::all)
    val at = semanticsOwners.flatMap { all(it.unmergedRootSemanticsNode) }.first { it.words() == label }.boundsInRoot
    clickable()
        .filter { it.words() == button }
        .minBy {
            kotlin.math.abs(it.boundsInRoot.center.y - at.center.y) + if (it.boundsInRoot.left < at.left) 9999 else 0
        }
        .config[SemanticsActions.OnClick]
        .action!!
        .invoke()
}
