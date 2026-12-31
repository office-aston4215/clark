package com.aston4215.clark.ui.desktop

import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.ui.ExperimentalComposeUiApi
import androidx.compose.ui.ImageComposeScene
import androidx.compose.ui.Modifier
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.input.pointer.PointerEventType
import androidx.compose.ui.semantics.SemanticsActions
import androidx.compose.ui.semantics.SemanticsNode
import androidx.compose.ui.semantics.SemanticsProperties
import androidx.compose.ui.semantics.getOrNull
import com.aston4215.clark.ui.AgentsScreen
import com.aston4215.clark.ui.C
import com.aston4215.clark.ui.ClarkTheme
import com.aston4215.clark.ui.LocalMenuButton
import com.aston4215.clark.ui.LocalShell
import com.aston4215.clark.ui.Shell
import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertTrue
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.jsonPrimitive

/**
 * Clark's conversation of more than one page, used: it opens at its end, "Earlier" keeps the place, and reading on
 * moves the view only from the end.
 */
@OptIn(ExperimentalComposeUiApi::class, androidx.compose.ui.InternalComposeUiApi::class)
class AgentsUseTest {
    private var last = 300

    private fun page(ids: IntRange) =
        ids.joinToString(",", """{"items":[""", """],"tool_calls":[]}""") {
            """{"id":$it,"role":"assistant","content":{"text":"line $it"},"created_at":"2026-12-20T14:00:00+09:00"}"""
        }

    private val fixtures: Fixtures =
        Fixtures(
            edit = { name, text ->
                when (name) {
                    "agent@mail" ->
                        text
                            .replace("\"conversation\": null", "\"conversation\": \"s1\"")
                            .replace("\"human_channel\": false", "\"human_channel\": true")
                    "calls/task.record" ->
                        text
                            .replace("\"task\": {", "\"task\": null, \"unused\": {")
                            .replace("\"approvals\"", "\"unused2\"")
                            .replace("\"cause\"", "\"unused3\"")
                    "calls/transcript.page" -> {
                        val args =
                            fixtures.calls.last { it["op"]?.jsonPrimitive?.content == "transcript.page" }["args"]
                                as JsonObject
                        when (args["before"]?.jsonPrimitive?.content) {
                            null -> page(args.getValue("after").jsonPrimitive.content.toInt() + 1..last)
                            "101" -> page(1..100)
                            else -> page(101..300)
                        }
                    }
                    else -> text
                }
            }
        )

    private fun ImageComposeScene.nodes(): List<SemanticsNode> {
        fun all(n: SemanticsNode): List<SemanticsNode> = listOf(n) + n.children.flatMap(::all)
        return semanticsOwners.flatMap { all(it.unmergedRootSemanticsNode) }
    }

    private fun SemanticsNode.text() = config.getOrNull(SemanticsProperties.Text)?.joinToString("") { it.text }

    private fun ImageComposeScene.lines() =
        nodes().mapNotNull { n -> n.text()?.takeIf { it.startsWith("line ") }?.removePrefix("line ")?.toInt() }

    private fun ImageComposeScene.top(line: Int) = nodes().first { it.text() == "line $line" }.positionInWindow.y

    private fun ImageComposeScene.wheel(dy: Float) =
        sendPointerEvent(PointerEventType.Scroll, Offset(640f, 500f), scrollDelta = Offset(0f, dy))

