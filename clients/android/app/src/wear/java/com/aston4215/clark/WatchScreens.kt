package com.aston4215.clark

import androidx.compose.animation.core.animateDpAsState
import androidx.compose.foundation.LocalIndication
import androidx.compose.foundation.ScrollState
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.interaction.MutableInteractionSource
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.BoxWithConstraints
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.ColumnScope
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.requiredSize
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.draw.drawWithContent
import androidx.compose.ui.draw.rotate
import androidx.compose.ui.focus.FocusRequester
import androidx.compose.ui.graphics.BlendMode
import androidx.compose.ui.graphics.Brush
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.CompositingStrategy
import androidx.compose.ui.graphics.graphicsLayer
import androidx.compose.ui.layout.Layout
import androidx.compose.ui.layout.onSizeChanged
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.TextStyle
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.Constraints
import androidx.compose.ui.unit.Density
import androidx.compose.ui.unit.Dp
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.em
import androidx.compose.ui.unit.min
import androidx.compose.ui.unit.sp
import androidx.wear.compose.foundation.AmbientMode
import androidx.wear.compose.foundation.pager.VerticalPager
import androidx.wear.compose.foundation.pager.rememberPagerState
import androidx.wear.compose.foundation.rememberAmbientModeManager
import androidx.wear.compose.foundation.requestFocusOnHierarchyActive
import androidx.wear.compose.foundation.rotary.RotaryScrollableDefaults
import androidx.wear.compose.foundation.rotary.rotaryScrollable
import androidx.wear.compose.material3.AppScaffold
import androidx.wear.compose.material3.ScrollIndicator
import androidx.wear.compose.material3.Text
import androidx.wear.compose.material3.VerticalPagerScaffold
import androidx.wear.compose.material3.onehandedgesture.OneHandedGestureAction
import androidx.wear.compose.material3.onehandedgesture.oneHandedGesture
import androidx.wear.compose.material3.onehandedgesture.rememberOneHandedGestureConfiguration
import com.aston4215.clark.ui.C
import com.aston4215.clark.ui.Glyph
import com.aston4215.clark.ui.I
import com.aston4215.clark.ui.Icon
import com.aston4215.clark.ui.MarkCircle
import com.aston4215.clark.ui.T
import com.aston4215.clark.ui.TalkOrb
import com.aston4215.clark.ui.answerGreen
import com.aston4215.clark.ui.callBg
import com.aston4215.clark.ui.callSub
import com.aston4215.clark.ui.criticalGround
import com.aston4215.clark.ui.endRed
import com.aston4215.clark.ui.num
import com.aston4215.clark.ui.talkLabel
import com.aston4215.clark.ui.timerGreen
import com.aston4215.clark.voice.TalkNow
import com.aston4215.clark.voice.Talking

// The approved picture. Every size is a share of the
// screen's
// width [d], so both watch sizes look like it; what a finger needs (48 dp) and the smallest text (12 sp) are the
// floors. On
// each page the words take the room they need and the orb or the mark above them gives way, so large text cuts nothing.

private val TOUCH = 52.dp

/** Text of [share] of the screen's width. */
@Composable
internal fun words(d: Dp, share: Float, weight: Int = 400): TextStyle {
    val size = maxOf(12f, d.value * share)
    return T.body.copy(
        fontSize = size.sp,
        lineHeight = (size * 1.32f).sp,
        fontWeight = FontWeight(weight),
        textAlign = TextAlign.Center,
    )
}

/** One line instead of the app: signed out, or why it reads health data. */
@Composable
fun Line(text: String) =
    BoxWithConstraints(Modifier.fillMaxSize().background(C.bg), contentAlignment = Alignment.Center) {
        Text(text, Modifier.padding(horizontal = maxWidth * .14f), C.fg, style = words(maxWidth, .062f))
    }

/**
 * The talk, and under it the settings. [follow] hears every change of the talk and the page; [opening] the talk page
 * again.
 */
@Composable
fun WatchApp(
    talk: Talking?,
    opening: Int,
    follow: suspend (Talking?, Boolean) -> Unit,
    onEnd: () -> Unit,
    settings: @Composable () -> Unit,
) =
    AppScaffold(Modifier.background(C.bg), timeText = {}) {
        val pages = rememberPagerState { 2 }
        LaunchedEffect(opening) { if (opening > 0) pages.scrollToPage(0) }
        val under = pages.currentPage == 1
        LaunchedEffect(talk, under) { follow(talk, under) }
        VerticalPagerScaffold(pages) {
            VerticalPager(pages) { page -> if (page == 0) TalkPage(talk, onEnd) else settings() }
        }
    }

