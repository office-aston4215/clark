package com.aston4215.clark.ui.desktop

import androidx.compose.foundation.ScrollState
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.verticalScroll
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import androidx.compose.ui.ImageComposeScene
import androidx.compose.ui.Modifier
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.input.pointer.PointerEventType
import androidx.compose.ui.input.pointer.PointerType
import androidx.compose.ui.unit.Density
import androidx.compose.ui.unit.dp
import com.aston4215.clark.ui.ClarkTheme
import com.aston4215.clark.ui.PatternPad
import com.aston4215.clark.ui.patternTo
import kotlin.coroutines.ContinuationInterceptor
import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertTrue
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.delay
import kotlinx.coroutines.runBlocking

/** The phone's unlock pattern drawn with a finger, inside a page that scrolls. */
class PatternPadTest {
    @Test
    fun aDotHalfwayComesAlongOnce() {
        fun drawn(path: String) = path.fold("", ::patternTo)
        assertEquals("123", drawn("13"))
        assertEquals("159", drawn("19"))
        assertEquals("741", drawn("71"))
        assertEquals("2513", drawn("2513")) // 2 is used already
        assertEquals("1683", drawn("1683")) // knight moves and diagonal neighbours pass no dot
        assertEquals("12", drawn("1212"))
    }

    @Test
    fun aStrokeIsThePatternAndDoesNotScrollThePage() =
        runBlocking(Dispatchers.Main) {
            var cells by mutableStateOf("")
            val scroll = ScrollState(0)
            val scene =
                ImageComposeScene(240, 400, Density(1f), coroutineContext[ContinuationInterceptor]!!) {
                    ClarkTheme {
                        Column(Modifier.verticalScroll(scroll)) {
                            PatternPad(cells, { cells = it }, "Pattern")
                            Spacer(Modifier.height(900.dp))
                        }
                    }
                }
            suspend fun settle() =
                repeat(4) {
                    scene.render(System.nanoTime())
                    delay(20)
                }
            suspend fun stroke(at: List<Offset>) {
                var t = System.currentTimeMillis()
                fun send(type: PointerEventType, p: Offset) {
                    t += 16
                    scene.sendPointerEvent(type, p, timeMillis = t, type = PointerType.Touch)
                }
                send(PointerEventType.Press, at.first())
                for ((a, b) in at.zipWithNext()) for (i in 1..10) {
                    send(PointerEventType.Move, a + (b - a) * (i / 10f))
                    scene.render(System.nanoTime())
                }
                send(PointerEventType.Release, at.last())
                settle()
            }
            try {
                settle()
                stroke(
                    listOf(Offset(40f, 200f), Offset(40f, 40f), Offset(200f, 40f))
                ) // up the left side, along the top
                assertEquals("74123", cells)
                assertEquals(0, scroll.value)
                stroke(listOf(Offset(120f, 40f), Offset(120f, 200f))) // a new stroke starts over
                assertEquals("258", cells)
                stroke(listOf(Offset(80f, 230f), Offset(80f, 20f))) // between the dots: the page's
                assertEquals("258", cells)
                assertTrue(scroll.value > 0)
            } finally {
                scene.close()
            }
        }
}
