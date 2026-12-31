package com.aston4215.clark.ui.desktop

import androidx.compose.ui.ExperimentalComposeUiApi
import androidx.compose.ui.ImageComposeScene
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.input.pointer.PointerEventType
import androidx.compose.ui.semantics.SemanticsActions
import androidx.compose.ui.semantics.SemanticsNode
import androidx.compose.ui.semantics.SemanticsProperties
import androidx.compose.ui.semantics.getOrNull
import com.aston4215.clark.ui.App
import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertNotNull
import kotlin.test.assertNull

/** The jump button brings the newest message back, on both layouts: it leaves the screen while its scroll runs. */
@OptIn(ExperimentalComposeUiApi::class)
class ChatJumpTest {
    private fun ImageComposeScene.nodes(): List<SemanticsNode> {
        fun all(n: SemanticsNode): List<SemanticsNode> = listOf(n) + n.children.flatMap(::all)
        return semanticsOwners.flatMap { all(it.unmergedRootSemanticsNode) }
    }

    private fun ImageComposeScene.jump() =
        nodes().firstOrNull { n ->
            n.config.getOrNull(SemanticsProperties.ContentDescription)?.any { "to the latest message" in it } == true
        }

    private fun jumps(wide: Boolean) {
        val feed = javaClass.getResource("/shots/feed-markdown.json")!!.readText()
        val width = if (wide) 1440 else 390
        shot(
            "use-chat-jump-${if (wide) "win" else "phone"}",
            width,
            500,
            1500,
            Fixtures(edit = { name, text -> if (name == "feed") feed else text }),
            { scene, settle ->
                fun place() =
                    scene.nodes().firstNotNullOf { n ->
                        n.config.getOrNull(SemanticsProperties.VerticalScrollAxisRange)?.takeIf {
                            it.reverseScrolling && n.boundsInRoot.right > width - 40
                        }
                    }
                val newest = place().value()
                scene.sendPointerEvent(
                    PointerEventType.Scroll,
                    Offset(width - 190f, 200f),
                    scrollDelta = Offset(0f, -8f),
                )
                settle(null)
                val button = assertNotNull(scene.jump(), "scrolled up, the button shows")
                button.config[SemanticsActions.OnClick].action!!()
                repeat(4) { settle(null) }
                assertNull(scene.jump())
                assertEquals(newest, place().value())
            },
        ) {
            App(it, wide = wide)
        }
    }

    @Test fun windows() = jumps(wide = true)

    @Test fun phone() = jumps(wide = false)
}
