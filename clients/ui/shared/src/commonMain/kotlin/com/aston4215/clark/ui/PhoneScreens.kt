package com.aston4215.clark.ui

import androidx.compose.animation.core.Animatable
import androidx.compose.animation.core.EaseInOut
import androidx.compose.animation.core.EaseOut
import androidx.compose.animation.core.RepeatMode
import androidx.compose.animation.core.Spring
import androidx.compose.animation.core.infiniteRepeatable
import androidx.compose.animation.core.rememberInfiniteTransition
import androidx.compose.animation.core.snap
import androidx.compose.animation.core.spring
import androidx.compose.animation.core.tween
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.gestures.Orientation
import androidx.compose.foundation.gestures.draggable
import androidx.compose.foundation.gestures.rememberDraggableState
import androidx.compose.foundation.interaction.MutableInteractionSource
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.WindowInsets
import androidx.compose.foundation.layout.asPaddingValues
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.offset
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.systemBars
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.alpha
import androidx.compose.ui.draw.clip
import androidx.compose.ui.draw.drawBehind
import androidx.compose.ui.draw.rotate
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.geometry.Size
import androidx.compose.ui.graphics.Brush
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.drawscope.scale
import androidx.compose.ui.graphics.graphicsLayer
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.role
import androidx.compose.ui.semantics.selected
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.unit.Dp
import androidx.compose.ui.unit.IntOffset
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.em
import androidx.compose.ui.unit.sp
import kotlin.math.abs
import kotlin.math.roundToInt
import kotlinx.coroutines.launch

// The phone's native full-screen windows, from boards A-30 CallIncomingPhone, A-31 InCallPhone, A-32 CriticalPhone
// and A-38 ClearStopPhone. The status bar and the home bar are the system's: [bars] keeps the boards' content
// below and above them (the shots pass the boards' 36 and 34). What is not private the watch's own screens use too.

val callBg = Brush.verticalGradient(0f to Color(0xFF1E2A2F), 0.45f to Color(0xFF141B1F), 1f to Color(0xFF0C1013))
private val markBg = Color(0xFF2B3A40)
val callSub = Color(0xFFB7C2C6)
private val callMeta = Color(0xFF8A979C)
val answerGreen = Color(0xFF1DB954)
val endRed = Color(0xFFF2432F)
val timerGreen = Color(0xFF8FD19E)
private val keyFg = Color(0xFFE6EEF0)
private val keyOnFg = Color(0xFF0C1013)
private val keyLabel = Color(0xFFC9D3D6)

/** The boards' text: Inter/Pretendard at [size], line 1.5 unless given. */
@Composable
private fun style(size: Float, weight: Int = 400, line: Float = 1.5f, tracking: Float = 0f, tnum: Boolean = false) =
    T.body.copy(
        fontSize = size.sp,
        lineHeight = (size * line).sp,
        fontWeight = FontWeight(weight),
        letterSpacing = tracking.em,
        fontFeatureSettings = if (tnum) "tnum" else null,
    )

private object P { // the boards' phone icons, 24 grid
    val record =
        Glyph("""<circle cx="12" cy="12" r="7"/><circle cx="12" cy="12" r="3" fill="currentColor"/>""", 24f, 1.7f)
    val video =
        Glyph("""<rect x="3" y="7" width="12" height="10" rx="2"/><path d="M15 10.5 21 7v10l-6-3.5"/>""", 24f, 1.7f)
    val bluetooth = Glyph("""<path d="M7 7l10 10-5 5V2l5 5L7 17"/>""", 24f, 1.7f)
    val speaker =
        Glyph(
            """<path d="M4 9.5v5h4l5 4v-13l-5 4z"/><path d="M16.5 8.5a5 5 0 0 1 0 7M19 6a8.5 8.5 0 0 1 0 12"/>""",
            24f,
            1.7f,
        )
    val mute =
        Glyph(
            """<rect x="9" y="3" width="6" height="11" rx="3"/><path d="M5.5 11a6.5 6.5 0 0 0 13 0M12 17.5V21M4 4l16 16"/>""",
            24f,
            1.7f,
        )
    val keypad =
        Glyph(
            (listOf(7 to 6, 12 to 6, 17 to 6, 7 to 11, 12 to 11, 17 to 11, 7 to 16, 12 to 16, 17 to 16).joinToString(
                ""
            ) { (x, y) ->
                """<circle cx="$x" cy="$y" r="1.3" fill="currentColor"/>"""
            }) + """<circle cx="12" cy="20.5" r="1.3" fill="currentColor"/>""",
            24f,
            1.7f,
        )
}

