package com.aston4215.clark.ui.desktop

import androidx.compose.animation.core.Animatable
import androidx.compose.animation.core.CubicBezierEasing
import androidx.compose.animation.core.LinearEasing
import androidx.compose.animation.core.infiniteRepeatable
import androidx.compose.animation.core.rememberInfiniteTransition
import androidx.compose.animation.core.tween
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.hoverable
import androidx.compose.foundation.interaction.MutableInteractionSource
import androidx.compose.foundation.interaction.collectIsHoveredAsState
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.BoxWithConstraints
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxHeight
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.offset
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.remember
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.draw.drawBehind
import androidx.compose.ui.draw.rotate
import androidx.compose.ui.geometry.CornerRadius
import androidx.compose.ui.geometry.RoundRect
import androidx.compose.ui.graphics.ClipOp
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.Paint
import androidx.compose.ui.graphics.Path
import androidx.compose.ui.graphics.Shape
import androidx.compose.ui.graphics.drawscope.clipPath
import androidx.compose.ui.graphics.drawscope.drawIntoCanvas
import androidx.compose.ui.graphics.graphicsLayer
import androidx.compose.ui.input.pointer.PointerIcon
import androidx.compose.ui.input.pointer.pointerHoverIcon
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.text.TextStyle
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.LineHeightStyle
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.unit.Dp
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.em
import androidx.compose.ui.unit.sp
import com.aston4215.clark.ui.C
import com.aston4215.clark.ui.Glyph
import com.aston4215.clark.ui.I
import com.aston4215.clark.ui.Icon
import com.aston4215.clark.ui.Logo
import com.aston4215.clark.ui.Motion
import com.aston4215.clark.ui.Radius
import com.aston4215.clark.ui.Space
import com.aston4215.clark.ui.T
import com.aston4215.clark.ui.barScale
import com.aston4215.clark.ui.calmFloat
import com.aston4215.clark.ui.fade
import com.aston4215.clark.ui.talkLabel
import java.time.Instant
import java.time.ZoneId
import java.time.format.DateTimeFormatter
import kotlin.math.ceil
import org.jetbrains.skia.FilterBlurMode
import org.jetbrains.skia.MaskFilter

// The overlay cards of boards W-80 (CallToastWin), W-81 (InCallWin), W-82 (CriticalWin), W-87 (ComputerUseNoticeWin)
// and
// W-89 (VoicePillWin), measured from the boards (the other notifications: Notices.kt): their CSS widths are
// content-box, so
// each outer size here is the board's width plus its padding and border. `press(button)` answers the device.

private val CallPop = C.overlay.copy(alpha = 0.86f) // rgba(28, 28, 30, 0.86): the call card, the call window
private val Alarm = Color(20, 10, 10, 235) // rgba(20, 10, 10, 0.92)
private val DangerTint = C.danger.copy(alpha = 0.16f)
private val Scrim = C.black.copy(alpha = 0.55f) // rgba(0, 0, 0, 0.55)
private val CloseBold = Glyph("""<path d="M4 4l8 8M12 4l-8 8"/>""", 16f, 2f)
private val CssEaseOut = CubicBezierEasing(0f, 0f, 0.58f, 1f)
private val CssEaseInOut = CubicBezierEasing(0.42f, 0f, 0.58f, 1f)

@Composable
internal fun ts(size: Int, weight: Int = 400, line: Double = 1.5, tnum: Boolean = false): TextStyle =
    T.body.copy(
        fontSize = size.sp,
        lineHeight = (size * line).sp,
        fontWeight = FontWeight(weight),
        fontFeatureSettings = if (tnum) "tnum" else null,
        lineHeightStyle = LineHeightStyle(LineHeightStyle.Alignment.Center, LineHeightStyle.Trim.None),
    ) // CSS half-leading

fun hm(ms: Long): String =
    DateTimeFormatter.ofPattern("HH:mm").format(Instant.ofEpochMilli(ms).atZone(ZoneId.systemDefault()))

private fun mmss(ms: Long): String = (ms.coerceAtLeast(0) / 1000).let { "%02d:%02d".format(it / 60, it % 60) }

