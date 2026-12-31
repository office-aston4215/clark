package com.aston4215.clark.ui

import androidx.compose.foundation.Canvas
import androidx.compose.foundation.gestures.awaitEachGesture
import androidx.compose.foundation.gestures.awaitFirstDown
import androidx.compose.foundation.layout.size
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberUpdatedState
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.geometry.Size
import androidx.compose.ui.graphics.StrokeCap
import androidx.compose.ui.input.pointer.pointerInput
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.toSize

/** How far from a dot, in cells, a finger still reaches it. */
private const val REACH = 0.3f

/**
 * [cells] (1-9, row by row) after the finger reaches [cell], as Android's lock screen counts it: a dot once, and an
 * unused dot halfway between the last one and this one comes along.
 */
fun patternTo(cells: String, cell: Char): String {
    if (cell in cells) return cells
    val from = (cells.lastOrNull() ?: return "$cell") - '1'
    val to = cell - '1'
    val between = if ((from / 3 + to / 3) % 2 == 0 && (from % 3 + to % 3) % 2 == 0) '1' + (from + to) / 2 else null
    return cells + (between?.takeIf { it !in cells } ?: "") + cell
}

private fun centre(cell: Char, size: Size) =
    (cell - '1').let { Offset((it % 3 + 0.5f) * size.width / 3, (it / 3 + 0.5f) * size.height / 3) }

private fun cellAt(p: Offset, size: Size): Char? =
    ('1'..'9').firstOrNull { (centre(it, size) - p).getDistance() <= REACH * size.width / 3 }

/**
 * The lock screen's 3 x 3 pattern, drawn with a finger. A touch on a dot starts a new pattern; one beside the dots is
 * left to the page, which scrolls. The caller owns [cells], as the lock pattern's cell numbers.
 */
@Composable
fun PatternPad(cells: String, onChange: (String) -> Unit, label: String, modifier: Modifier = Modifier) {
    val change by rememberUpdatedState(onChange)
    var finger by remember { mutableStateOf<Offset?>(null) }
    Canvas(
        modifier
            .size(240.dp)
            .semantics { contentDescription = label }
            .pointerInput(Unit) {
                awaitEachGesture {
                    val down = awaitFirstDown()
                    val area = size.toSize()
                    var drawn = "${cellAt(down.position, area) ?: return@awaitEachGesture}"
                    down.consume()
                    change(drawn)
                    try {
                        while (true) {
                            val event = awaitPointerEvent()
                            event.changes.forEach { it.consume() } // the page under it does not scroll
                            val c = event.changes.firstOrNull { it.id == down.id } ?: break
                            for (p in c.historical.map { it.position } + c.position) cellAt(p, area)?.let {
                                drawn = patternTo(drawn, it)
                            }
                            change(drawn)
                            if (!c.pressed) break
                            finger = c.position
                        }
                    } finally {
                        finger = null
                    }
                }
            }
    ) {
        val line = C.fg.copy(alpha = 0.5f)
        val points = cells.map { centre(it, size) }
        (points + listOfNotNull(finger.takeIf { points.isNotEmpty() })).zipWithNext { a, b ->
            drawLine(line, a, b, 4.dp.toPx(), StrokeCap.Round)
        }
        for (c in '1'..'9') drawCircle(
            if (c in cells) C.fg else C.fg4,
            (if (c in cells) 8.dp else 5.dp).toPx(),
            centre(c, size),
        )
    }
}
