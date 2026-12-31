package com.aston4215.clark.ui.desktop

import androidx.compose.ui.unit.IntRect
import java.awt.Rectangle
import java.nio.file.Files
import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertNull

class WindowFrameTest {
    private val drag = listOf(IntRect(60, 0, 800, 22))
    private val max = IntRect(908, 0, 954, 32)

    private fun hit(x: Int, y: Int, maximized: Boolean = false) = hitTest(x, y, 1000, 700, 6, maximized, drag, max)

    @Test
    fun edgesResizeOnlyWhenNotMaximized() {
        assertEquals(HTTOPLEFT, hit(0, 0))
        assertEquals(HTTOPRIGHT, hit(999, 3))
        assertEquals(HTBOTTOMLEFT, hit(2, 699))
        assertEquals(HTBOTTOMRIGHT, hit(995, 695))
        assertEquals(HTLEFT, hit(5, 300))
        assertEquals(HTRIGHT, hit(994, 300))
        assertEquals(HTTOP, hit(300, 5))
        assertEquals(HTBOTTOM, hit(300, 694))
        assertEquals(HTCAPTION, hit(300, 5, maximized = true))
        assertEquals(HTCLIENT, hit(0, 300, maximized = true))
    }

    @Test
    fun captionMaxButtonAndClient() {
        assertEquals(HTCAPTION, hit(300, 10))
        assertEquals(HTCLIENT, hit(300, 22)) // the drag rect's bottom is exclusive
        assertEquals(HTMAXBUTTON, hit(920, 10))
        assertEquals(HTMAXBUTTON, hit(920, 3, maximized = true))
        assertEquals(HTTOP, hit(920, 3)) // the resize edge wins over the button, as Windows' own caption
        assertEquals(HTCLIENT, hit(500, 400))
    }

    @Test
    fun maximizedClientLeavesTwoPixelsForAnAutoHideTaskbar() {
        val work = IntRect(1920, 0, 4480, 1400)
        assertEquals(work, maximizedClient(work) { false })
        assertEquals(IntRect(1920, 0, 4480, 1398), maximizedClient(work) { it == 3 })
        assertEquals(IntRect(1922, 2, 4478, 1400), maximizedClient(work) { it != 3 })
    }

    @Test
    fun monitorIsTheOneMostOfTheWindowIsOn() {
        val screens = listOf(Rectangle(0, 0, 1920, 1080), Rectangle(1920, 0, 2560, 1440))
        assertEquals(1, monitorFor(Rectangle(1800, 100, 1000, 700), screens))
        assertEquals(0, monitorFor(Rectangle(1000, 100, 1000, 700), screens))
        assertEquals(-1, monitorFor(Rectangle(-3000, 0, 100, 100), screens))
    }

    @Test
    fun uiStoreRoundTripAndBrokenFile() {
        val dir = Files.createTempDirectory("clark-ui").toFile()
        val file = dir.resolve("Clark/ui.json")
        DesktopUiStore(file).apply {
            write("chat_open", "false")
            write("gone", "x")
            write("gone", null)
        }
        DesktopUiStore(file).apply {
            assertEquals("false", read("chat_open"))
            assertNull(read("gone"))
        }
        file.writeText("{not json")
        DesktopUiStore(file).apply { assertNull(read("chat_open")) }
        file.writeText("""{"chat_open": true}""") // as the version before wrote it
        assertEquals("true", DesktopUiStore(file).read("chat_open"))
        dir.deleteRecursively()
    }
}