/** Clark's mark in the boards' circle; the mark is drawn larger than the boards' (owner: a bigger Clark mark). */
@Composable
fun MarkCircle(size: Dp) {
    Box(Modifier.size(size).clip(CircleShape).background(markBg), contentAlignment = Alignment.Center) {
        Logo(width = size * 0.54f, height = size * 0.8f)
    }
}

/** A round call button, [size] wide, with the phone glyph turned [turn] degrees (135: hang up). */
@Composable
private fun CallButton(color: Color, turn: Float, modifier: Modifier = Modifier, size: Dp = 72.dp) {
    Box(modifier.size(size).clip(CircleShape).background(color), contentAlignment = Alignment.Center) {
        Icon(I.phoneFilled, 30.dp, C.white, Modifier.rotate(turn))
    }
}

/** Two chevrons that nudge 6 toward [way] (+1 right, -1 left) every 1.4 s, as the boards' `nudge`. */
@Composable
private fun Nudge(way: Int, modifier: Modifier = Modifier) {
    val x by
        rememberInfiniteTransition()
            .calmFloat(0f, 6f * way, infiniteRepeatable(tween(700, easing = EaseInOut), RepeatMode.Reverse))
    Row(modifier.offset(x = x.dp), horizontalArrangement = Arrangement.spacedBy(Space.s2)) {
        repeat(2) { Icon(if (way > 0) I.chevronRight else I.back, 14.dp, Color(1f, 1f, 1f, 0.35f)) }
    }
}

/**
 * A call button the owner taps, or slides toward [way] past a third of the row (One UI); let go short, it springs back.
 */
@Composable
private fun SlideButton(color: Color, turn: Float, way: Int, label: String, onAct: () -> Unit) {
    val x = remember { Animatable(0f) }
    val scope = rememberCoroutineScope()
    val far = with(LocalDensity.current) { 96.dp.toPx() }
    CallButton(
        color,
        turn,
        Modifier.offset { IntOffset(x.value.roundToInt(), 0) }
            .draggable(
                rememberDraggableState { d ->
                    scope.launch {
                        x.snapTo(
                            if (way > 0) (x.value + d).coerceIn(0f, far * 1.5f)
                            else (x.value + d).coerceIn(-far * 1.5f, 0f)
                        )
                    }
                },
                Orientation.Horizontal,
                onDragStopped = {
                    if (abs(x.value) >= far) onAct()
                    x.animateTo(
                        0f,
                        if (Motion.reduced.value) snap()
                        else spring(dampingRatio = 0.7f, stiffness = Spring.StiffnessMediumLow),
                    )
                },
            )
            .clickable(onClick = onAct)
            .semantics {
                contentDescription = label
                role = Role.Button
            },
    )
}

