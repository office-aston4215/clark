package com.aston4215.clark.ui.desktop

import androidx.compose.foundation.layout.Column
import androidx.compose.ui.ExperimentalComposeUiApi
import androidx.compose.ui.ImageComposeScene
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.SemanticsNode
import androidx.compose.ui.semantics.SemanticsProperties
import androidx.compose.ui.semantics.getOrNull
import com.aston4215.clark.ui.AddWatchSection
import com.aston4215.clark.ui.ClarkTheme
import com.aston4215.clark.ui.PermRow
import com.aston4215.clark.ui.PhoneSignIn
import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertTrue

/** What a permission's switch is called, and "Add watch" when the watch goes out of reach. */
@OptIn(ExperimentalComposeUiApi::class, androidx.compose.ui.InternalComposeUiApi::class)
class WatchUseTest {
    private fun ImageComposeScene.nodes(): List<SemanticsNode> {
        fun all(n: SemanticsNode): List<SemanticsNode> = listOf(n) + n.children.flatMap(::all)
        return semanticsOwners.flatMap { all(it.unmergedRootSemanticsNode) }
    }

    private fun ImageComposeScene.words() =
        nodes().mapNotNull { n -> n.config.getOrNull(SemanticsProperties.Text)?.joinToString("") { it.text } }

    @Test
    fun aPermissionsSwitchHasItsName() =
        shot(
            "use-perm-names",
            390,
            200,
            300,
            use = { scene, _ ->
                val switches = scene.nodes().filter { it.config.getOrNull(SemanticsProperties.Role) == Role.Switch }
                assertEquals(
                    listOf(listOf("Terminal"), listOf("Health data")),
                    switches.map { it.config.getOrNull(SemanticsProperties.ContentDescription) },
                )
            },
        ) {
            ClarkTheme {
                Column {
                    PermRow("Terminal", false) {}
                    PermRow("Health data", true, note = "What it reads goes to its model's provider.") {}
                }
            }
        }

    @Test
    fun aWatchOutOfReachHidesNeitherTheAddNorItsFailure() {
        fun words(form: PhoneSignIn): List<String> {
            var out = emptyList<String>()
            shot("use-add-watch-gone", 384, 600, 500, use = { scene, _ -> out = scene.words() }) {
                ClarkTheme { AddWatchSection(null, form) {} }
            }
            return out
        }
        assertTrue("Adding…" in words(PhoneSignIn().apply { busy = true }))
        val failed = words(PhoneSignIn().apply { problem = "The watch did not answer." })
        assertTrue(
            "The watch did not answer." in failed && "Install Clark on the watch and keep it near this phone" in failed,
            "$failed",
        )
    }
}
