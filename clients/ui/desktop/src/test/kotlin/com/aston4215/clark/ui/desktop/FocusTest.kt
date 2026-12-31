package com.aston4215.clark.ui.desktop

import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.runtime.SideEffect
import androidx.compose.runtime.mutableStateOf
import androidx.compose.ui.ExperimentalComposeUiApi
import androidx.compose.ui.ImageComposeScene
import androidx.compose.ui.Modifier
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.input.pointer.PointerEventType
import androidx.compose.ui.semantics.SemanticsActions
import androidx.compose.ui.semantics.SemanticsNode
import androidx.compose.ui.semantics.SemanticsProperties
import androidx.compose.ui.semantics.getOrNull
import com.aston4215.clark.ui.App
import com.aston4215.clark.ui.Chat
import com.aston4215.clark.ui.ClarkTheme
import com.aston4215.clark.ui.Input
import com.aston4215.clark.ui.LocalPrivate
import com.aston4215.clark.ui.LocalShell
import com.aston4215.clark.ui.Seal
import com.aston4215.clark.ui.SettingsPage
import com.aston4215.clark.ui.SettingsScreen
import com.aston4215.clark.ui.Shell
import kotlin.test.Test
import kotlin.test.assertEquals
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.jsonPrimitive

@OptIn(ExperimentalComposeUiApi::class, androidx.compose.ui.InternalComposeUiApi::class)
class FocusTest {
    /** The fields from the top (the page's own, then the composer): which one has the cursor. */
    private fun ImageComposeScene.cursor(): Int {
        fun all(n: SemanticsNode): List<SemanticsNode> = listOf(n) + n.children.flatMap(::all)
        return semanticsOwners
            .flatMap { all(it.unmergedRootSemanticsNode) }
            .filter { it.config.getOrNull(SemanticsActions.SetText) != null }
            .sortedBy { it.positionInWindow.y }
            .indexOfFirst { it.config.getOrNull(SemanticsProperties.Focused) == true }
    }

    /** The first key or click after coming back to the window makes it "on screen": it must not move the cursor. */
    @Test
    fun onlyOpeningTheWindowPutsTheCursorInTheComposer() {
        val onScreen = MutableStateFlow(true)
        val open = MutableStateFlow(true)
        val text = mutableStateOf("")
        shot(
            "use-focus",
            700,
            900,
            settleMs = 1000,
            use = { scene, settle ->
                assertEquals(1, scene.cursor(), "opened")
                for (t in listOf(PointerEventType.Move, PointerEventType.Press, PointerEventType.Release)) scene
                    .sendPointerEvent(t, Offset(60f, 18f))
                settle(null)
                assertEquals(0, scene.cursor(), "clicked")
                onScreen.value = false
                settle(null)
                onScreen.value = true
                settle(null)
                assertEquals(0, scene.cursor(), "back at the window")
                open.value = false
                settle(null)
                open.value = true
                settle(null)
                assertEquals(1, scene.cursor(), "opened again")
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
                            onScreen = onScreen,
                            open = open,
                        )
                ) {
                    Column(Modifier.fillMaxSize()) {
                        Input(text.value, { text.value = it }, Modifier.fillMaxWidth())
                        Box(Modifier.weight(1f)) { Chat(null) }
                    }
                }
            }
        }
    }

    /**
     * The phone's client outlives its activity: each opening of the app left one more `status` watch behind, and ui-api
     * read 28 of them every 10 seconds (2026-12-26).
     */
    @Test
    fun aClosedAppWatchesNoStatus() {
        val fixtures = Fixtures()
        val shown = mutableStateOf(true)
        shot(
            "use-closed",
            390,
            844,
            settleMs = 1000,
            fixtures = fixtures,
            use = { _, settle ->
                assertEquals(1, fixtures.watching.values.count { it == "status" }, "open")
                shown.value = false
                settle(null)
                assertEquals(0, fixtures.watching.values.count { it == "status" }, "closed")
                shown.value = true
                settle(null)
                assertEquals(1, fixtures.watching.values.count { it == "status" }, "opened again")
            },
        ) {
            if (shown.value) App(it, wide = false)
        }
    }

    /** Every field a secret is typed into asks the host to keep its window out of pictures; no other does. */
    @Test
    fun aSecretFieldKeepsItsWindowPrivate() {
        for (secret in listOf(false, true)) {
            var asked = false
            shot("use-secret", 300, 100, settleMs = 100) {
                ClarkTheme {
                    CompositionLocalProvider(LocalPrivate provides { SideEffect { asked = true } }) {
                        Input("", {}, secret = secret)
                    }
                }
            }
            assertEquals(secret, asked)
        }
    }

    /** The exported backup key opens every backup: its dialog is kept out of pictures too. */
    @Test
    fun theExportedBackupKeyIsPrivate() {
        lateinit var fixtures: Fixtures
        fixtures =
            Fixtures(
                edit = { file, text ->
                    if (file != "calls/backup.export_key") text
                    else
                        """{"sealed": "${Seal.seal(fixtures.calls.last().getValue("args").jsonObject.getValue("key").jsonPrimitive.content, "THE-KEY")}"}"""
                }
            )
        var asked = false
        shot(
            "use-backup-key",
            948,
            852,
            settleMs = 1500,
            fixtures = fixtures,
            use = { scene, settle ->
                fun all(n: SemanticsNode): List<SemanticsNode> = listOf(n) + n.children.flatMap(::all)
                fun shows(text: String) =
                    scene.semanticsOwners
                        .flatMap { all(it.unmergedRootSemanticsNode) }
                        .filter { n -> n.config.getOrNull(SemanticsProperties.Text)?.any { it.text == text } == true }
                assertEquals(false, asked, "before")
                val at = shows("Export key").first().boundsInRoot.center
                for (t in listOf(PointerEventType.Move, PointerEventType.Press, PointerEventType.Release)) scene
                    .sendPointerEvent(t, at)
                settle("use-backup-key")
                assertEquals(1, shows("THE-KEY").size, "the key shows")
                assertEquals(true, asked, "private")
            },
        ) { client ->
            ClarkTheme {
                CompositionLocalProvider(
                    LocalShell provides Shell(client, client.watch("status"), true, {}, emptyList(), { true }),
                    LocalPrivate provides { SideEffect { asked = true } },
                ) {
                    SettingsScreen(client, SettingsPage.Backup)
                }
            }
        }
    }
}