/** Board A-30: Clark is calling. [sub]: the third line (the reports waiting), or none. */
@Composable
fun IncomingCallScreen(
    sub: String?,
    onAnswer: () -> Unit,
    onDecline: () -> Unit,
    onMessage: () -> Unit,
    bars: PaddingValues = WindowInsets.systemBars.asPaddingValues(),
) {
    Column(
        Modifier.fillMaxSize().background(callBg).padding(bars),
        horizontalAlignment = Alignment.CenterHorizontally,
    ) {
        Text("Clark", Modifier.padding(top = 70.dp), C.fg, style = style(34f, tracking = -0.01f))
        Text("Clark voice call", Modifier.padding(top = Space.s6), callSub, style = style(15f))
        sub?.let { Text(it, Modifier.padding(top = Space.s2), callMeta, style = style(13f)) }
        Box(Modifier.padding(top = 70.dp)) { MarkCircle(112.dp) }
        Spacer(Modifier.weight(1f))
        Row(
            Modifier.fillMaxWidth().padding(horizontal = 36.dp),
            horizontalArrangement = Arrangement.SpaceBetween,
            verticalAlignment = Alignment.CenterVertically,
        ) {
            Row(verticalAlignment = Alignment.CenterVertically) {
                SlideButton(answerGreen, 0f, 1, "Answer", onAnswer)
                Nudge(1, Modifier.padding(start = Space.s10))
            }
            Row(verticalAlignment = Alignment.CenterVertically) {
                Nudge(-1, Modifier.padding(end = Space.s10))
                SlideButton(endRed, 135f, -1, "Decline", onDecline)
            }
        }
        Column(
            Modifier.padding(top = 34.dp, bottom = 34.dp).clickable(onClick = onMessage),
            horizontalAlignment = Alignment.CenterHorizontally,
            verticalArrangement = Arrangement.spacedBy(Space.s2),
        ) {
            Icon(I.chevronRight, 14.dp, callSub, Modifier.rotate(-90f))
            Text("Decline and write", color = callSub, style = style(13.5f))
        }
    }
}

/** One key of the in-call grid: [on] is the board's lit key (Speaker); a null [onClick] is a dimmed key. */
@Composable
private fun CallKey(glyph: Glyph, label: String, on: Boolean, onClick: (() -> Unit)?, modifier: Modifier) {
    Column(
        modifier.alpha(if (onClick == null) 0.4f else 1f),
        horizontalAlignment = Alignment.CenterHorizontally,
        verticalArrangement = Arrangement.spacedBy(Space.s8),
    ) {
        Box(
            Modifier.size(64.dp)
                .clip(CircleShape)
                .background(fade(if (on) keyFg else C.tint3, Motion.SCRIM))
                .then(if (onClick != null) Modifier.clickable(onClick = onClick) else Modifier)
                .semantics {
                    contentDescription = label
                    if (onClick != null) selected = on
                },
            contentAlignment = Alignment.Center,
        ) {
            Icon(glyph, 24.dp, fade(if (on) keyOnFg else keyFg, Motion.SCRIM))
        }
        Text(label, color = keyLabel, style = style(13f))
    }
}

/**
 * Board A-31: on a call with Clark. [line]: what Clark said last, or none; [bluetooth] null when no Bluetooth device is
 * there (the key dims as Record and Video call). [elapsed] null: answered here, the talk is not open yet; the keys that
 * need it are null and dimmed. Keypad has nothing to dial on a call with Clark, so it is dimmed too.
 */
@Composable
fun InCallScreen(
    elapsed: String?,
    line: String?,
    speaker: Boolean,
    bluetooth: Boolean?,
    muted: Boolean,
    onBluetooth: (() -> Unit)?,
    onSpeaker: (() -> Unit)?,
    onMute: (() -> Unit)?,
    onEnd: () -> Unit,
    bars: PaddingValues = WindowInsets.systemBars.asPaddingValues(),
) {
    Column(
        Modifier.fillMaxSize().background(callBg).padding(bars),
        horizontalAlignment = Alignment.CenterHorizontally,
    ) {
        Box(Modifier.padding(top = Space.s48)) { MarkCircle(88.dp) }
        Text("Clark", Modifier.padding(top = Space.s18), C.fg, style = style(28f))
        Text(
            elapsed ?: talkLabel("connecting"),
            Modifier.padding(top = Space.s4),
            if (elapsed == null) callSub else timerGreen,
            style = style(16f, tnum = true),
        )
        line?.let {
            Text(
                it,
                Modifier.padding(top = Space.s14, start = 34.dp, end = 34.dp),
                callSub,
                textAlign = TextAlign.Center,
                style = style(13.5f, line = 1.55f),
            )
        }
        Spacer(Modifier.weight(1f))
        Column(
            Modifier.fillMaxWidth().padding(horizontal = 30.dp),
            verticalArrangement = Arrangement.spacedBy(Space.s22),
        ) {
            Row {
                CallKey(P.record, "Record", false, null, Modifier.weight(1f))
                CallKey(P.video, "Video call", false, null, Modifier.weight(1f))
                CallKey(
                    P.bluetooth,
                    "Bluetooth",
                    bluetooth == true,
                    onBluetooth.takeIf { bluetooth != null },
                    Modifier.weight(1f),
                )
            }
            Row {
                CallKey(P.speaker, "Speaker", speaker, onSpeaker, Modifier.weight(1f))
                CallKey(P.mute, "Mute", muted, onMute, Modifier.weight(1f))
                CallKey(P.keypad, "Keypad", false, null, Modifier.weight(1f))
            }
        }
        CallButton(endRed, 135f, Modifier.padding(top = 30.dp, bottom = 30.dp).clickable(onClick = onEnd))
    }
}

