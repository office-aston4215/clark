package com.aston4215.clark.ui

import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.hoverable
import androidx.compose.foundation.interaction.MutableInteractionSource
import androidx.compose.foundation.interaction.collectIsHoveredAsState
import androidx.compose.foundation.interaction.collectIsPressedAsState
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.offset
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.BasicTextField
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.LocalMinimumInteractiveComponentSize
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.runtime.getValue
import androidx.compose.runtime.key
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.alpha
import androidx.compose.ui.draw.clip
import androidx.compose.ui.focus.FocusRequester
import androidx.compose.ui.focus.focusRequester
import androidx.compose.ui.focus.onFocusChanged
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.SolidColor
import androidx.compose.ui.input.key.Key
import androidx.compose.ui.input.key.KeyEventType
import androidx.compose.ui.input.key.isShiftPressed
import androidx.compose.ui.input.key.key
import androidx.compose.ui.input.key.onPreviewKeyEvent
import androidx.compose.ui.input.key.type
import androidx.compose.ui.input.pointer.PointerIcon
import androidx.compose.ui.input.pointer.pointerHoverIcon
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.input.TextFieldValue
import androidx.compose.ui.unit.dp

// Where the owner types to Clark.

/**
 * The composer, value for value the prototype's Windows ChatView, on the phone too (D-FJ, D-FV, D-HU). The round button
 * sends, or stops Clark's answer while Clark answers and nothing is typed. Windows: Enter sends unless a Hangul
 * composition is open (the IME's Enter finishes the syllable), Shift+Enter breaks the line; Android: Enter breaks, the
 * button sends. [away]: Clark is out of reach, so messages wait here.
 */
@Composable
internal fun Composer(
    chat: ChatState,
    phone: Boolean,
    answering: Boolean,
    away: Boolean,
    focus: FocusRequester,
    onFocus: (Boolean) -> Unit,
    onTalk: () -> Unit,
) {
    fun submit() {
        val body = chat.draft.text.trim()
        if (body.isEmpty()) return
        chat.draft = TextFieldValue("") // at once: the message is already in the chat
        chat.send(body)
    }
    // Answering with nothing typed: the button stops the answer (prototype `Stopping`). Before that nothing runs to
    // stop.
    val stop = answering && chat.draft.text.isBlank()
    val onButton: () -> Unit = { if (stop) chat.stop() else submit() }
    // The phone's buttons are drawn as Windows' (30); a finger still reaches them in 48, which Compose adds without
    // layout.
    CompositionLocalProvider(LocalMinimumInteractiveComponentSize provides 0.dp) {
        Card(chat, phone, stop, away, focus, onFocus, onTalk, onButton, ::submit)
    }
}

/** Over the field while Clark is out of reach (8 below). */
@Composable
private fun Waits() =
    Column(Modifier.padding(bottom = Space.s8)) {
        Text("Messages wait until Clark is back", style = T.label.boxed, color = C.fg3)
        Text("What you type is kept and sent when it returns.", style = T.body.boxed, color = C.fg4)
    }

/**
 * A card 12 from the column's sides and bottom, padding 13 9 9 7 inside its 1 border, radius 12, Surface with a Stroke
 * border that turns Fg3 while the field has focus; a click anywhere on it focuses the field. The field is 14/22 as the
 * messages, 40 to six lines high; the text and its hint "Send to Clark…" (Fg3) start at the padding. Under it, 4 down
 * and 6 out to the left: Add (ghost 30, Fg2 at .35: it is not available yet), Talk (ghost 30, Fg3, 4 to its right), and
 * the 30 white circle at the right: arrow, a 12 spinner while the message is on its way, the 10 square while Clark
 * answers, a cross after a failure, all in black.
 */
