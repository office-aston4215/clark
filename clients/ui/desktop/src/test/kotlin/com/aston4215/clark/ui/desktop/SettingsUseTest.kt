package com.aston4215.clark.ui.desktop

import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.runtime.mutableStateOf
import androidx.compose.ui.ExperimentalComposeUiApi
import androidx.compose.ui.ImageComposeScene
import androidx.compose.ui.Modifier
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.input.key.Key
import androidx.compose.ui.input.key.KeyEvent
import androidx.compose.ui.input.key.KeyEventType
import androidx.compose.ui.input.pointer.PointerEventType
import androidx.compose.ui.input.pointer.PointerType
import androidx.compose.ui.semantics.SemanticsNode
import androidx.compose.ui.semantics.SemanticsProperties
import androidx.compose.ui.semantics.getOrNull
import androidx.compose.ui.unit.dp
import com.aston4215.clark.ui.C
import com.aston4215.clark.ui.ClarkTheme
import com.aston4215.clark.ui.I
import com.aston4215.clark.ui.IconBtn
import com.aston4215.clark.ui.LocalMenuButton
import com.aston4215.clark.ui.LocalShell
import com.aston4215.clark.ui.SettingsPage
import com.aston4215.clark.ui.SettingsScreen
import com.aston4215.clark.ui.Shell
import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertTrue
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.jsonPrimitive

/** Settings used by pointer and keys: what each act sends to Clark. Its pictures are in `build/shots/use-*.png`. */
@OptIn(ExperimentalComposeUiApi::class, androidx.compose.ui.InternalComposeUiApi::class)
class SettingsUseTest {
    private val fixtures = Fixtures()
    private val shown = mutableStateOf(true)

    private fun sent(op: String): List<JsonObject> =
        fixtures.calls.filter { it["op"]?.jsonPrimitive?.content == op }.map { it["args"] as JsonObject }

    private fun use(
        page: SettingsPage,
        wide: Boolean = true,
        width: Int = if (wide) 948 else 384,
        name: String = "use-${page.name.lowercase()}",
        act: suspend (ImageComposeScene, suspend (String?) -> Unit) -> Unit,
    ) =
        shot(name, width, if (wide) 852 else 832, 1500, fixtures, act) { client ->
            ClarkTheme {
                val shell = Shell(client, client.watch("status"), wide, {}, emptyList(), { true })
                CompositionLocalProvider(
                    LocalShell provides shell,
                    LocalMenuButton provides
                        if (wide) null else ({ IconBtn(I.menu, "Open menu", {}, size = 44.dp, iconSize = 20.dp) }),
                ) {
                    Box(Modifier.fillMaxSize().background(C.bg)) { if (shown.value) SettingsScreen(client, page) }
                }
            }
        }

    private fun ImageComposeScene.click(x: Int, y: Int) {
        val at = Offset(x.toFloat(), y.toFloat())
        for (t in listOf(PointerEventType.Move, PointerEventType.Press, PointerEventType.Release)) sendPointerEvent(
            t,
            at,
        )
    }

    /** What shows [text], or is called it. */
    private fun ImageComposeScene.node(text: String): SemanticsNode = nodes(text).first()

    /** The one drawn last: in a dialog over the page. */
    private fun ImageComposeScene.lastNode(text: String): SemanticsNode = nodes(text).last()

    private fun ImageComposeScene.nodes(text: String): List<SemanticsNode> {
        fun all(n: SemanticsNode): List<SemanticsNode> = listOf(n) + n.children.flatMap(::all)
        return semanticsOwners
            .flatMap { all(it.unmergedRootSemanticsNode) }
            .filter { n ->
                n.config.getOrNull(SemanticsProperties.Text)?.any { it.text == text } == true ||
                    n.config.getOrNull(SemanticsProperties.ContentDescription)?.contains(text) == true
            }
    }

    private fun ImageComposeScene.click(text: String) =
        node(text).boundsInRoot.center.let { click(it.x.toInt(), it.y.toInt()) }

    /** Into the field called [name], behind its last digit (a press on the middle stands between the digits). */
    private fun ImageComposeScene.clickEnd(name: String) =
        node(name).boundsInRoot.let { click(it.right.toInt() - 6, it.center.y.toInt()) }

    private fun ImageComposeScene.press(key: Key) {
        for (t in listOf(KeyEventType.KeyDown, KeyEventType.KeyUp)) sendKeyEvent(KeyEvent(key, t))
    }

    private fun ImageComposeScene.type(c: Char) {
        val typed =
            java.awt.event.KeyEvent(
                java.awt.Panel(),
                java.awt.event.KeyEvent.KEY_TYPED,
                0,
                0,
                java.awt.event.KeyEvent.VK_UNDEFINED,
                c,
            )
        sendKeyEvent(KeyEvent(Key.Unknown, KeyEventType.Unknown, codePoint = c.code, nativeEvent = typed))
    }

