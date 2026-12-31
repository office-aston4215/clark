package com.aston4215.clark.ui.desktop

import androidx.compose.ui.graphics.toArgb
import com.aston4215.clark.ui.App
import com.aston4215.clark.ui.C
import com.aston4215.clark.ui.Page
import java.io.File
import javax.imageio.ImageIO
import kotlin.test.Test
import kotlin.test.assertEquals

class ChatEdgeTest {
    /** The rail and the conversation (60 and 380 wide) each keep a hairline to the page, whole from top to bottom. */
    @Test
    fun aHairlineStandsOnBothSidesOfThePage() {
        shot("use-chat-edge", 1440, 900) { App(it, wide = true, start = Page.Settings) }
        val image = ImageIO.read(File("build/shots/use-chat-edge.png"))
        for (x in listOf(59, 1440 - 380)) for (y in 0 until 900) assertEquals(
            C.surface3.toArgb(),
            image.getRGB(x, y),
            "at $x, $y",
        )
    }
}
