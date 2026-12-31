package com.aston4215.clark.ui.desktop

import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.ui.ImageComposeScene
import androidx.compose.ui.Modifier
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.input.pointer.PointerEventType
import androidx.compose.ui.unit.Density
import com.aston4215.clark.ui.C
import com.aston4215.clark.ui.ClarkTheme
import com.aston4215.clark.ui.LocalShell
import com.aston4215.clark.ui.MemoryScreen
import com.aston4215.clark.ui.Motion
import com.aston4215.clark.ui.Shell
import com.aston4215.clark.ui.Token
import com.aston4215.clark.ui.UiClient
import java.io.File
import java.util.concurrent.CopyOnWriteArrayList
import kotlin.coroutines.ContinuationInterceptor
import kotlin.test.AfterTest
import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertTrue
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancel
import kotlinx.coroutines.delay
import kotlinx.coroutines.runBlocking
import org.jetbrains.skia.EncodedImageFormat

/** The Memory map under a mouse: a click on a group's points picks it, one on its neighbour's picks that. */
class MemoryPointerTest {
    @AfterTest
    fun motion() {
        Motion.reduced.value = false
    }

    @Test
    fun aClickOnPointsPicksTheirGroup() =
        runBlocking(Dispatchers.Main) {
            Motion.reduced.value = true
            val asked = CopyOnWriteArrayList<String>()
            val scope = CoroutineScope(SupervisorJob() + Dispatchers.Default)
            val client =
                UiClient(
                        Fixtures(
                            edit = { name, text ->
                                asked += name
                                text
                            }
                        ),
                        { Token("t", Long.MAX_VALUE / 4, "dev") },
                        scope,
                    )
                    .also { it.start() }
            val scene =
                ImageComposeScene(1000, 852, Density(1f), coroutineContext[ContinuationInterceptor]!!) {
                    ClarkTheme {
                        CompositionLocalProvider(
                            LocalShell provides Shell(client, client.watch("status"), true, {}, emptyList(), { true })
                        ) {
                            Box(Modifier.fillMaxSize().background(C.black)) { MemoryScreen(client) }
                        }
                    }
                }
            suspend fun until(what: String, done: () -> Boolean) {
                repeat(200) {
                    if (done()) return
                    scene.render(System.nanoTime())
                    delay(25)
                }
                throw AssertionError(what)
            }
            suspend fun settle() =
                repeat(6) {
                    scene.render(System.nanoTime())
                    delay(25)
                }
            fun click(at: Offset) {
                for (t in listOf(PointerEventType.Move, PointerEventType.Press, PointerEventType.Release)) scene
                    .sendPointerEvent(t, at)
            }
            try {
                until("the map came") { "memory.cloud" in asked }
                settle()
                fun picture() = scene.render(System.nanoTime()).encodeToData(EncodedImageFormat.PNG)!!.bytes
                val before = picture()
                scene.sendPointerEvent(PointerEventType.Move, Offset(252f, 440f))
                settle()
                assertTrue(!before.contentEquals(picture()), "pointing at a group lights its lines")
                if (System.getenv("CLARK_SHOTS") != null)
                    File("build/shots/memory-win-hover.png").also { it.parentFile.mkdirs() }.writeBytes(picture())
                click(Offset(252f, 500f)) // among the owner's points, beside the name
                until("the owner was picked") { "memory.entity@e-you" in asked }
                settle()
                asked.clear()
                click(Offset(600f, 60f))
                settle() // the empty map
                assertEquals(emptyList(), asked.filter { it.startsWith("memory.entity") })
            } finally {
                scene.close()
                scope.cancel()
            }
        }
}