/** A CSS box-shadow outside a rounded box (never under it, as CSS draws it): offset [y], [blur], [spread]. */
@Suppress("DEPRECATION_ERROR") // asFrameworkPaint: the blur mask filter has no common API
fun Modifier.outerShadow(radius: Dp, color: Color, y: Dp = 0.dp, blur: Dp = 0.dp, spread: Dp = 0.dp): Modifier =
    drawBehind {
        val r = radius.toPx()
        val s = spread.toPx()
        val dy = y.toPx()
        val box = Path().apply { addRoundRect(RoundRect(0f, 0f, size.width, size.height, CornerRadius(r))) }
        clipPath(box, ClipOp.Difference) {
            drawIntoCanvas { canvas ->
                val paint = Paint().apply { this.color = color }
                if (blur > 0.dp)
                    paint.asFrameworkPaint().maskFilter = MaskFilter.makeBlur(FilterBlurMode.NORMAL, blur.toPx() / 2)
                val rr = (r + s).coerceAtLeast(0f)
                canvas.drawRoundRect(-s, dy - s, size.width + s, size.height + dy + s, rr, rr, paint)
            }
        }
    }

/** The cards' surface: shadow-pop, the fill, a tint-3 hairline. */
internal fun Modifier.pop(radius: Dp, fill: Color): Modifier {
    val shape = RoundedCornerShape(radius)
    return outerShadow(radius, C.black.copy(alpha = 0.8f), y = 24.dp, blur = 60.dp, spread = (-12).dp)
        .clip(shape)
        .background(fill)
        .border(1.dp, C.tint3, shape)
}

@Composable
private fun Header(label: String, right: String?) {
    Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
        Logo(width = 10.dp, height = 15.dp)
        Spacer(Modifier.width(Space.s8))
        Text(label, style = ts(12), color = C.fg3)
        Spacer(Modifier.weight(1f))
        if (right != null) Text(right, style = ts(12), color = C.fg3)
    }
}

/** The ring that grows and fades around Clark's circle while it calls (keyframes ringP, 1.6 s). */
@Composable
private fun RingPulse() {
    val t by rememberInfiniteTransition().calmFloat(0f, 1f, infiniteRepeatable(tween(1600, easing = LinearEasing)))
    val e = CssEaseOut.transform(t)
    Box(
        Modifier.fillMaxSize()
            .graphicsLayer {
                scaleX = 1 + 0.9f * e
                scaleY = 1 + 0.9f * e
                alpha = 0.55f * (1 - e)
            }
            .border(1.dp, C.fg, CircleShape)
    )
}

@Composable
private fun LogoCircle(size: Dp, logoW: Dp, logoH: Dp, ring: Boolean) {
    Box(Modifier.size(size), contentAlignment = Alignment.Center) {
        if (ring) RingPulse()
        Box(
            Modifier.size(size).clip(CircleShape).background(C.black).border(1.dp, C.lineSolid, CircleShape),
            contentAlignment = Alignment.Center,
        ) {
            Logo(width = logoW, height = logoH)
        }
    }
}

/** Bars as high as the talk's sound [level]; they stand still while there is none (muted, silent). */
@Composable
private fun Wave(bars: List<Int>, height: Dp, level: () -> Float) {
    Row(
        Modifier.height(height),
        horizontalArrangement = Arrangement.spacedBy(Space.s4),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        bars.forEachIndexed { i, h ->
            Box(
                Modifier.width(3.dp)
                    .height(h.dp)
                    .graphicsLayer { scaleY = barScale(level(), i) }
                    .clip(RoundedCornerShape(Radius.xs))
                    .background(C.fg)
            )
        }
    }
}

/**
 * A card's button surface: [fill], lighter under the pointer (a fade), the hand cursor; none of it while [onClick] is
 * null (a control drawn but off).
 */
@Composable
private fun Modifier.button(shape: Shape, fill: Color, onClick: (() -> Unit)?, label: String? = null): Modifier {
    val source = remember { MutableInteractionSource() }
    val hover by source.collectIsHoveredAsState()
    val base = clip(shape).background(fade(if (hover && onClick != null) lerpLight(fill) else fill))
    return if (onClick == null) base
    else
        base
            .hoverable(source)
            .clickable(source, null, onClickLabel = label, role = Role.Button, onClick = onClick)
            .pointerHoverIcon(PointerIcon.Hand)
}

/** [c] a step toward white (a dark fill) or toward grey (white), as the boards' :hover. */
private fun lerpLight(c: Color): Color =
    if (c.red + c.green + c.blue > 2.4f) c.copy(red = c.red * 0.88f, green = c.green * 0.88f, blue = c.blue * 0.88f)
    else Color(c.red + (1 - c.red) * 0.12f, c.green + (1 - c.green) * 0.12f, c.blue + (1 - c.blue) * 0.12f, c.alpha)

