package com.aston4215.clark.ui

import androidx.compose.animation.core.LinearEasing
import androidx.compose.animation.core.infiniteRepeatable
import androidx.compose.animation.core.rememberInfiniteTransition
import androidx.compose.animation.core.tween
import androidx.compose.foundation.Canvas
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.hoverable
import androidx.compose.foundation.interaction.MutableInteractionSource
import androidx.compose.foundation.interaction.collectIsHoveredAsState
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.remember
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.draw.drawBehind
import androidx.compose.ui.focus.focusProperties
import androidx.compose.ui.geometry.CornerRadius
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.geometry.Size
import androidx.compose.ui.graphics.Brush
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.Path
import androidx.compose.ui.input.pointer.PointerIcon
import androidx.compose.ui.input.pointer.pointerHoverIcon
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.clearAndSetSemantics
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.onClick
import androidx.compose.ui.semantics.role
import androidx.compose.ui.semantics.selected
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.Dp
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import kotlin.math.PI
import kotlin.math.cos
import kotlinx.serialization.json.JsonObject

/** The measures of one drawing (boards W-40b, A-40b), in dp: its column, its screen, and what the screen stands on. */
private class Cut(
    val column: Float,
    val w: Float,
    val h: Float,
    val corner: Float,
    val pad: Float,
    val neck: Size = Size.Zero,
    val foot: Size = Size.Zero,
)

private val LARGE =
    mapOf(
        Body.Monitor to Cut(400f, 400f, 240f, 12f, 21f, Size(56f, 22f), Size(140f, 4f)),
        Body.Phone to Cut(124f, 124f, 256f, 20f, 14f),
        Body.Watch to Cut(150f, 150f, 150f, 75f, 20f),
        Body.Laptop to Cut(340f, 300f, 188f, 10f, 18f, foot = Size(340f, 8f)),
    )
private val SMALL =
    mapOf(
        Body.Monitor to Cut(160f, 160f, 98f, 8f, 10f, Size(24f, 9f), Size(60f, 3f)),
        Body.Phone to Cut(56f, 56f, 110f, 12f, 10f),
        Body.Watch to Cut(56f, 56f, 56f, 28f, 10f),
        Body.Laptop to Cut(112f, 98f, 70f, 6f, 10f, foot = Size(112f, 4f)),
    )
private const val LARGE_HIGH = 266f
private const val SMALL_HIGH = 110f

internal const val STAGE_GAP = 40f

/** How wide the Windows stage is at its full size, in dp. */
internal fun stageWidth(devices: List<JsonObject>): Float =
    devices.sumOf { LARGE.getValue(body(it)).column.toDouble() }.toFloat() +
        STAGE_GAP * (devices.size - 1).coerceAtLeast(0)

/**
 * The devices side by side on one base line, each with what Clark does on it; [small]: the phone's, where only a
 * running goal is written. [now] is the time the running ones are counted to; [moving]: the view is current.
 */
@Composable
internal fun Stage(
    devices: List<JsonObject>,
    picked: String?,
    now: String,
    moving: Boolean,
    small: Boolean,
    scale: Float,
    modifier: Modifier = Modifier,
    onPick: (String) -> Unit,
    stop: @Composable (JsonObject, Modifier) -> Unit = { _, _ -> },
) {
    Row(
        modifier,
        verticalAlignment = Alignment.Bottom,
        horizontalArrangement = Arrangement.spacedBy((if (small) 12f else STAGE_GAP * scale).dp),
    ) {
        for (d in devices) {
            val cut = (if (small) SMALL else LARGE).getValue(body(d))
            val on = d.str("id") == picked
            val pick = { onPick(d.str("id") ?: "") }
            Column(Modifier.width((cut.column * scale).dp)) {
                Column(
                    Modifier.fillMaxWidth().height(((if (small) SMALL_HIGH else LARGE_HIGH) * scale).dp),
                    horizontalAlignment = Alignment.CenterHorizontally,
                    verticalArrangement = Arrangement.Bottom,
                ) {
                    Drawing(d, cut, scale, on, now, moving, small, pick, stop)
                }
                if (small)
                    Box(
                        Modifier.fillMaxWidth().height(26.dp).underLines(on),
                        contentAlignment = Alignment.CenterStart,
                    ) {
                        Dot(stateColor(d), 6.dp)
                    }
                else
                    Column(
                        Modifier.fillMaxWidth()
                            .onAurora()
                            .focusProperties { canFocus = false }
                            .press(onClick = pick)
                            .clearAndSetSemantics {} // the screen says it
                            .underLines(on)
                            .padding(top = Space.s12, bottom = Space.s12)
                    ) {
                        Text(
                            d.str("name").orEmpty(),
                            style = T.lead.copy(fontWeight = FontWeight.SemiBold, lineHeight = 20.sp),
                            color = fade(if (on) C.fg else C.fg3),
                            maxLines = 1,
                            overflow = TextOverflow.Ellipsis,
                        )
                        Row(
                            verticalAlignment = Alignment.CenterVertically,
                            horizontalArrangement = Arrangement.spacedBy(Space.s6),
                        ) {
                            Dot(stateColor(d), 6.dp)
                            Text(
                                stateWord(d),
                                style = T.meta,
                                color = C.fg3,
                                maxLines = 1,
                                overflow = TextOverflow.Ellipsis,
                            )
                        }
                    }
            }
        }
    }
}