    private suspend fun ImageComposeScene.drag(
        x: Int,
        y: Int,
        by: Int,
        type: PointerType,
        settle: suspend (String?) -> Unit,
        picture: String,
    ) {
        sendPointerEvent(PointerEventType.Press, Offset(x.toFloat(), y.toFloat()), type = type)
        for (i in 1..5) {
            sendPointerEvent(PointerEventType.Move, Offset(x.toFloat(), y + by * i / 5f), type = type)
            settle(null)
        }
        settle(picture)
        sendPointerEvent(PointerEventType.Release, Offset(x.toFloat(), (y + by).toFloat()), type = type)
        settle(null)
    }

    @Test
    fun aKeyIsDraggedByMouseAndByFinger() {
        use(SettingsPage.Keys) { scene, settle ->
            scene.drag(283, 185, 50, PointerType.Mouse, settle, "use-keys-drag")
            assertEquals(
                """{"provider":"anthropic","label":"Personal","position":2}""",
                sent("key.move").single().toString(),
            )
            settle("use-keys-dropped")
            scene.click(400, 185) // Work, first now: its details open under it
            settle("use-keys-open")
        }
        fixtures.calls.clear()
        use(SettingsPage.Keys, wide = false) { scene, settle ->
            scene.drag(38, 331, -80, PointerType.Touch, settle, "use-keys-drag-phone")
            assertEquals(
                """{"provider":"anthropic","label":"Work","position":1}""",
                sent("key.move").single().toString(),
            )
        }
    }

    /** Settings beside the open chat in a small window: the meters go under the name, which they would push out. */
    @Test
    fun inANarrowWindowAKeysNameHasRoom() {
        for (width in listOf(580, 800)) use(SettingsPage.Keys, width = width, name = "use-keys-$width") { scene, settle
            ->
            val name = scene.node("Personal").boundsInRoot
            assertTrue(name.width > 40, "$name")
            assertTrue(scene.node("5 hours: 62% used").boundsInRoot.top >= name.bottom)
            val grip = scene.node("Move Personal").boundsInRoot.center
            val step = scene.node("Move Work").boundsInRoot.center.y - grip.y
            assertTrue(step >= 90, "a row is $step high")
            fixtures.calls.clear()
            scene.drag(grip.x.toInt(), grip.y.toInt(), step.toInt(), PointerType.Mouse, settle, "use-keys-$width-drag")
            assertEquals(
                """{"provider":"anthropic","label":"Personal","position":2}""",
                sent("key.move").single().toString(),
            )
        }
    }

    @Test
    fun aBudgetIsTypedAndSaved() =
        use(SettingsPage.Keys) { scene, settle ->
            scene.click(400, 241) // Work: an API key with budgets
            settle(null)
            scene.click(EDIT_X, EDIT_Y)
            settle("use-keys-budget")
            scene.click(480, 356) // the 5 hours' amount: 5 -> 50
            settle(null)
            scene.press(Key.MoveEnd)
            scene.type('0')
            settle(null)
            scene.click(SAVE_X, SAVE_Y)
            settle(null)
            val sent = sent("key.budget").single()
            assertEquals(setOf("provider", "label", "five_hour", "week", "month"), sent.keys)
            assertTrue("\"amount\":50.0" in sent["five_hour"].toString())
            assertTrue("\"amount\":40.0" in sent["week"].toString())
        }

    @Test
    fun theArrowKeysMoveTheRowWhoseGripHasTheFocus() =
        use(SettingsPage.Voice) { scene, settle ->
            for (i in 1..25) {
                scene.press(Key.Tab)
                settle(null)
                if (i > 9) scene.press(Key.DirectionDown)
                settle(null)
                if (sent("voice.edit").isNotEmpty()) break
            }
            assertEquals(
                """{"stt":[{"provider":"local","model":"whisper-large-v3-turbo"},{"provider":"azure"}]}""",
                sent("voice.edit").first().toString(),
            )
            settle("use-voice-keys")
        }

    /** The cursor at the end of the field called [name], its last digit taken away. */
    private suspend fun ImageComposeScene.shorten(name: String, settle: suspend (String?) -> Unit) {
        clickEnd(name)
        settle(null)
        press(Key.Backspace)
        settle(null)
    }

