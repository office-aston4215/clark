package com.aston4215.clark.ui

import androidx.compose.animation.core.RepeatMode
import androidx.compose.animation.core.infiniteRepeatable
import androidx.compose.animation.core.rememberInfiniteTransition
import androidx.compose.animation.core.tween
import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.State
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.remember
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.alpha
import androidx.compose.ui.draw.drawBehind
import androidx.compose.ui.draw.shadow
import androidx.compose.ui.geometry.CornerRadius
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.geometry.Size
import androidx.compose.ui.graphics.Shape
import androidx.compose.ui.graphics.graphicsLayer
import androidx.compose.ui.semantics.LiveRegionMode
import androidx.compose.ui.semantics.liveRegion
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.unit.Dp
import androidx.compose.ui.unit.dp

// A page before its data came, and while it is not current.

/** The grey shapes of a skeleton that copies its page; all of them breathe together. */
class Bones(private val breath: State<Float>) {
    /** A line of text to come: [line] is the height the real words take (Compose trims a line's leading). */
    @Composable
    fun Line(width: Dp, line: Dp = 15.dp, modifier: Modifier = Modifier) =
        Box(
            modifier.size(width, line).drawBehind {
                val bar = size.height * 0.6f
                drawRoundRect(
                    BONE,
                    Offset(0f, (size.height - bar) / 2),
                    Size(size.width, bar),
                    CornerRadius(Radius.sm.toPx()),
                    alpha = breath.value,
                )
            }
        )

    @Composable
    fun Block(modifier: Modifier, shape: Shape = CircleShape) =
        Box(modifier.graphicsLayer { alpha = breath.value }.background(BONE, shape))
}

/** Light over the glass: the solid skeleton grey is the glass's own shade there. */
private val BONE = C.fg.copy(alpha = 0.14f)

@Composable
fun rememberBones(): Bones {
    val breath = rememberInfiniteTransition().calmFloat(1f, 0.5f, infiniteRepeatable(tween(900), RepeatMode.Reverse))
    return remember(breath) { Bones(breath) }
}

/**
 * The bones of a page whose [view] has not come: null once it has, and while its error or no connection is shown
 * instead.
 */
@Composable
fun loadingBones(data: Any?, client: UiClient, view: String): Bones? {
    val connection by client.connection.collectAsState()
    val errors by client.viewErrors.collectAsState()
    return if (data == null && view !in errors && connection !is Connection.Closed) rememberBones() else null
}

/** A view's data, or its loading / not connected state when it has none yet. */
@Composable
fun <T : Any> Loaded(
    data: T?,
    client: UiClient,
    view: String,
    what: String = "This page",
    modifier: Modifier = Modifier,
    skeleton: @Composable Bones.() -> Unit = { Rows(5, 48.dp, dot = true) },
    content: @Composable (T) -> Unit,
) {
    // ponytail: no skeleton-to-data crossfade; content() emits several children into the caller's Column, which a
    // Crossfade's Box would stack. Wrap at a call site that emits one child if it matters.
    if (data != null) {
        content(data)
        return
    }
    val connection by client.connection.collectAsState()
    val errors by client.viewErrors.collectAsState()
    val error = errors[view]
    when {
        error != null -> LoadProblem(what, error.why, modifier, client::reload)
        connection is Connection.Closed ->
            Notice(
                I.retry,
                "Not connected to Clark",
                "Nothing can be read or changed until this app reconnects.",
                modifier,
                action = "Try again",
                onAction = client::retryNow,
            )
        else -> rememberBones().skeleton()
    }
}

/** What a refused read means: its title, and what to do. */
internal fun loadProblem(what: String, why: String): Pair<String, String> =
    if (why.startsWith("db_unavailable"))
        "The database is not answering" to "Nothing is lost. This page fills again once the database answers."
    else "$what did not load" to "Clark Core could not read it. Try again in a moment."

/** [what] could not be read: what failed, what to do, and Clark's own words under Technical details. */
@Composable
internal fun LoadProblem(what: String, why: String, modifier: Modifier = Modifier, retry: () -> Unit) {
    val (title, text) = loadProblem(what, why)
    Notice(I.warning, title, text, modifier, danger = true, action = "Try again", details = why, onAction = retry)
}

/** When the oldest of [views] stopped being current; null while they all are, or have nothing to show. */
internal fun staleSince(errors: Map<String, ViewError>, views: List<String>): Long? =
    views.mapNotNull { errors[it]?.since?.takeIf { s -> s > 0 } }.minOrNull()

/**
 * "Not updated since 14:02": the page shows data that may have changed since. Nothing while it is current. [onCard]: no
 * shade behind it.
 */
@Composable
fun Stale(client: UiClient, vararg views: String, onCard: Boolean = false) {
    val errors by client.viewErrors.collectAsState()
    val since = staleSince(errors, views.toList()) ?: return
    Text(
        "Not updated since ${clockTime(epochIso(since))}",
        (if (onCard) Modifier else Modifier.onAurora(past = 0.dp)).padding(vertical = Space.s4).semantics {
            liveRegion = LiveRegionMode.Polite
        },
        C.warn,
        style = if (onCard) T.bodySm else T.bodySm.copy(shadow = shadowed),
    )
}
