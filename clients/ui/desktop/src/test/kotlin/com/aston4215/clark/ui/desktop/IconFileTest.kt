package com.aston4215.clark.ui.desktop

import androidx.compose.foundation.Image
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.ui.ImageComposeScene
import androidx.compose.ui.Modifier
import androidx.compose.ui.unit.Density
import java.io.ByteArrayOutputStream
import java.io.File
import java.nio.ByteBuffer
import java.nio.ByteOrder
import kotlin.test.Test
import org.jetbrains.skia.EncodedImageFormat
import org.junit.Assume.assumeTrue

/**
 * Writes icons/clark.ico from [WindowIcon] (the installer's tile): the app's exe, the setup exe, the taskbar's shortcut
 * and the toasts. PNG frames, 16 to 256 px. Run with CLARK_ICON=1 when the mark changes.
 */
class IconFileTest {
    @Test
    fun writeIco() {
        assumeTrue("CLARK_ICON is not set", System.getenv("CLARK_ICON") != null)
        val sizes = listOf(16, 20, 24, 32, 40, 48, 64, 128, 256)
        val frames = sizes.map { n ->
            val scene = ImageComposeScene(n, n, Density(1f)) { Image(WindowIcon, null, Modifier.fillMaxSize()) }
            try {
                scene.render(0).encodeToData(EncodedImageFormat.PNG)!!.bytes
            } finally {
                scene.close()
            }
        }
        val out = ByteArrayOutputStream()
        fun le(bytes: Int, value: Int) =
            out.write(
                ByteBuffer.allocate(bytes)
                    .order(ByteOrder.LITTLE_ENDIAN)
                    .apply { if (bytes == 2) putShort(value.toShort()) else putInt(value) }
                    .array()
            )
        le(2, 0)
        le(2, 1)
        le(2, sizes.size)
        var offset = 6 + 16 * sizes.size
        sizes.zip(frames).forEach { (n, png) ->
            out.write(n % 256)
            out.write(n % 256)
            out.write(0)
            out.write(0) // 256 is written as 0
            le(2, 1)
            le(2, 32)
            le(4, png.size)
            le(4, offset)
            offset += png.size
        }
        frames.forEach(out::write)
        File("icons/clark.ico").writeBytes(out.toByteArray())
        File("build/shots/icon-256.png").apply { parentFile.mkdirs() }.writeBytes(frames.last())
        File("build/shots/icon-32.png").writeBytes(frames[sizes.indexOf(32)])
    }
}