/** A talk, or a [call]'s with its [clock]. Heard elsewhere (`movedTo`), it says where and offers End only. */
@Composable
fun TalkPage(talk: Talking?, onEnd: () -> Unit, call: Boolean = false, clock: String? = null) =
    BoxWithConstraints(Modifier.fillMaxSize().background(C.bg)) {
        val d = maxWidth
        val moved = talk?.movedTo
        val line = talk?.line.takeIf { talk?.state == "speaking" }
        val ambient = rememberAmbientModeManager().currentAmbientMode is AmbientMode.Ambient
        val web by animateDpAsState(d * if (call) .31f else if (moved != null || line != null) .35f else .44f)
        Column(
            Modifier.fillMaxSize()
                .padding(top = d * if (call) .065f else .086f, bottom = d * .21f - TOUCH / 2)
                .padding(horizontal = d * .12f),
            horizontalAlignment = Alignment.CenterHorizontally,
        ) {
            AsRoomAllows(web) { size ->
                // the web fills four fifths of its canvas, which may reach over the words' empty edge
                TalkOrb(
                    (moved != null || talk?.state == "speaking") && !ambient,
                    size / .8f,
                    Modifier.requiredSize(size / .8f),
                )
            }
            clock?.let { Text(it, color = timerGreen, style = words(d, .053f).num) }
            if (moved != null) {
                Text("Talking on", color = C.fg3, style = words(d, .053f))
                Text(
                    moved.ifEmpty { "another device" },
                    color = C.fg,
                    style = words(d, .062f, 500),
                    maxLines = 1,
                    overflow = TextOverflow.Ellipsis,
                )
            } else if (line != null)
                Text(line, color = C.fg, style = words(d, .062f), maxLines = 2, overflow = TextOverflow.Ellipsis)
            else Text(talkLabel(talk?.state ?: "connecting"), color = C.fg3, style = words(d, .053f))
            Spacer(Modifier.height(d * .035f))
            Row(horizontalArrangement = Arrangement.spacedBy(d * .05f)) {
                if (talk != null && moved == null)
                    Round(
                        I.mic,
                        if (talk.muted) "Unmute" else "Mute",
                        if (talk.muted) C.warn else C.surface3,
                        TalkNow::toggleMute,
                        tint = if (talk.muted) C.black else C.fg,
                    )
                if (call) Round(I.phoneFilled, "Hang up", endRed, onEnd, turn = 135f)
                else Round(I.close, "End", endRed, onEnd)
            }
        }
    }

/** Clark is calling. A double pinch answers, where the watch offers that gesture; nothing else takes it. */
@Composable
fun IncomingPage(sub: String?, onAnswer: () -> Unit, onDecline: () -> Unit) =
    BoxWithConstraints(Modifier.fillMaxSize().background(callBg)) {
        val d = maxWidth
        val button = maxOf(d * .25f, TOUCH)
        val touches = remember { MutableInteractionSource() }
        Column(
            Modifier.fillMaxSize().padding(top = d * .085f, bottom = d * .27f - button / 2),
            horizontalAlignment = Alignment.CenterHorizontally,
        ) {
            AsRoomAllows(d * .27f) { MarkCircle(it) }
            Text("Clark", color = C.fg, style = words(d, .093f))
            sub?.let { Text(it, color = callSub, style = words(d, .053f)) }
            Spacer(Modifier.height(d * .03f))
            Row(horizontalArrangement = Arrangement.spacedBy(d * .38f - button)) {
                Round(
                    I.phoneFilled,
                    "Answer",
                    answerGreen,
                    onAnswer,
                    button,
                    touches = touches,
                    modifier =
                        Modifier.oneHandedGesture(
                            rememberOneHandedGestureConfiguration(OneHandedGestureAction.Primary),
                            onGestureLabel = "answer",
                            interactionSource = touches,
                            onGesture = onAnswer,
                        ),
                )
                Round(I.phoneFilled, "Decline", endRed, onDecline, button, turn = 135f)
            }
        }
    }

