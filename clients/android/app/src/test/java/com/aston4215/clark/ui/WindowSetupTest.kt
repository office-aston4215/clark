package com.aston4215.clark.ui

import java.io.File
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * The keyboard bug the prototype fixed in 2554803a must not come back: with no soft input mode Android pans the whole
 * window while the shell's safeDrawing also lifts the content, so the chat and composer jump under the status bar.
 */
class WindowSetupTest {
    private val main = File("src/main") // the unit tests run in the app module

    @Test
    fun typingActivitiesResizeForTheKeyboard() {
        val manifest = File(main, "AndroidManifest.xml").readText()
        val activities = Regex("""<activity\b[^>]*>""").findAll(manifest).map { it.value }.toList()
        for (name in listOf(".ui.UiActivity", ".SignInActivity")) {
            val tag = activities.single { "android:name=\"$name\"" in it }
            assertTrue(name, "android:windowSoftInputMode=\"adjustResize\"" in tag)
        }
        // adjustNothing drops the IME insets, adjustPan moves the window: either brings the bug back
        assertTrue(activities.none { "adjustNothing" in it || "adjustPan" in it })
    }

    @Test
    fun everyComposeActivityGoesEdgeToEdgeBeforeItsContent() {
        val sources = File(main, "java").walk().filter { it.extension == "kt" }.toList()
        val found = mutableListOf<String>()
        for (file in sources) {
            val text = file.readText()
            for (m in Regex("""class (\w+) : ComponentActivity\(\)""").findAll(text)) {
                found += m.groupValues[1]
                val body = text.substring(m.range.last)
                val create = body.indexOf("override fun onCreate(")
                val edge = body.indexOf("darkEdgeToEdge()", create)
                val content = body.indexOf("setContent", create)
                assertTrue(m.groupValues[1], create >= 0 && edge in create until content)
            }
        }
        assertEquals(setOf("UiActivity", "SignInActivity", "CriticalActivity", "CallActivity"), found.toSet())
    }
}