/**
 * The alarm's red ground: radial-gradient(120% 70% at 50% 18%), a circle of the vertical radius squeezed to the
 * ellipse.
 */
fun Modifier.criticalGround(): Modifier = drawBehind {
    val ry = size.height * 0.7f
    val c = Offset(size.width / 2, size.height * 0.18f)
    scale(size.width * 1.2f / ry, 1f, c) {
        drawRect(
            Brush.radialGradient(
                0f to Color(0xFF3A0E0B),
                0.55f to Color(0xFF120403),
                1f to C.black,
                center = c,
                radius = ry,
            ),
            Offset(c.x - ry * 2, 0f),
            Size(ry * 4, size.height),
        )
    }
}

/**
 * Board A-32: a critical report over everything. Only Confirm (a talk with Clark about it) and Dismiss (owner rule).
 * [meta]: "Clark · 14:31"; [body]: the text under the title, or none.
 */
@Composable
fun CriticalScreen(
    title: String,
    body: String?,
    meta: String,
    onConfirm: () -> Unit,
    onDismiss: () -> Unit,
    bars: PaddingValues = WindowInsets.systemBars.asPaddingValues(),
) {
    val pulse by rememberInfiniteTransition().calmFloat(0f, 1f, infiniteRepeatable(tween(1600, easing = EaseOut)))
    Column(Modifier.fillMaxSize().criticalGround().padding(bars).padding(horizontal = Space.s24)) {
        Column(Modifier.fillMaxWidth().padding(top = Space.s40), horizontalAlignment = Alignment.CenterHorizontally) {
            Box(Modifier.size(76.dp), contentAlignment = Alignment.Center) {
                Box(
                    Modifier.fillMaxSize()
                        .graphicsLayer {
                            scaleX = 1f + 1.2f * pulse
                            scaleY = scaleX
                            alpha = 0.6f * (1f - pulse)
                        }
                        .border(1.5.dp, C.danger, CircleShape)
                )
                Box(
                    Modifier.fillMaxSize().clip(CircleShape).background(C.danger.copy(alpha = 0.16f)),
                    contentAlignment = Alignment.Center,
                ) {
                    Icon(I.warning, 34.dp, C.dangerFg)
                }
            }
            Text("CRITICAL", Modifier.padding(top = Space.s22), C.dangerFg, style = style(13f, 600, tracking = 0.1f))
            Text(meta, Modifier.padding(top = Space.s4), C.fg3, style = style(13f))
            Text(
                title,
                Modifier.padding(top = Space.s16),
                C.fg,
                textAlign = TextAlign.Center,
                style = style(22f, 600, 1.3f, -0.01f),
            )
            body?.let {
                Text(
                    it,
                    Modifier.padding(top = Space.s12),
                    C.fg2,
                    textAlign = TextAlign.Center,
                    style = style(14f, line = 1.6f),
                )
            }
        }
        Spacer(Modifier.weight(1f))
        Column(
            Modifier.fillMaxWidth().padding(bottom = Space.s28),
            verticalArrangement = Arrangement.spacedBy(Space.s12),
        ) {
            PillButton("Confirm", C.fg, C.black, 600, onConfirm, Modifier.fillMaxWidth().height(56.dp), textSize = 16f)
            PillButton(
                "Dismiss",
                C.tint3,
                C.fg,
                500,
                onDismiss,
                Modifier.fillMaxWidth().height(56.dp).border(1.dp, C.tint4, CircleShape),
                textSize = 16f,
            )
            Text(
                "Confirm starts a voice talk with Clark about this alert",
                Modifier.fillMaxWidth(),
                C.fg4,
                textAlign = TextAlign.Center,
                style = style(12f),
            )
        }
    }
}

