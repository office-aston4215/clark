package com.aston4215.clark.ui.desktop

import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.ui.ExperimentalComposeUiApi
import androidx.compose.ui.ImageComposeScene
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.input.key.Key
import androidx.compose.ui.input.key.KeyEvent
import androidx.compose.ui.input.key.KeyEventType
import androidx.compose.ui.input.pointer.PointerEventType
import androidx.compose.ui.semantics.SemanticsNode
import androidx.compose.ui.semantics.SemanticsProperties
import androidx.compose.ui.semantics.getOrNull
import com.aston4215.clark.ui.Chat
import com.aston4215.clark.ui.ClarkTheme
import com.aston4215.clark.ui.LocalShell
import com.aston4215.clark.ui.Shell
import kotlin.test.Test
import kotlin.test.assertEquals
import kotlinx.coroutines.flow.MutableStateFlow

/** The A and D keys on the approval cards of the conversation. */
@OptIn(ExperimentalComposeUiApi::class, androidx.compose.ui.InternalComposeUiApi::class)
class ApprovalKeysTest {
    private fun ImageComposeScene.nodes(text: String): List<SemanticsNode> {
        fun all(n: SemanticsNode): List<SemanticsNode> = listOf(n) + n.children.flatMap(::all)
        return semanticsOwners
            .flatMap { all(it.unmergedRootSemanticsNode) }
            .filter { n -> n.config.getOrNull(SemanticsProperties.Text)?.any { it.text == text } == true }
    }

    /** What A decided, on a feed with [approvals] (id to time) and a message at each of [messages]. */
    private fun decided(
        name: String,
        approvals: List<Pair<String, String>>,
        messages: List<String>,
        caps: Int,
    ): List<String> {
        val fixtures =
            Fixtures(
                edit = { file, text ->
                    if (file != "feed") text
                    else
                        """{"items": [${messages.mapIndexed { i, at ->
                """{"kind": "message", "id": "m$i", "at": "$at", "from": "core", "label": "report", "body": "word $i", "read": true}""" }.joinToString()}],
                "state": {"emergency_stop": false, "call": null, "conversation": null, "approvals": [${approvals.joinToString { (id, at) ->
                """{"id": "$id", "agent": "mail", "tool": "gmail_send", "summary": "$id", "at": "$at"}""" }}]}}"""
                }
            )
        shot(
            name,
            700,
            900,
            settleMs = 1000,
            fixtures = fixtures,
            use = { scene, settle ->
                assertEquals(caps, scene.nodes("A").size, "key caps")
                val at =
                    scene.nodes("word ${messages.lastIndex}").first().boundsInRoot.center.let { Offset(it.x, it.y) }
                for (t in listOf(PointerEventType.Move, PointerEventType.Press, PointerEventType.Release)) scene
                    .sendPointerEvent(t, at)
                settle(null)
                for (t in listOf(KeyEventType.KeyDown, KeyEventType.KeyUp)) scene.sendKeyEvent(KeyEvent(Key.A, t))
                settle(null)
            },
        ) { client ->
            ClarkTheme {
                CompositionLocalProvider(
                    LocalShell provides
                        Shell(
                            client,
                            client.watch("status"),
                            true,
                            {},
                            emptyList(),
                            { true },
                            open = MutableStateFlow(false),
                        )
                ) {
                    Chat(null)
                }
            }
        }
        return fixtures.calls.filter { it["op"].toString() == "\"approval.decide\"" }.map { it["args"].toString() }
    }

    @Test
    fun onlyTheCardTheKeysDecideShowsThem() =
        assertEquals(
            listOf("""{"id":"new","approve":true}"""),
            decided(
                "use-approval-keys",
                listOf("old" to "2026-12-20T05:01:00Z", "new" to "2026-12-20T05:03:00Z"),
                listOf("2026-12-20T05:00:00Z", "2026-12-20T05:02:00Z"),
                caps = 1,
            ),
        )

    @Test
    fun aCardOutOfSightIsNotDecidedByAKey() =
        assertEquals(
            emptyList(),
            decided(
                "use-approval-hidden",
                listOf("up" to "2026-12-20T04:00:00Z"),
                listOf("2026-12-20T03:00:00Z") + (10..50).map { "2026-12-20T05:$it:00Z" },
                caps = 0,
            ),
        )
}