    @Test
    fun earlierKeepsThePlaceAndReadingOnFollowsOnlyFromTheEnd() =
        shot(
            "use-agent-talk",
            948,
            852,
            2500,
            fixtures,
            { scene, settle ->
                assertEquals((101..300).toList(), scene.lines())
                assertTrue(scene.top(300) in 300f..852f, "opens at the end: ${scene.top(300)}")
                scene.wheel(-100_000f)
                settle(null)
                settle(null)
                val place = scene.top(101)
                val earlier =
                    scene.nodes().first {
                        it.config.getOrNull(SemanticsActions.OnClick) != null &&
                            it.children.any { c -> c.text() == "Earlier" }
                    }
                earlier.config[SemanticsActions.OnClick].action!!.invoke()
                settle("use-agent-talk-earlier")
                settle(null)
                assertEquals((1..300).toList(), scene.lines())
                assertEquals(place, scene.top(101), 1f)
                last = 301
                repeat(14) { settle(null) } // the 5 s loop, away from the end
                assertEquals((1..301).toList(), scene.lines())
                assertEquals(place, scene.top(101), 1f)
                scene.wheel(100_000f)
                settle(null)
                settle(null)
                val end = scene.top(301)
                last = 302
                repeat(14) { settle(null) }
                assertEquals(end, scene.top(302), 1f)
            },
        ) { client ->
            ClarkTheme {
                CompositionLocalProvider(
                    LocalShell provides Shell(client, client.watch("status"), true, {}, emptyList(), { true })
                ) {
                    Box(Modifier.fillMaxSize().background(C.bg)) { AgentsScreen(client, "mail", 0) }
                }
            }
        }

    /** The phone removes an Agent too, at the end of its Settings, once it is confirmed; Clark itself never. */
    @Test
    fun thePhoneRemovesAnAgent() {
        fun removed(core: Boolean, act: ImageComposeScene.() -> Unit): Fixtures {
            val sent =
                Fixtures(
                    edit = { name, text ->
                        if (name == "agent@mail" && core)
                            text.replace("\"human_channel\": false", "\"human_channel\": true")
                        else text
                    }
                )
            shot(
                "use-agent-remove-phone-$core",
                390,
                1900,
                1500,
                sent,
                { scene, settle ->
                    scene.act()
                    settle(null)
                    if (!core) {
                        scene.press("Remove agent", last = true)
                        settle(null)
                    }
                },
            ) { client ->
                ClarkTheme {
                    CompositionLocalProvider(
                        LocalShell provides Shell(client, client.watch("status"), false, {}, emptyList(), { true }),
                        LocalMenuButton provides {},
                    ) {
                        Box(Modifier.fillMaxSize().background(C.bg)) { AgentsScreen(client, "mail", 5) }
                    }
                }
            }
            return sent
        }
        fun Fixtures.removals() = calls.count { it["op"]?.jsonPrimitive?.content == "agent.rm" }
        assertEquals(1, removed(core = false) { press("Remove agent") }.removals())
        removed(core = true) { assertTrue(nodes().none { it.text() == "Remove agent" }) }
    }

    /** Core oversees everything whatever `permissions.oversee` says, so its page has no row for it. */
    @Test
    fun coreHasNoOversightRow() {
        fun words(core: Boolean): List<String> {
            var out = emptyList<String>()
            val fixtures =
                Fixtures(
                    edit = { name, text ->
                        if (name == "agent@mail" && core)
                            text.replace("\"human_channel\": false", "\"human_channel\": true")
                        else text
                    }
                )
            shot(
                "use-agent-oversee-$core",
                948,
                852,
                fixtures = fixtures,
                use = { scene, _ -> out = scene.nodes().mapNotNull { it.text() } },
            ) { client ->
                ClarkTheme {
                    CompositionLocalProvider(
                        LocalShell provides Shell(client, client.watch("status"), true, {}, emptyList(), { true })
                    ) {
                        AgentsScreen(client, "mail", 5)
                    }
                }
            }
            return out
        }
        val other = words(false)
        assertTrue("Memory" in other && "Other agents’ work" in other, "$other")
        val core = words(true)
        assertTrue("Memory" in core && "Other agents’ work" !in core, "$core")
    }

    private fun assertEquals(expected: Float, actual: Float, within: Float) =
        assertTrue(kotlin.math.abs(expected - actual) <= within, "expected $expected, was $actual")
}