    @Test
    fun aFieldSavesWhenItIsLeftAndWhenItsPageIs() =
        use(SettingsPage.Calls) { scene, settle ->
            scene.shorten("Ring for", settle) // 30 -> 3
            assertTrue(sent("settings.set").isEmpty())
            scene.click(620, 800)
            settle("use-calls-saved")
            assertEquals("""{"key":"call.ring_seconds","value":3}""", sent("settings.set").single().toString())
            scene.clickEnd("Voice report after") // 5 minutes -> 50 minutes
            settle(null)
            scene.type('0')
            settle(null)
            scene.click(100, 360) // Memory
            settle("use-calls-left")
            assertEquals("""{"key":"notify.ladder_seconds","value":3000}""", sent("settings.set").last().toString())
            assertEquals(2, sent("settings.set").size)
        }

    @Test
    fun quietHoursAreSavedAsOneSettingAndSwitchedOff() =
        use(SettingsPage.Calls) { scene, settle ->
            scene.clickEnd("Quiet hours from, hour")
            settle(null)
            scene.press(Key.Backspace)
            scene.type('2')
            scene.press(Key.Enter)
            settle(null)
            assertEquals(
                """{"key":"notify.quiet_hours","value":{"from":"22:00","to":"07:00"}}""",
                sent("settings.set").single().toString(),
            )
            scene.click("Quiet hours")
            settle("use-calls-quiet")
        }

    @Test
    fun theExtractionModelIsPickedFromTheLiveLists() =
        use(SettingsPage.Memory) { scene, settle ->
            scene.lastNode("Extraction model").boundsInRoot.center.let { scene.click(it.x.toInt(), it.y.toInt()) }
            settle("use-memory-models")
            scene.click("Claude Opus 5.6")
            settle(null)
            assertEquals(
                """{"key":"memory.model","value":{"provider":"anthropic","model":"claude-opus-5-6"}}""",
                sent("settings.set").single().toString(),
            )
        }

    @Test
    fun aContextSizeIsOneChoice() =
        use(SettingsPage.Memory) { scene, settle ->
            scene.click("Extended")
            settle(null)
            assertEquals(
                """{"key":"memory.bundle","value":{"days":14,"episodes":60,"facts":80,"entities":40,"contradictions":20}}""",
                sent("settings.set").single().toString(),
            )
        }

    @Test
    fun aFieldSavesWhenSettingsItselfIsLeft() =
        use(SettingsPage.Calls) { scene, settle ->
            scene.shorten("Ring for", settle)
            shown.value = false // the owner pressed another page on the rail
            settle(null)
            assertEquals("""{"key":"call.ring_seconds","value":3}""", sent("settings.set").single().toString())
        }

    @Test
    fun aTimeZoneIsPickedByItsCity() =
        use(SettingsPage.Tasks) { scene, settle ->
            scene.click("Change city")
            settle("use-zones")
            scene.click("Search a city or region")
            settle(null)
            for (c in "tokyo") scene.type(c)
            settle("use-zones-tokyo")
            scene.click("Asia/Tokyo")
            settle(null)
            assertEquals(
                """{"key":"schedules.default_timezone","value":"Asia/Tokyo"}""",
                sent("settings.set").single().toString(),
            )
        }

    @Test
    fun aRestoreAsksForABackupFirst() =
        use(SettingsPage.Backup) { scene, settle ->
            scene.click("Restore")
            settle("use-restore")
            scene.click("Back up the current state first") // on by itself; off now
            settle(null)
            scene.lastNode("Restore").boundsInRoot.center.let { scene.click(it.x.toInt(), it.y.toInt()) }
            settle(null)
            assertEquals(
                """{"name":"clark-2026-12-20-0400.dump.enc","backup_first":false}""",
                sent("backup.restore").single().toString(),
            )
        }

    @Test
    fun aVoiceIsPickedFromItsProvidersList() =
        use(SettingsPage.Voice) { scene, settle ->
            scene.click(740, 179)
            settle("use-voice-open")
            assertEquals("""{"provider":"elevenlabs"}""", sent("voice.voices").first().toString())
            scene.click(474, 452)
            settle("use-voice-list")
            scene.click(400, 601)
            settle(null)
            assertEquals(
                """{"tts":[{"provider":"elevenlabs","model":"eleven_flash_v2_5","voice":"EXAVITQu4vr4xnSDxMaL"},{"provider":"local"}]}""",
                sent("voice.edit").single().toString(),
            )
        }

    @Test
    fun theCalendarsAreChosen() =
        use(SettingsPage.Calls) { scene, settle ->
            scene.click("Choose calendars")
            settle("use-calendars")
            scene.click(400, 434)
            settle("use-calendars-two")
            scene.click(642, 552)
            settle(null)
            assertEquals(
                """[{"account":"me@gmail.com","calendar":"work"},{"account":"me@gmail.com","calendar":"me"}]""",
                sent("settings.set").single()["value"].toString(),
            )
        }

    private companion object {
        // the middles of Edit and Save under the second key's row
        const val EDIT_X = 865
        const val EDIT_Y = 288
        const val SAVE_X = 860
        const val SAVE_Y = 512
    }
}
