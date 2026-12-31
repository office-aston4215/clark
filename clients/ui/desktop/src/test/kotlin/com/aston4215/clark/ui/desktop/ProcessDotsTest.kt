package com.aston4215.clark.ui.desktop

import androidx.compose.ui.graphics.toArgb
import com.aston4215.clark.ui.App
import com.aston4215.clark.ui.C
import com.aston4215.clark.ui.Page
import java.io.File
import javax.imageio.ImageIO
import kotlin.test.Test
import kotlin.test.assertEquals

class ProcessDotsTest {
    /** With every process of a full Clark, seven rows a column, the last row's dot is as whole as the first's. */
    @Test
    fun everyProcessHasAWholeDot() {
        val names =
            listOf("supervisor", "wsl:clark-db", "system", "memory", "llm", "agent:core", "mcp-host") +
                listOf("tunnel", "ui-api", "device", "device-link", "computer-use", "browser", "voice")
        val rows = names.joinToString { """{"name": "$it", "at": "2026-12-20T08:51:38Z", "up": true}""" }
        val all =
            Fixtures(
                edit = { name, text ->
                    if (name == "status") text.replace(Regex(""""processes": \[.*?]"""), """"processes": [$rows]""")
                    else text
                }
            )
        shot("use-process-dots", 1440, 900, fixtures = all) { App(it, wide = true, start = Page.Home) }
        val image = ImageIO.read(File("build/shots/use-process-dots.png"))
        for (x in listOf(755, 895)) { // the middle of each column's dots
            val dots = mutableListOf<Int>() // their heights
            var high = 0
            for (y in 500 until 880) {
                if (image.getRGB(x, y) == C.ok.toArgb()) high++
                else if (high > 0) {
                    dots += high
                    high = 0
                }
            }
            assertEquals(List(7) { dots.first() }, dots, "at $x")
        }
    }
}