/** An alarm: the two buttons never move, and a long text scrolls above them (finger or crown). */
@Composable
fun CriticalPage(title: String, body: String?, onConfirm: () -> Unit, onDismiss: () -> Unit) =
    BoxWithConstraints(Modifier.fillMaxSize().criticalGround()) {
        val d = maxWidth
        val scroll = rememberScrollState()
        val top = d * .06f
        var head by remember { mutableIntStateOf(0) } // the height of the sign and the title
        Column(Modifier.fillMaxSize().padding(bottom = d * .08f), horizontalAlignment = Alignment.CenterHorizontally) {
            BoxWithConstraints(Modifier.weight(1f).fillMaxWidth()) {
                val room = maxHeight - top
                Column(
                    Modifier.fillMaxSize()
                        .fadeBelow(scroll, d * .1f) { top.toPx() + head }
                        .requestFocusOnHierarchyActive()
                        .rotaryScrollable(RotaryScrollableDefaults.behavior(scroll), remember { FocusRequester() })
                        .verticalScroll(scroll)
                        .padding(top = top)
                        .padding(horizontal = d * .15f),
                    horizontalAlignment = Alignment.CenterHorizontally,
                ) {
                    SignAbove(room, d * .09f, Modifier.onSizeChanged { head = it.height }) {
                        Text("CRITICAL", color = C.dangerFg, style = words(d, .05f, 600).copy(letterSpacing = .1.em))
                        Text(title, color = C.fg, style = words(d, .071f, 600))
                    }
                    body?.let { Text(it, Modifier.padding(top = d * .02f), C.fg2, style = words(d, .058f)) }
                }
            }
            Spacer(Modifier.height(d * .015f)) // a two-line title at 40 mm leaves no more without scrolling
            Pill("Confirm", d, .75f, C.fg, C.black, onConfirm)
            Spacer(Modifier.height(d * .022f))
            Pill("Dismiss", d, .54f, C.tint4, C.fg, onDismiss)
        }
        if (scroll.canScrollForward || scroll.canScrollBackward)
            ScrollIndicator(scroll, Modifier.align(Alignment.CenterEnd))
    }

/** The warning sign, [wanted] wide, over the [words]; it gives way when that is what makes them fit into [room]. */
@Composable
private fun SignAbove(room: Dp, wanted: Dp, modifier: Modifier, words: @Composable () -> Unit) =
    Layout(
        {
            Icon(I.warning, wanted, C.dangerFg)
            Column(horizontalAlignment = Alignment.CenterHorizontally) { words() }
        },
        modifier,
    ) { (sign, text), constraints ->
        val below = text.measure(constraints.copy(minWidth = 0, minHeight = 0))
        val left = room.roundToPx() - below.height
        val size = if (left < 0) wanted.roundToPx() else minOf(wanted.roundToPx(), left)
        val above = sign.measure(Constraints.fixed(size, size))
        val width = maxOf(above.width, below.width)
        layout(width, above.height + below.height) {
            above.place((width - above.width) / 2, 0)
            below.place((width - below.width) / 2, above.height)
        }
    }

/**
 * The lower edge fades out over what is still below it, [height] at most: nothing when all of it is shown. A title that
 * is whole at rest, down to [title], stays clear of it.
 */
private fun Modifier.fadeBelow(scroll: ScrollState, height: Dp, title: Density.() -> Float) = graphicsLayer {
    compositingStrategy = if (scroll.canScrollForward) CompositingStrategy.Offscreen else CompositingStrategy.Auto
}
    .drawWithContent {
        drawContent()
        val fade = minOf(height.toPx(), (scroll.maxValue - scroll.value).toFloat())
        val whole = title().takeIf { it <= size.height + 1 } ?: 0f // 1: rounding
        val start = maxOf(size.height - fade, whole - scroll.value)
        if (scroll.canScrollForward && start < size.height)
            drawRect(
                Brush.verticalGradient(listOf(Color.Black, Color.Transparent), startY = start, endY = size.height),
                blendMode = BlendMode.DstIn,
            )
    }

@Composable
private fun Pill(text: String, d: Dp, width: Float, ground: Color, color: Color, onClick: () -> Unit) =
    Box(
        Modifier.size(d * width, maxOf(d * .2f, 48.dp))
            .clip(CircleShape)
            .background(ground)
            .clickable(role = Role.Button, onClick = onClick),
        contentAlignment = Alignment.Center,
    ) {
        Text(text, color = color, style = words(d, .062f, 600))
    }

/** What stands above the words: [wanted] wide, or as much as they leave. */
@Composable
private fun ColumnScope.AsRoomAllows(wanted: Dp, content: @Composable (Dp) -> Unit) =
    BoxWithConstraints(Modifier.weight(1f), contentAlignment = Alignment.TopCenter) {
        val size = min(wanted, maxHeight)
        Box(Modifier.size(size), contentAlignment = Alignment.Center) { content(size) }
    }

@Composable
private fun Round(
    glyph: Glyph,
    label: String,
    ground: Color,
    onClick: () -> Unit,
    size: Dp = TOUCH,
    tint: Color = C.white,
    turn: Float = 0f,
    touches: MutableInteractionSource? = null,
    modifier: Modifier = Modifier,
) =
    Box(
        modifier
            .size(size)
            .clip(CircleShape)
            .background(ground)
            .clickable(touches, LocalIndication.current, role = Role.Button, onClick = onClick)
            .semantics { contentDescription = label },
        contentAlignment = Alignment.Center,
    ) {
        Icon(glyph, size * .42f, tint, Modifier.rotate(turn))
    }
