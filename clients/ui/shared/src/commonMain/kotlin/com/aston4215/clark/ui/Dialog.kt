package com.aston4215.clark.ui

import androidx.compose.animation.AnimatedVisibility
import androidx.compose.animation.core.Animatable
import androidx.compose.animation.fadeIn
import androidx.compose.animation.fadeOut
import androidx.compose.animation.slideInVertically
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.interaction.MutableInteractionSource
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.ColumnScope
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.RowScope
import androidx.compose.foundation.layout.WindowInsets
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.offset
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.safeDrawing
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.layout.widthIn
import androidx.compose.foundation.layout.windowInsetsPadding
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.State
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.alpha
import androidx.compose.ui.draw.clip
import androidx.compose.ui.draw.shadow
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.graphicsLayer
import androidx.compose.ui.semantics.LiveRegionMode
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.heading
import androidx.compose.ui.semantics.liveRegion
import androidx.compose.ui.semantics.paneTitle
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.Dp
import androidx.compose.ui.unit.IntOffset
import androidx.compose.ui.unit.IntRect
import androidx.compose.ui.unit.IntSize
import androidx.compose.ui.unit.LayoutDirection
import androidx.compose.ui.unit.dp
import androidx.compose.ui.window.Popup
import androidx.compose.ui.window.PopupPositionProvider
import androidx.compose.ui.window.PopupProperties
import kotlinx.coroutines.delay

// What lies over the window: dialogs and the toast.

/** How many dialogs are up: a page that draws over the app's own drawing (the browser's) hides meanwhile. */
internal object Dialogs {
    var open by mutableStateOf(0)
}

/**
 * A dialog over the whole window, as the boards draw them: a dimmed window, a 20-radius panel, the title, the body and
 * the buttons at the bottom right; [onBack] adds a back button before the title. Drawn in-window (a popup at the
 * window's origin) on both platforms.
 */
@Composable
fun Dialog(
    title: String,
    onDismiss: () -> Unit,
    width: Dp = 440.dp,
    onBack: (() -> Unit)? = null,
    buttons: @Composable RowScope.() -> Unit,
    content: @Composable ColumnScope.() -> Unit,
) =
    DialogPanel(title, onDismiss, width) {
        Column(Modifier.padding(horizontal = Space.s24, vertical = Space.s22)) {
            Row(
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(Space.s6),
            ) {
                if (onBack != null) IconBtn(I.back, "Back", onBack, Modifier.offset(x = (-8).dp), size = 28.dp)
                Text(
                    title,
                    style = T.title3,
                    color = C.fg,
                    modifier = Modifier.offset(x = if (onBack != null) (-8).dp else 0.dp).semantics { heading() },
                )
            }
            Column(
                Modifier.weight(1f, fill = false).verticalScroll(rememberScrollState()).padding(top = Space.s14),
                verticalArrangement = Arrangement.spacedBy(Space.s14),
                content = content,
            )
            Row(
                Modifier.fillMaxWidth().padding(top = Space.s20),
                horizontalArrangement = Arrangement.spacedBy(Space.s8, Alignment.End),
                content = buttons,
            )
        }
    }

/** A dialog's dimmed window and its empty panel. */
@Composable
internal fun DialogPanel(title: String, onDismiss: () -> Unit, width: Dp, content: @Composable () -> Unit) {
    DisposableEffect(Unit) {
        Dialogs.open++
        onDispose { Dialogs.open-- }
    }
    Popup(
        popupPositionProvider = WindowOrigin,
        onDismissRequest = onDismiss,
        properties = PopupProperties(focusable = true),
    ) {
        // Inside the system bars and above the keyboard; the body scrolls when the panel would not fit.
        val shown = entered()
        Box(
            Modifier.fillMaxSize()
                .background(Color.Black.copy(alpha = 0.62f * shown.value))
                .clickable(remember { MutableInteractionSource() }, null, onClick = onDismiss)
                .windowInsetsPadding(WindowInsets.safeDrawing)
                .padding(Space.s16),
            contentAlignment = Alignment.Center,
        ) {
            Box(
                Modifier.widthIn(max = if (isPhone()) 358.dp else width)
                    .fillMaxWidth()
                    .graphicsLayer {
                        alpha = shown.value
                        scaleX = 0.96f + 0.04f * shown.value
                        scaleY = scaleX
                        translationY = (1 - shown.value) * 8.dp.toPx()
                    }
                    .shadow(40.dp, RoundedCornerShape(Radius.card))
                    .clip(RoundedCornerShape(Radius.card))
                    .background(C.pop)
                    .border(1.dp, C.tint4, RoundedCornerShape(Radius.card))
                    .clickable(remember { MutableInteractionSource() }, null) {}
                    .semantics { paneTitle = title }
            ) {
                content()
            }
        }
    }
}

