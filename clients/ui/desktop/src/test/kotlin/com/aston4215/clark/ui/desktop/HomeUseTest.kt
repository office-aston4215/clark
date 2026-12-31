package com.aston4215.clark.ui.desktop

import androidx.compose.ui.ExperimentalComposeUiApi
import androidx.compose.ui.ImageComposeScene
import androidx.compose.ui.semantics.SemanticsActions
import androidx.compose.ui.semantics.SemanticsNode
import androidx.compose.ui.semantics.SemanticsProperties
import androidx.compose.ui.semantics.getOrNull
import com.aston4215.clark.ui.App
import com.aston4215.clark.ui.MemoryStore
import kotlin.test.Test
import kotlin.test.assertEquals

/** Home used by pointer. Its picture is `build/shots/use-home-dollars.png`. */
@OptIn(ExperimentalComposeUiApi::class, androidx.compose.ui.InternalComposeUiApi::class)
class HomeUseTest {
    private fun ImageComposeScene.named(action: String): SemanticsNode {
        fun all(n: SemanticsNode): List<SemanticsNode> = listOf(n) + n.children.flatMap(::all)
        return semanticsOwners
            .flatMap { all(it.unmergedRootSemanticsNode) }
            .single { it.config.getOrNull(SemanticsActions.OnClick)?.label == action }
    }

    @Test
    fun pressingTheUsageTotalChangesItsUnitAndKeepsIt() {
        val store = MemoryStore()
        shot(
            "use-home",
            1440,
            900,
            settleMs = 4000,
            use = { scene, settle ->
                for ((action, kept) in listOf("Show in dollars" to "usd", "Show in tokens" to "tokens")) {
                    val at = scene.named(action).boundsInWindow.center
                    scene.click(at.x.toInt(), at.y.toInt())
                    settle(if (kept == "usd") "use-home-dollars" else null)
                    assertEquals(kept, store.read("usage_unit"))
                }
                val total = scene.named("Show in dollars")
                assertEquals(false, total.config.getOrNull(SemanticsProperties.Focused), "a click leaves no ring")
                total.config[SemanticsActions.OnClick].action?.invoke() // Enter and a screen reader
                settle(null)
                assertEquals("usd", store.read("usage_unit"))
            },
        ) {
            App(it, wide = true, store = store)
        }
    }
}