@Composable
private fun CallButton(
    text: String,
    fill: Color,
    ink: Color,
    iconSize: Dp,
    turned: Boolean,
    modifier: Modifier,
    onClick: () -> Unit,
) {
    Row(
        modifier.height(36.dp).button(RoundedCornerShape(Radius.lg), fill, onClick),
        horizontalArrangement = Arrangement.spacedBy(Space.s8, Alignment.CenterHorizontally),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        Icon(I.phoneFilled, iconSize, ink, if (turned) Modifier.rotate(135f) else Modifier)
        Text(text, style = ts(14, 600), color = ink)
    }
}

/** Board W-80: the incoming call, Answer and Decline (the device's buttons 0 and 1), the ring's seconds left. */
@Composable
fun CallCard(card: Card, now: Long, press: (String) -> Unit) {
    val left = ceil(((card.long("until") ?: now) - now) / 1000.0).toLong().coerceAtLeast(0)
    Column(Modifier.width(414.dp).pop(12.dp, CallPop).padding(Space.s16)) {
        Header("Clark", "now")
        Row(
            Modifier.padding(top = Space.s12),
            horizontalArrangement = Arrangement.spacedBy(Space.s14),
            verticalAlignment = Alignment.CenterVertically,
        ) {
            LogoCircle(48.dp, 17.dp, 26.dp, ring = true)
            Column {
                Text("Clark is calling", style = ts(16, 600))
                card.str("body")?.let { Text(it, style = ts(13), color = C.fg3) }
            }
        }
        Row(Modifier.padding(top = Space.s14).fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(Space.s8)) {
            CallButton("Answer", C.ok, C.black, 16.dp, false, Modifier.weight(1f)) { press("0") }
            CallButton("Decline", C.danger, C.white, 18.dp, true, Modifier.weight(1f)) { press("1") }
        }
        Row(
            Modifier.padding(top = Space.s10),
            horizontalArrangement = Arrangement.spacedBy(Space.s6),
            verticalAlignment = Alignment.CenterVertically,
        ) {
            Icon(I.wave, 12.dp, C.fg4)
            Text("Ringing · $left s left", style = ts(12), color = C.fg4)
        }
    }
}

/** Board W-87: the control notice, a 4 px bar that empties over its seconds, no buttons. */
@Composable
fun NoticeCard(card: Card, now: Long) {
    val until = card.long("until") ?: now
    val total = (until - card.came).coerceAtLeast(1)
    val left = ceil((until - now) / 1000.0).toLong().coerceAtLeast(0)
    Column(Modifier.width(398.dp).pop(Radius.x2, C.overlay).padding(horizontal = Space.s16, vertical = Space.s14)) {
        Header("Clark", "now")
        Text(
            "Clark will take control in $left s",
            style = ts(14, 600, tnum = true),
            modifier = Modifier.padding(top = Space.s8),
        )
        card.str("purpose")?.let {
            Text(it, style = ts(13), color = C.fg2, modifier = Modifier.padding(top = Space.s2))
        }
        Box(
            Modifier.padding(top = Space.s12)
                .fillMaxWidth()
                .height(4.dp)
                .clip(RoundedCornerShape(Radius.xs))
                .background(C.tint4)
        ) {
            // Empties smoothly to the deadline (the card's [now] ticks only 5 times a second); reduced motion: those
            // steps.
            val k = ((until - now).toFloat() / total).coerceIn(0f, 1f)
            val bar = remember(card.tag) { Animatable(k) }
            val reduced = Motion.reduced.value
            LaunchedEffect(until, reduced) {
                if (reduced) return@LaunchedEffect
                val left = until - System.currentTimeMillis()
                bar.snapTo((left.toFloat() / total).coerceIn(0f, 1f))
                bar.animateTo(0f, tween(left.coerceIn(0, Int.MAX_VALUE.toLong()).toInt(), easing = LinearEasing))
            }
            val shown = if (reduced) k else bar.value
            Box(Modifier.fillMaxHeight().fillMaxWidth(shown).clip(RoundedCornerShape(Radius.xs)).background(C.fg))
        }
        Text(
            "Press Copilot to take back control",
            style = ts(12),
            color = C.fg3,
            modifier = Modifier.padding(top = Space.s8),
        )
    }
}

