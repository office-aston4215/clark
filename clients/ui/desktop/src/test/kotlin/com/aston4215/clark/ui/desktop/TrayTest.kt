package com.aston4215.clark.ui.desktop

import androidx.compose.foundation.Image
import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.runtime.remember
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.geometry.Size
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.toAwtImage
import androidx.compose.ui.unit.Density
import androidx.compose.ui.unit.LayoutDirection
import androidx.compose.ui.unit.dp
import com.aston4215.clark.ui.ChatState
import com.aston4215.clark.ui.ClarkTheme
import java.awt.Point
import java.awt.Rectangle
import java.awt.image.BufferedImage
import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertFalse
import kotlin.test.assertTrue
import kotlinx.coroutines.flow.MutableStateFlow
import org.junit.Assume.assumeTrue

/** The tray icon and card (board W-8A). */
class TrayTest {
    private val area = Rectangle(0, 0, 1440, 852)

    private fun card(place: TrayPlace) =
        Rectangle(place.window.x + 40, if (place.above) place.window.y + 40 else place.window.y, TRAY_WIDTH, 290)

    @Test
    fun theCardStandsAboveTheTaskbarAtTheClick() {
        val place = trayPlace(Point(1000, 876), area)
        assertTrue(place.above)
        assertEquals(Rectangle(860, 554, 280, 290), card(place))
    }

    @Test
    fun theCardStaysInTheWorkAreaAtACornerAndUnderATopTaskbar() {
        assertEquals(1440 - 280 - 8, card(trayPlace(Point(1435, 876), area)).x)
        val below = trayPlace(Point(1000, 24), Rectangle(0, 48, 1440, 852))
        assertFalse(below.above)
        assertEquals(56, card(below).y)
        val left = trayPlace(Point(-1430, 876), Rectangle(-1440, 0, 1440, 852)) // a monitor to the left
        assertEquals(-1432, card(left).x)
    }

    @Test
    fun theListStandsOverTheCardAndFitsTheScreen() {
        assertEquals(LIST_HEIGHT, listHeight(area))
        val place = trayPlace(Point(1300, 876), area, TOAST_WIDTH, 290 + 8 + listHeight(area))
        assertTrue(place.above && place.window.y >= 0 - 40 && place.window.x + place.window.width - 40 == 1440 - 8)
        val low = Rectangle(0, 0, 1280, 500)
        assertTrue(
            trayPlace(Point(1200, 520), low, TOAST_WIDTH, 290 + 8 + listHeight(low)).above
        ) // a low screen: a shorter list
    }

    @Test
    fun startAtSignInReadsAndWritesTaskManagersValue() {
        assertTrue(Autostart.isOn(null))
        assertTrue(Autostart.isOn(byteArrayOf(6, 0, 0, 0)))
        assertFalse(Autostart.isOn(byteArrayOf(1, 0, 0, 0)))
        assertTrue(Autostart.isOn(Autostart.value(true, 0)))
        val off = Autostart.value(false, 0)
        assertFalse(Autostart.isOn(off))
        assertEquals("030000000080" + "3ed5deb19d01", off.joinToString("") { "%02x".format(it) }) // 1970 as a FILETIME
    }

    /** No ground behind the mark: the corners are clear, and the mark reaches the icon's top and bottom. */
    @Test
    fun theTrayIconIsTheBareMark() {
        for (ink in listOf(Color.White, Color.Black)) {
            val image = BufferedImage(32, 32, BufferedImage.TYPE_INT_ARGB)
            image.createGraphics().apply {
                drawImage(
                    MarkIcon(ink).toAwtImage(Density(2f), LayoutDirection.Ltr, Size(16f, 16f)),
                    0,
                    0,
                    32,
                    32,
                    null,
                )
                dispose()
            }
            fun alpha(x: Int, y: Int) = image.getRGB(x, y) ushr 24
            for ((x, y) in listOf(0 to 0, 31 to 0, 0 to 31, 31 to 31)) assertEquals(0, alpha(x, y))
            val solid =
                (0 until 32).flatMap { y -> (0 until 32).map { x -> image.getRGB(x, y) } }.filter { it ushr 24 == 255 }
            assertTrue(solid.size > 100)
            assertTrue(solid.all { it and 0xFFFFFF == if (ink == Color.White) 0xFFFFFF else 0 })
            assertTrue((0 until 32).any { alpha(it, 1) > 0 } && (0 until 32).any { alpha(it, 30) > 0 })
        }
    }
}

/**
 * Board W-8A from the real card: `CLARK_SHOTS=1 gradlew :ui-desktop:test --tests *TrayShotTest*`, build/shots/tray-*.
 */
class TrayShotTest {
    private fun card(name: String, fixtures: Fixtures, auto: Boolean? = true, pending: Boolean? = null) =
        shot("tray-$name", 360, 340, 1200, fixtures) { client ->
            val status = remember { client.watch("status") }
            val agents = remember { client.watch("agents") }
            ClarkTheme {
                Box(Modifier.fillMaxSize().background(Color(0xFF0B0E14)), contentAlignment = Alignment.Center) {
                    TrayCard(
                        client.connection,
                        status,
                        agents,
                        ChatState.of(client).feed,
                        remember { MutableStateFlow(pending) },
                        auto,
                        {},
                        {},
                        {},
                        {},
                        {},
                    )
                }
            }
        }

    @Test
    fun cards() {
        assumeTrue("CLARK_SHOTS is not set", System.getenv("CLARK_SHOTS") != null)
        card("online", Fixtures())
        card(
            "stopped",
            Fixtures(
                edit = { n, t -> if (n == "feed") t.replace("\"state\": \"up\"", "\"state\": \"stopped\"") else t }
            ),
        )
        card(
            "down",
            Fixtures(edit = { n, t -> if (n == "feed") t.replace("\"state\": \"up\"", "\"state\": \"down\"") else t }),
        )
        card("stopping", Fixtures(), pending = true)
        card("away", Fixtures(closeAfter = 300L to 1006))
        card("checkout", Fixtures(), auto = null)
        shot("tray-icon", 200, 160, 200) {
            Column {
                for ((ground, ink) in listOf(Color(0xFF1C1F26) to Color.White, Color(0xFFEEF0F4) to Color.Black)) Row(
                    Modifier.size(200.dp, 80.dp).background(ground).padding(20.dp),
                    horizontalArrangement = Arrangement.spacedBy(16.dp),
                    verticalAlignment = Alignment.CenterVertically,
                ) {
                    for (n in listOf(16, 24, 32, 40)) Image(MarkIcon(ink), null, Modifier.size(n.dp))
                }
            }
        }
    }
}