/** The line the devices stand on, and the white one under the picked device. */
@Composable
private fun Modifier.underLines(on: Boolean): Modifier {
    val mark = fade(if (on) C.fg else Color.Transparent)
    return drawBehind {
        drawLine(C.tint4, Offset.Zero, Offset(size.width, 0f), 1.dp.toPx())
        drawRect(mark, Offset(0f, size.height - 2.dp.toPx()), Size(size.width, 2.dp.toPx()))
    }
}

@Composable
private fun Drawing(
    d: JsonObject,
    cut: Cut,
    scale: Float,
    on: Boolean,
    now: String,
    moving: Boolean,
    small: Boolean,
    pick: () -> Unit,
    stop: @Composable (JsonObject, Modifier) -> Unit,
) {
    val live = d.obj("session") != null
    val source = remember { MutableInteractionSource() }
    val hover by source.collectIsHoveredAsState()
    val frame = fade(if (on) C.fg2 else if (hover) C.fg3 else if (live) C.fg4 else C.lineStrong)
    val shape = RoundedCornerShape((cut.corner * scale).dp)
    val lit =
        when {
            live -> Brush.verticalGradient(listOf(Color(0xFF262626), Color(0xFF121212)))
            online(d) -> Brush.verticalGradient(listOf(Color(0xFF161616), Color(0xFF0C0C0C)))
            else -> Brush.verticalGradient(listOf(Color(0xFF080808), Color(0xFF080808)))
        }
    val (first, second) = faceLines(d, now)
    Box(Modifier.size((cut.w * scale).dp, (cut.h * scale).dp)) {
        Column(
            Modifier.fillMaxSize()
                .clip(shape)
                .background(lit)
                .border(1.dp, frame, shape)
                .focusRing(source, shape)
                .hoverable(source)
                .clickable(source, null, onClick = pick)
                .pointerHoverIcon(PointerIcon.Hand)
                .clearAndSetSemantics { // one button: "Main PC, Clark is using it. Export the Q1 vendor sheet"
                    role = Role.Button
                    selected = on
                    contentDescription =
                        "${d.str("name").orEmpty()}, ${stateWord(d)}. $first${if (second.isEmpty()) "" else ". $second"}"
                    onClick {
                        pick()
                        true
                    }
                }
                .padding((cut.pad * scale).dp, if (body(d) == Body.Watch) 0.dp else (cut.pad * scale).dp)
        ) {
            val mark: @Composable () -> Unit = {
                if (live) Wave(moving)
                else
                    Icon(
                        when {
                            !online(d) -> I.power
                            d.str("screen") == "locked" -> I.lock
                            else -> bodyGlyph(d)
                        },
                        16.dp,
                        C.fg3,
                    )
            }
            if (body(d) == Body.Watch) {
                RoundFace(d, first, second, small, if (live && !small) (30 + 12 * scale).dp else 0.dp, mark)
                return@Column
            }
            Row(
                Modifier.fillMaxWidth().height(if (small) 16.dp else 28.dp),
                verticalAlignment = Alignment.CenterVertically,
            ) {
                mark()
                Spacer(Modifier.weight(1f))
                if (!live && !small && body(d) == Body.Phone && online(d))
                    d.str("battery")?.let { Text("$it%", style = T.meta.num, color = C.fg3) }
            }
            Spacer(Modifier.weight(1f))
            if (small) {
                if (live)
                    Text(
                        first,
                        style = T.meta.copy(fontWeight = FontWeight.Medium, lineHeight = 16.sp),
                        color = C.fg,
                        maxLines = 3,
                        overflow = TextOverflow.Ellipsis,
                    )
            } else {
                val narrow = body(d) == Body.Phone
                Text(
                    first,
                    style = if (live && !narrow) T.title3 else T.label,
                    color = if (live) C.fg else if (online(d)) C.fg2 else C.fg3,
                    maxLines = if (live && narrow) 2 else 3,
                    overflow = TextOverflow.Ellipsis,
                )
                if (second.isNotEmpty())
                    Text(
                        second,
                        style = T.meta,
                        color = C.fg3,
                        maxLines = if (narrow) 4 else 2,
                        overflow = TextOverflow.Ellipsis,
                        modifier = Modifier.padding(top = Space.s4),
                    )
            }
        }
        if (live && !small)
            stop(
                d,
                if (body(d) == Body.Watch) Modifier.align(Alignment.BottomCenter).padding(bottom = (12 * scale).dp)
                else Modifier.align(Alignment.TopEnd).padding((cut.pad * scale).dp),
            )
    }
    if (cut.neck != Size.Zero)
        Canvas(Modifier.size((cut.neck.width * scale).dp, (cut.neck.height * scale).dp)) {
            drawPath(
                Path().apply {
                    moveTo(size.width * 0.12f, 0f)
                    lineTo(size.width * 0.88f, 0f)
                    lineTo(size.width, size.height)
                    lineTo(0f, size.height)
                    close()
                },
                C.surface3,
            )
        }
    if (cut.foot != Size.Zero) {
        val round =
            if (body(d) == Body.Laptop)
                RoundedCornerShape(1.dp, 1.dp, (cut.foot.height * scale).dp, (cut.foot.height * scale).dp)
            else RoundedCornerShape((cut.foot.height * scale).dp, (cut.foot.height * scale).dp, 0.dp, 0.dp)
        Box(Modifier.size((cut.foot.width * scale).dp, (cut.foot.height * scale).dp).background(frame, round))
    }
}