@Composable
private fun Round(size: Dp, fill: Color, label: String, onClick: (() -> Unit)?, content: @Composable () -> Unit) {
    Box(Modifier.size(size).button(CircleShape, fill, onClick, label), contentAlignment = Alignment.Center) {
        content()
    }
}

/** Board W-89: talking to Clark outside a call; Mute and End. Muted, Mute takes the board's "on" look (white). */
@Composable
fun PillCard(card: Card, now: Long, level: () -> Float = { 0f }, press: (String) -> Unit) {
    val muted = card.flag("muted")
    Row(
        Modifier.width(364.dp).height(64.dp).pop(Radius.x2, C.overlay).padding(horizontal = Space.s12),
        horizontalArrangement = Arrangement.spacedBy(Space.s12),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        LogoCircle(40.dp, 18.dp, 27.dp, ring = false)
        Column(Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(Space.s2)) {
            Text(talkLabel(card.str("state")), style = ts(14, 600, 1.3), maxLines = 1)
            Text(
                "Talk · ${mmss(now - (card.long("since") ?: now))}",
                style = ts(12, 400, 1.3, tnum = true),
                color = C.fg3,
                maxLines = 1,
            )
        }
        Wave(listOf(8, 16, 24, 14, 20, 10), 26.dp, level)
        Round(40.dp, if (muted) C.fg else C.tint3, "Mute", { press("mute") }) {
            Icon(I.mic, 18.dp, if (muted) C.black else C.fg)
        }
        Round(40.dp, C.danger, "End talk", { press("end") }) { Icon(CloseBold, 17.dp, C.white) }
    }
}

@Composable
private fun CallAction(label: String, fill: Color, onClick: (() -> Unit)?, icon: @Composable () -> Unit) {
    Column(horizontalAlignment = Alignment.CenterHorizontally, verticalArrangement = Arrangement.spacedBy(Space.s6)) {
        Round(48.dp, fill, label, onClick, icon)
        Text(label, style = ts(12), color = C.fg3)
    }
}

/**
 * Board W-81: the call window. Mute and End answer the device; Speaker is drawn off, as the device has no speaker
 * switch; the close mark folds the window into the pill ([close]).
 */
@Composable
fun InCallCard(card: Card, now: Long, level: () -> Float = { 0f }, press: (String) -> Unit, close: () -> Unit) {
    val muted = card.flag("muted")
    val connecting = card.str("state") == "connecting" && card.str("text") == null
    Column(
        Modifier.width(362.dp).height(486.dp).pop(16.dp, CallPop).padding(horizontal = Space.s20, vertical = Space.s22),
        horizontalAlignment = Alignment.CenterHorizontally,
    ) {
        Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
            Logo(width = 10.dp, height = 15.dp)
            Spacer(Modifier.width(Space.s8))
            Text("Call", style = ts(12), color = C.fg3)
            Spacer(Modifier.weight(1f))
            Box(
                Modifier.size(18.dp).button(CircleShape, Color.Transparent, close, "Close"),
                contentAlignment = Alignment.Center,
            ) {
                Icon(I.close, 12.dp, C.fg4)
            }
        }
        Spacer(Modifier.height(Space.s32))
        LogoCircle(84.dp, 30.dp, 45.dp, ring = true)
        Text("Clark", style = ts(20, 600), modifier = Modifier.padding(top = Space.s16))
        Text(
            if (connecting) talkLabel("connecting") else mmss(now - (card.long("since") ?: now)),
            style = ts(13, tnum = true),
            color = C.fg3,
        )
        Spacer(Modifier.height(Space.s18))
        Wave(listOf(8, 14, 22, 30, 18, 26, 12, 20, 10), 32.dp, level)
        card.str("text")?.let {
            Text(
                it,
                style = ts(13),
                color = C.fg3,
                textAlign = TextAlign.Center,
                modifier = Modifier.padding(top = Space.s10),
            )
        }
        Spacer(Modifier.weight(1f))
        Row(horizontalArrangement = Arrangement.spacedBy(Space.s22), verticalAlignment = Alignment.Bottom) {
            CallAction("Mute", if (muted) C.fg else C.tint3, { press("mute") }) {
                Icon(I.mic, 18.dp, if (muted) C.black else C.fg)
            }
            // Drawn off: the device has no speaker switch, so it neither looks on nor takes a click.
            CallAction("Speaker", C.tint3, null) { Icon(I.wave, 18.dp, C.fg4) }
            CallAction("End", C.danger, { press("end") }) { Icon(I.phoneFilled, 18.dp, C.white, Modifier.rotate(135f)) }
        }
    }
}

