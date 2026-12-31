package com.aston4215.clark.ui

import androidx.compose.animation.AnimatedContent
import androidx.compose.animation.fadeIn
import androidx.compose.animation.fadeOut
import androidx.compose.animation.togetherWith
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.height
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.produceState
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.layout.layout
import androidx.compose.ui.unit.Dp
import androidx.compose.ui.unit.dp
import kotlin.time.Clock
import kotlin.time.ExperimentalTime
import kotlin.time.Instant
import kotlinx.coroutines.delay

// Pieces several pages share that Kit lacks (first drawn on boards W-40b and W-50a), and how the pages write times.

/**
 * [content] for [state], cross-faded when the state's [key] changes (a tab, a sub-view, a detail); a snap with reduced
 * motion.
 */
@Composable
internal fun <S> FadeSwap(
    state: S,
    modifier: Modifier = Modifier,
    key: (S) -> Any? = { it },
    content: @Composable (S) -> Unit,
) =
    AnimatedContent(
        state,
        modifier,
        contentKey = key,
        transitionSpec = { fadeIn(Motion.spec(Motion.PAGE)) togetherWith fadeOut(Motion.spec(Motion.PAGE)) },
    ) {
        content(it)
    }

/** Board W-44: "Remove X?", what it does, Cancel and the red action. */
@Composable
internal fun ConfirmDialog(title: String, body: String, action: String, onConfirm: () -> Unit, onDismiss: () -> Unit) {
    Dialog(
        title,
        onDismiss,
        buttons = {
            Btn("Cancel", onDismiss)
            Btn(
                action,
                {
                    onConfirm()
                    onDismiss()
                },
                kind = Kind.Danger,
            )
        },
    ) {
        DialogText(body)
    }
}

/** Places a child at (x, y) of its box: its left edge there ([end]: its right edge), centred on y. */
fun Modifier.anchored(x: Dp, y: Dp, end: Boolean = false): Modifier = layout { measurable, constraints ->
    val p = measurable.measure(constraints.copy(minWidth = 0, minHeight = 0))
    layout(constraints.maxWidth, constraints.maxHeight) {
        p.place((x.roundToPx() - if (end) p.width else 0), y.roundToPx() - p.height / 2)
    }
}

/** A note under a section: Clark's warning or what an op left behind (12, fg-3). */
@Composable
internal fun NoteLine(text: String?) {
    if (text != null)
        Row(horizontalArrangement = Arrangement.spacedBy(Space.s6), verticalAlignment = Alignment.CenterVertically) {
            Icon(I.warning, 14.dp, C.warn)
            Text(text, style = T.meta, color = C.fg3)
        }
}

// --- times ---

/** A count that steps every [ms]: a composable that reads it recomposes, so its "ago" or "for" text keeps time. */
@Composable
internal fun ticking(ms: Long = 1000): Long =
    produceState(0L, ms) {
            while (true) {
                delay(ms)
                value++
            }
        }
        .value

@OptIn(ExperimentalTime::class)
private fun instant(iso: String?): Instant? = iso?.let { runCatching { Instant.parse(it) }.getOrNull() }

/** "now", "5m ago", "2h ago", "3d ago". */
@OptIn(ExperimentalTime::class)
internal fun ago(iso: String?): String {
    val t = instant(iso) ?: return "—"
    val s = (Clock.System.now() - t).inWholeSeconds
    return when {
        s < 60 -> "now"
        s < 3600 -> "${s / 60}m ago"
        s < 86400 -> "${s / 3600}h ago"
        else -> "${s / 86400}d ago"
    }
}

/** "Today 12:31", "Yesterday", "Thu, Dec 17". */
internal fun seenLabel(iso: String?): String {
    if (iso == null) return "—"
    val day = dayLabel(iso)
    return if (day == "Today") "Today ${clockTime(iso)}" else day
}

/** How long from [start] to [end] (or now): "40s", "3m 12s", "1h 5m". */
@OptIn(ExperimentalTime::class)
internal fun duration(start: String?, end: String?): String {
    val a = instant(start) ?: return ""
    val s = ((instant(end) ?: Clock.System.now()) - a).inWholeSeconds.coerceAtLeast(0)
    return when {
        s < 60 -> "${s}s"
        s < 3600 -> "${s / 60}m ${(s % 60).toString().padStart(2, '0')}s"
        else -> "${s / 3600}h ${(s % 3600) / 60}m"
    }
}

/** True when [iso] is within the last [days] days. */
@OptIn(ExperimentalTime::class)
internal fun within(iso: String?, days: Int): Boolean {
    val t = instant(iso) ?: return false
    return (Clock.System.now() - t).inWholeDays < days
}