@Composable
private fun Card(
    chat: ChatState,
    phone: Boolean,
    stop: Boolean,
    away: Boolean,
    focus: FocusRequester,
    onFocus: (Boolean) -> Unit,
    onTalk: () -> Unit,
    onButton: () -> Unit,
    submit: () -> Unit,
) {
    var focused by remember { mutableStateOf(false) }
    val shape = RoundedCornerShape(Radius.x2)
    val style = look().text
    Column(
        Modifier.padding(start = Space.s12, end = Space.s12, bottom = Space.s12)
            .fillMaxWidth()
            .clip(shape)
            .background(C.surface)
            .border(1.dp, if (focused) C.fg4 else C.lineSolid, shape)
            .clickable(remember { MutableInteractionSource() }, null) { runCatching { focus.requestFocus() } }
            .padding(start = Space.s14, top = Space.s10, end = Space.s10, bottom = Space.s8)
    ) { // Compose draws the border inside: 1 more than WPF's padding
        if (away) Waits()
        BasicTextField(
            chat.draft,
            { chat.draft = it },
            Modifier.fillMaxWidth()
                .padding(end = Space.s2)
                .heightIn(min = 40.dp, max = 156.dp)
                .focusRequester(focus)
                .onFocusChanged {
                    focused = it.isFocused
                    onFocus(it.isFocused)
                }
                .semantics { contentDescription = "Message to Clark" }
                .onPreviewKeyEvent { e ->
                    val enter = e.key == Key.Enter || e.key == Key.NumPadEnter
                    // An open composition (Hangul) is the IME's: its Enter commits the syllable, it never sends.
                    if (
                        !phone &&
                            sendsOnEnter(
                                e.type == KeyEventType.KeyDown,
                                enter,
                                e.isShiftPressed,
                                chat.draft.composition != null,
                            )
                    ) {
                        submit()
                        true
                    } else false
                },
            textStyle = style.copy(color = C.fg),
            cursorBrush = SolidColor(C.fg),
            maxLines = 6,
            decorationBox = { inner ->
                Box {
                    if (chat.draft.text.isEmpty()) Text("Send to Clark…", style = style, color = C.fg4)
                    inner()
                }
            },
        )
        Row(Modifier.padding(top = Space.s4).offset(x = (-6).dp), verticalAlignment = Alignment.CenterVertically) {
            IconBtn(
                I.add,
                "Add a file (not available yet)",
                {},
                Modifier.alpha(0.35f),
                size = 30.dp,
                color = C.fg3,
                enabled = false,
            )
            IconBtn(I.mic, "Talk to Clark", onTalk, Modifier.padding(start = Space.s4), size = 30.dp, color = C.fg4)
            Spacer(Modifier.weight(1f))
            val source = remember { MutableInteractionSource() }
            val lit by source.collectIsHoveredAsState()
            val pressed by source.collectIsPressedAsState()
            Box(
                Modifier.offset(x = 6.dp)
                    .alpha(if (pressed) 0.8f else 1f)
                    .focusRing(source, CircleShape)
                    .size(30.dp)
                    .clip(CircleShape)
                    .background(C.fg)
                    .background(if (lit) C.black.copy(alpha = 0.08f) else Color.Transparent) // prototype HoverDark
                    .hoverable(source)
                    .clickable(source, null, role = Role.Button, onClick = onButton)
                    .pointerHoverIcon(PointerIcon.Hand)
                    .semantics { contentDescription = if (stop) "Stop Clark's answer" else "Send" },
                contentAlignment = Alignment.Center,
            ) {
                when {
                    chat.sending && chat.draft.text.isBlank() ->
                        CircularProgressIndicator(Modifier.size(12.dp), color = C.black, strokeWidth = 1.5.dp)
                    stop -> Box(Modifier.size(10.dp).background(C.black, RoundedCornerShape(Radius.xs)))
                    chat.sendFailed -> Icon(I.close, 16.dp, C.black)
                    else -> Icon(I.send, 16.dp, C.black)
                }
            }
        }
    }
}

/**
 * Windows' Enter sends, never with Shift and never while an IME composition is open (the phone's Enter breaks: no
 * handler).
 */
fun sendsOnEnter(keyDown: Boolean, enter: Boolean, shift: Boolean, composing: Boolean): Boolean =
    keyDown && enter && !shift && !composing
