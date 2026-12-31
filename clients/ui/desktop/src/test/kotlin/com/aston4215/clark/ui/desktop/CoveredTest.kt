package com.aston4215.clark.ui.desktop

import androidx.compose.foundation.Canvas
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.size
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.runtime.mutableStateOf
import androidx.compose.ui.Modifier
import androidx.compose.ui.unit.dp
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.compose.LocalLifecycleOwner
import androidx.lifecycle.compose.rememberLifecycleOwner
import com.aston4215.clark.ui.C
import com.aston4215.clark.ui.Spinner
import com.aston4215.clark.ui.rememberClock
import java.awt.Rectangle
import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertFalse
import kotlin.test.assertTrue
import kotlinx.coroutines.delay

class CoveredTest {
    private val window = Rectangle(0, 0, 2880, 1704)

    @Test
    fun onlyAWindowWithNothingLeftInViewIsCovered() {
        assertFalse(covered(window, emptyList()))
        assertTrue(covered(window, listOf(Rectangle(0, 0, 2880, 1704))), "a maximized window over it")
        assertTrue(covered(window, listOf(Rectangle(2, 2, 2876, 1700))), "a maximized window a little smaller")
        assertTrue(
            covered(window, listOf(Rectangle(0, 0, 1440, 1704), Rectangle(1440, 0, 1440, 1704))),
            "two snapped side by side",
        )
        assertFalse(covered(window, listOf(Rectangle(0, 0, 1440, 1704))), "half of it in view")
        assertFalse(covered(window, listOf(Rectangle(0, 0, 2880, 1600))), "a strip in view")
        assertFalse(covered(window, listOf(Rectangle(2880, 0, 2880, 1704))), "a window on the other monitor")
    }

    /**
     * What moves by itself stops asking for frames when the window's lifecycle goes below STARTED, and goes on after.
     */
    @Test
    fun nothingMovesInACoveredWindow() {
        val hidden = mutableStateOf(false)
        var drawn = 0
        shot(
            "use-covered",
            100,
            100,
            settleMs = 2000,
            use = { scene, settle ->
                assertTrue(drawn > 3, "in view: $drawn")
                hidden.value = true
                settle(null)
                drawn = 0
                settle(null)
                assertEquals(0, drawn, "covered")
                assertFalse(scene.hasInvalidations(), "covered, a frame is still asked for")
                hidden.value = false
                settle(null)
                assertTrue(drawn > 3, "in view again: $drawn")
            },
        ) {
            val owner = rememberLifecycleOwner(if (hidden.value) Lifecycle.State.CREATED else Lifecycle.State.RESUMED)
            CompositionLocalProvider(LocalLifecycleOwner provides owner) {
                Column {
                    val clock = rememberClock()
                    Canvas(Modifier.size(10.dp)) {
                        clock()
                        drawn++
                    }
                    Spinner(10.dp, C.warn)
                }
            }
        }
    }

    /**
     * Every frame draws the whole window: one the clock asks for and only then answers with a change costs a second.
     */
    @Test
    fun oneMoveOfTheClockIsOneFrame() {
        var drawn = 0
        var frames = 0
        shot(
            "use-clock",
            100,
            100,
            settleMs = 1000,
            use = { scene, _ ->
                drawn = 0
                val start = System.nanoTime()
                while (System.nanoTime() - start < 2_000_000_000) { // as the window does: a frame when one is asked for
                    if (scene.hasInvalidations()) {
                        frames++
                        scene.render(10_000_000_000 + System.nanoTime() - start)
                    }
                    delay(4)
                }
                assertTrue(drawn > 10, "it moves: $drawn")
                assertTrue(frames < drawn * 1.3, "$frames frames for $drawn moves")
            },
        ) {
            val clock = rememberClock()
            Canvas(Modifier.size(10.dp)) {
                clock()
                drawn++
            }
        }
    }
}