/** Board W-82 with the owner's rule: Confirm (a voice talk with Clark) and Dismiss only, over the board's scrim. */
@Composable
fun CriticalScreen(card: Card, press: (String) -> Unit, appear: () -> Float = { 1f }) {
    // the board's placement: left 50% - 260, top 50% - 190 (its content-box width makes it sit 24 right of centre)
    // [appear] 0..1: the scrim fades in and the card grows from 96% with it (Overlays).
    BoxWithConstraints(Modifier.fillMaxSize().graphicsLayer { alpha = appear() }.background(Scrim)) {
        Box(
            Modifier.offset(maxWidth / 2 - 260.dp, maxHeight / 2 - 190.dp).graphicsLayer {
                val k = 0.96f + 0.04f * appear()
                scaleX = k
                scaleY = k
            }
        ) {
            CriticalCard(card, press)
        }
    }
}

@Composable
fun CriticalCard(card: Card, press: (String) -> Unit) {
    val linked = card.flag("linked")
    val t by rememberInfiniteTransition().calmFloat(0f, 1f, infiniteRepeatable(tween(1400, easing = LinearEasing)))
    val q = CssEaseInOut.transform(if (t < 0.5f) t * 2 else (1 - t) * 2) // keyframes alarm: 0% / 100% rest, 50% peak
    Column(
        Modifier.width(568.dp)
            .outerShadow(20.dp, C.black.copy(alpha = 0.9f), y = 40.dp, blur = 90.dp, spread = (-20).dp)
            .outerShadow(20.dp, C.danger.copy(alpha = 0.35f * (1 - q)), spread = (10 * q).dp)
            .outerShadow(20.dp, C.danger.copy(alpha = 0.55f + 0.35f * q), spread = 1.dp)
            .clip(RoundedCornerShape(Radius.card))
            .background(Alarm)
            .padding(horizontal = Space.s24, vertical = Space.s22)
    ) {
        Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(Space.s10)) {
            Box(Modifier.size(34.dp).clip(CircleShape).background(DangerTint), contentAlignment = Alignment.Center) {
                Icon(I.warning, 18.dp, C.dangerFg)
            }
            Column {
                Text("CRITICAL", style = ts(12, 600, 1.3).copy(letterSpacing = 0.08.em), color = C.dangerFg)
                Text("Clark · ${card.str("time") ?: hm(card.came)}", style = ts(12, 400, 1.3), color = C.fg3)
            }
            Spacer(Modifier.weight(1f))
            Row(
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(Space.s6),
            ) {
                Icon(I.bell, 13.dp, if (linked) C.fg3 else C.warn)
                Text(if (linked) "Sounding" else "Not connected", style = ts(12), color = if (linked) C.fg3 else C.warn)
            }
        }
        Text(card.str("title").orEmpty(), style = ts(18, 600, 1.4), modifier = Modifier.padding(top = Space.s16))
        card.str("body")?.let {
            Text(it, style = ts(14, 400, 1.6), color = C.fg2, modifier = Modifier.padding(top = Space.s8))
        }
        // At the right, Confirm last, as every other card and dialog (owner, 2026-12-21)
        Row(
            Modifier.fillMaxWidth().padding(top = Space.s20),
            horizontalArrangement = Arrangement.spacedBy(Space.s8, Alignment.End),
        ) {
            Box(
                Modifier.height(36.dp)
                    .button(CircleShape, C.glassBase, { press("dismiss") })
                    .border(1.dp, C.tint4, CircleShape)
                    .padding(horizontal = Space.s14),
                contentAlignment = Alignment.Center,
            ) {
                Text("Dismiss", style = ts(13), color = C.fg)
            }
            Box(
                Modifier.height(36.dp)
                    .button(CircleShape, if (linked) C.fg else C.tint3, if (linked) ({ press("confirm") }) else null)
                    .padding(horizontal = Space.s18),
                contentAlignment = Alignment.Center,
            ) {
                Text("Confirm", style = ts(13, 500), color = if (linked) C.black else C.fg4)
            }
        }
        Text(
            if (linked) "Sounds until you confirm or dismiss it on any device. Confirm starts a voice talk with Clark."
            else "Confirm is available once this PC is connected. Dismiss works now and is sent later.",
            style = ts(12),
            color = C.fg4,
            modifier = Modifier.padding(top = Space.s12),
        )
    }
}