/** 0 to 1 once, as a popup enters (dialogs, menus): 1 at once with reduced motion. */
@Composable
internal fun entered(ms: Int = Motion.PANEL): State<Float> {
    val a = remember { Animatable(if (Motion.reduced.value) 1f else 0f) }
    LaunchedEffect(Unit) { a.animateTo(1f, Motion.spec(ms)) }
    return a.asState()
}

/** Dialog body text (13, line 1.6, fg-3). */
@Composable fun DialogText(text: String, color: Color = C.fg3) = Text(text, style = T.para, color = color)

internal object WindowOrigin : PopupPositionProvider {
    override fun calculatePosition(
        anchorBounds: IntRect,
        windowSize: IntSize,
        layoutDirection: LayoutDirection,
        popupContentSize: IntSize,
    ) = IntOffset.Zero
}

/**
 * The app's one toast ("Saved"), the prototype's Toast.cs: a pill at the bottom centre, a green check badge (red x when
 * [show]n as bad), 1.6 s, one at a time (a new line replaces the one up and restarts the time), announced politely.
 */
object Toast {
    var text by mutableStateOf<String?>(null)
        private set

    var bad by mutableStateOf(false)
        private set

    private var shown by mutableStateOf(0)
    internal var up by mutableStateOf(false)
        private set

    fun show(line: String, bad: Boolean = false) {
        text = line
        this.bad = bad
        shown++
    }

    @Composable
    fun Host(modifier: Modifier = Modifier) {
        LaunchedEffect(shown) {
            if (text != null) {
                up = true
                delay(1600)
                up = false
            }
        }
        Box(
            modifier
                .fillMaxSize()
                .windowInsetsPadding(WindowInsets.safeDrawing)
                .padding(start = Space.s16, end = Space.s16, bottom = Space.s24),
            contentAlignment = Alignment.BottomCenter,
        ) {
            // fades in 200 while rising 4 over 400 (prototype Motion.Scrim, Motion.Toast); fades out 200 where it
            // stands
            AnimatedVisibility(
                up,
                enter =
                    fadeIn(Motion.spec(Motion.SCRIM)) +
                        slideInVertically(Motion.spec(Motion.TOAST)) { it / 10 }, // 4 of the pill's 40
                exit = fadeOut(Motion.spec(Motion.SCRIM)),
            ) {
                val pill = RoundedCornerShape(Radius.card)
                Row(
                    Modifier.widthIn(max = 480.dp)
                        .heightIn(min = 40.dp)
                        .shadow(16.dp, pill, ambientColor = Color.Black, spotColor = Color.Black)
                        .clip(pill)
                        .background(C.raised)
                        .border(1.dp, C.lineSolid, pill)
                        .semantics {
                            liveRegion = LiveRegionMode.Polite
                            contentDescription = text.orEmpty()
                        }
                        .padding(horizontal = Space.s16, vertical = Space.s8),
                    verticalAlignment = Alignment.CenterVertically,
                    horizontalArrangement = Arrangement.spacedBy(Space.s10),
                ) {
                    Box(
                        Modifier.size(16.dp).clip(CircleShape).background(if (bad) C.danger else C.ok),
                        contentAlignment = Alignment.Center,
                    ) {
                        Icon(if (bad) I.close else I.check, 12.dp, C.black)
                    }
                    Text(text.orEmpty(), style = T.label.copy(fontWeight = FontWeight.Normal), color = C.fg)
                }
            }
        }
    }
}