@Composable
private fun PillButton(
    text: String,
    bg: Color,
    fg: Color,
    weight: Int,
    onClick: () -> Unit,
    modifier: Modifier,
    textSize: Float = 14f,
    icon: Glyph? = null,
) {
    Row(
        modifier.clip(CircleShape).background(bg).clickable(onClick = onClick),
        horizontalArrangement = Arrangement.spacedBy(Space.s8, Alignment.CenterHorizontally),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        icon?.let { Icon(it, 14.dp, fg) }
        Text(text, color = fg, style = style(textSize, weight, line = 1.2f))
    }
}

/**
 * Board A-38: the sheet before Clark resumes after the emergency stop on the phone, over the chat. [onClear] asks for
 * the phone's unlock, then sends.
 */
@Composable
fun ClearStopSheet(onCancel: () -> Unit, onClear: () -> Unit) {
    val shown by entered() // the scrim fades in and the sheet rises from the bottom edge
    Box(
        Modifier.fillMaxSize().background(Color(0f, 0f, 0f, 0.6f * shown)).clickable(onClick = onCancel),
        contentAlignment = Alignment.BottomCenter,
    ) {
        Column(
            Modifier.graphicsLayer { translationY = (1f - shown) * size.height }
                .padding(Space.s8)
                .fillMaxWidth()
                .clip(RoundedCornerShape(Radius.sheet))
                .background(C.surface3)
                .clickable(remember { MutableInteractionSource() }, null) {}
                .padding(start = Space.s20, end = Space.s20, top = Space.s22, bottom = Space.s18),
            verticalArrangement = Arrangement.spacedBy(Space.s10),
        ) {
            Box(
                Modifier.size(44.dp).clip(CircleShape).background(C.danger.copy(alpha = 0.16f)),
                contentAlignment = Alignment.Center,
            ) {
                Icon(I.stop, 20.dp, C.dangerFg)
            }
            Text("Resume Clark?", color = C.fg, style = style(20f, 600))
            Text(
                "Agents and open tasks continue, calls may ring and Clark may control your devices. Unlock your phone to confirm.",
                color = C.fg3,
                style = style(14f, line = 1.6f),
            )
            Row(Modifier.padding(top = Space.s8), horizontalArrangement = Arrangement.spacedBy(Space.s8)) {
                PillButton(
                    "Cancel",
                    C.glassBase,
                    C.fg,
                    400,
                    onCancel,
                    Modifier.weight(1f).height(44.dp).border(1.dp, C.tint4, CircleShape),
                )
                PillButton(
                    "Resume Clark",
                    C.fg,
                    C.black,
                    600,
                    onClear,
                    Modifier.weight(1f).height(44.dp),
                    icon = I.lock,
                )
            }
        }
    }
}

/** mm:ss of [ms], the call timer. */
fun callClock(ms: Long): String {
    val s = (ms / 1000).coerceAtLeast(0)
    return "${(s / 60).toString().padStart(2, '0')}:${(s % 60).toString().padStart(2, '0')}"
}

/** A talk's state in words, from the talk itself (`DeviceVoice.state`, `PhoneVoice`). */
fun talkLabel(state: String?): String =
    when (state) {
        "connecting" -> "Connecting…"
        "muted" -> "Muted"
        "speaking" -> "Clark is speaking"
        "paused" -> "Paused"
        "moved" -> "Talking on another device"
        else -> "Listening"
    }
