package com.aston4215.clark.ui.desktop

import androidx.compose.ui.ImageComposeScene
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.input.pointer.PointerButton
import androidx.compose.ui.input.pointer.PointerEventType
import com.aston4215.clark.ui.App
import com.aston4215.clark.ui.Page
import com.aston4215.clark.ui.WebTab
import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertTrue
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.jsonPrimitive

/** The question whether to save a sign-in (board W-45b), pressed as the owner does. */
class BrowserUseTest {
    private val tabs = BrowserTabs()

    private fun ImageComposeScene.click(x: Int, y: Int) {
        for (t in listOf(PointerEventType.Move, PointerEventType.Press, PointerEventType.Release)) sendPointerEvent(
            t,
            Offset(x.toFloat(), y.toFloat()),
            button = PointerButton.Primary.takeIf { t != PointerEventType.Move },
        )
    }

    private fun use(
        name: String,
        state: String? = null,
        refuses: String? = null,
        agent: Boolean = true,
        act: suspend (Fixtures, ImageComposeScene, suspend (String?) -> Unit) -> Unit,
    ) {
        val id = if (agent) "agent-1" else tabs.state.value.current!!
        if (agent) tabs.agentTabs(listOf(WebTab(id, "받은 편지함", "https://mail.example.com/", agent = "mail")))
        else tabs.go(id, "https://mail.example.com/")
        tabs.select(id)
        tabs.signedIn(id, "mail.example.com", "me@example.com", "s3cret")
        val fixtures =
            Fixtures(
                edit = { f, text ->
                    if (f == "calls/cred.signin" && state != null) text.replace("new", state) else text
                },
                refuses = refuses,
            )
        shot("browser-save-$name", 1440, 852, 3500, fixtures, { scene, settle -> act(fixtures, scene, settle) }) {
            App(it, wide = true, start = Page.Browser, web = tabs)
        }
    }

    private fun Fixtures.sent(op: String) =
        calls.filter { it.getValue("op").jsonPrimitive.content == op }.map { it.getValue("args").jsonObject }

    @Test
    fun savedForTheAgent() =
        use("new") { f, scene, settle ->
            val asked = f.sent("cred.signin").single()
            assertEquals(setOf("site", "user", "password"), asked.keys)
            assertTrue(asked.getValue("password") is JsonObject && "s3cret" !in f.calls.toString()) // sealed
            assertEquals(0, f.sent("cred.signin_save").size)
            scene.click(1016, 121)
            settle("browser-saved")
            assertEquals("mail", f.sent("cred.signin_save").single().getValue("agent").jsonPrimitive.content)
            assertEquals(1, tabs.state.value.signIns.size)
            scene.click(1016, 113)
            settle(null) // Close
            assertEquals(0, tabs.state.value.signIns.size)
        }

    @Test
    fun notNowSavesNothing() =
        use("own", agent = false) { f, scene, settle ->
            scene.click(933, 121)
            settle(null)
            assertEquals(0 to 0, tabs.state.value.signIns.size to f.sent("cred.signin_save").size)
        }

    @Test
    fun aChangedOneRefusedStays() =
        use("changed", state = "changed", refuses = "cred.signin_save") { _, scene, settle ->
            scene.click(1016, 121)
            settle("browser-save-refused")
            assertEquals(1, tabs.state.value.signIns.size)
        }

    @Test
    fun aKnownOneIsNotAsked() =
        use("same", state = "same") { _, _, _ -> assertEquals(0, tabs.state.value.signIns.size) }
}