/**
 * The watch's round screen: everything in the middle, where the circle is wide. [stop]: how high Stop stands at its
 * foot.
 */
@Composable
private fun RoundFace(
    d: JsonObject,
    first: String,
    second: String,
    small: Boolean,
    stop: Dp,
    mark: @Composable () -> Unit,
) {
    val live = d.obj("session") != null
    Column(
        Modifier.fillMaxSize().padding(bottom = stop),
        Arrangement.spacedBy(Space.s4, Alignment.CenterVertically),
        Alignment.CenterHorizontally,
    ) {
        Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(Space.s6)) {
            mark()
            if (!live && !small && online(d)) d.str("battery")?.let { Text("$it%", style = T.meta.num, color = C.fg3) }
        }
        if (small) return@Column
        Text(
            first,
            style = T.label,
            color = if (live) C.fg else if (online(d)) C.fg2 else C.fg3,
            textAlign = TextAlign.Center,
            maxLines = 2,
            overflow = TextOverflow.Ellipsis,
        )
        // beside Stop there is no room for how to take it back: the watch says it itself
        if (second.isNotEmpty() && !live)
            Text(
                second,
                style = T.meta,
                color = C.fg3,
                textAlign = TextAlign.Center,
                maxLines = 2,
                overflow = TextOverflow.Ellipsis,
            )
    }
}

internal fun bodyGlyph(d: JsonObject) =
    when (body(d)) {
        Body.Phone -> I.phone
        Body.Watch -> I.watch
        Body.Laptop -> I.laptop
        Body.Monitor -> I.devices
    }

/** Three bars that rise and fall while Clark works; they stand while [moving] is off or motion is reduced. */
@Composable
internal fun Wave(moving: Boolean) {
    val turn =
        if (moving)
            rememberInfiniteTransition().calmFloat(0f, 1f, infiniteRepeatable(tween(1100, easing = LinearEasing)))
        else null
    Canvas(Modifier.size(15.dp, 16.dp)) {
        listOf(0.36f, 0f, 0.64f).forEachIndexed { i, lead ->
            val high =
                size.height * (0.35f + 0.65f * (0.5f - 0.5f * cos(2 * PI * ((turn?.value ?: 0f) + lead)).toFloat()))
            drawRoundRect(
                C.fg,
                Offset(i * 6.dp.toPx(), (size.height - high) / 2),
                Size(3.dp.toPx(), high),
                CornerRadius(2.dp.toPx()),
            )
        }
    }
}
