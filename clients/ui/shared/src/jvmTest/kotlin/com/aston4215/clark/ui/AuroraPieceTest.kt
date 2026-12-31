package com.aston4215.clark.ui

import androidx.compose.ui.ImageComposeScene
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.Path
import androidx.compose.ui.graphics.toArgb
import kotlin.test.Test
import kotlin.test.assertEquals

class AuroraPieceTest {
    // Path and Vertices are Skia's: outside a window nothing registers the graphics, so a test opens a scene (which
    // does).
    init {
        ImageComposeScene(1, 1).close()
    }

    @Test
    fun aTintedStrandTurnsToItsTintTowardTheTip() {
        val p =
            Path().apply {
                moveTo(0f, 0f)
                lineTo(600f, 0f)
            }
        val colors = strandMesh(crossSections(p), 2f, 1f, 1f, tint = Color(0xFFFFB224)).first().colors
        val core = { i: Int -> colors[i * 4 + 1] } // the core vertex of cross-section i
        assertEquals(Color.White.toArgb(), core(0))
        assertEquals(Color(0xFFFFB224).toArgb(), core(colors.size / 4 - 1))
        assertEquals(Color.White.toArgb(), core(10)) // white for the first 45 %
    }
}
