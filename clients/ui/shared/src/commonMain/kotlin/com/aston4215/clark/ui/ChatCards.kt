package com.aston4215.clark.ui

import androidx.compose.animation.animateContentSize
import androidx.compose.animation.core.animateFloatAsState
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.selection.SelectionContainer
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.key
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.draw.drawBehind
import androidx.compose.ui.draw.rotate
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.graphicsLayer
import androidx.compose.ui.input.key.key
import androidx.compose.ui.input.pointer.PointerIcon
import androidx.compose.ui.input.pointer.pointerHoverIcon
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.semantics.stateDescription
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.StateFlow
import kotlinx.serialization.json.JsonObject

// The cards among the messages: talks, calls, critical reports and approvals.

/** A closed talk among the messages (board ChatVoiceWin): where, from when to when, how long, how many turns. */
@Composable
internal fun TalkRecord(row: ChatRow, chat: ChatState, said: @Composable () -> Unit) {
    val item = row.item
    val at = item.str("at").orEmpty()
    val end = item.str("ended_at")
    val failed =
        item.str("failed")?.let { if (it == "mic") "the microphone was not available" else "speech did not work" }
    Record(
        I.wave,
        if (failed == null) C.fg3 else C.warn,
        "Talk on ${item.str("device") ?: "a device"}",
        listOfNotNull(
                span(at, end),
                end?.let { lasted(at, it) },
                failed,
                plural(item.int("turns"), "turn"),
            )
            .joinToString(" · "),
        row,
        chat,
        said = said,
    )
}

/**
 * A call among the messages: answered (where), declined, dropped, or missed (how long it rang); the last two say when
 * it rings again.
 */
@Composable
internal fun CallRecord(row: ChatRow, chat: ChatState, said: @Composable () -> Unit) {
    val item = row.item
    val at = item.str("at").orEmpty()
    val again = item.str("next_at")?.let { "calling again at ${clockTime(it)}" }
    when (item.str("outcome")) {
        "answered" ->
            Record(
                I.wave,
                C.fg3,
                "Call with Clark",
                listOfNotNull(
                        span(item.str("answered_at") ?: at, item.str("ended_at")),
                        item.str("device")?.let { "answered on $it" } ?: "answered",
                    )
                    .joinToString(" · "),
                row,
                chat,
                said = said,
            )
        "declined" ->
            Record(I.bell, C.fg3, "Declined call from Clark", "${clockTime(at)} · declined", row, chat, said = said)
        "dropped" ->
            Record(
                I.bell,
                C.warn,
                "Dropped call with Clark",
                listOfNotNull(clockTime(at), again).joinToString(" · "),
                row,
                chat,
                said = said,
            )
        else ->
            Record(
                I.bell,
                C.warn,
                "Missed call from Clark",
                listOfNotNull(
                        clockTime(at),
                        "rang ${secondsBetween(item.str("rang_from") ?: at, item.str("rang_until") ?: at)} s",
                        again,
                    )
                    .joinToString(" · "),
                row,
                chat,
                said = said,
            )
    }
}

/** A critical report in the talks' card: unfolded until it is read on a device, then folded to its first line. */
@Composable
internal fun CriticalRecord(item: JsonObject, chat: ChatState) {
    val body = item.str("body").orEmpty()
    val gist = remember(body) { firstWords(body) }
    val at = clockTime(item.str("at").orEmpty())
    val open = chat.unfolded[item.str("id").orEmpty()] ?: !item.flag("read")
    Record(
        I.warning,
        C.dangerFg,
        "Critical Alarm",
        if (open) at else listOfNotNull(at, gist).joinToString(" · "),
        ChatRow(item, listOf(item)),
        chat,
        open,
        1,
    ) {
        SelectionContainer {
            MarkdownBody(
                keepWords(body),
                look().text,
                C.fg,
                streaming = item.flag("streaming"),
                typing = false,
            )
        }
    }
}

private fun span(from: String, to: String?) =
    if (to == null) clockTime(from) else "${clockTime(from)} – ${clockTime(to)}"

/** "10 s", "3 min". */
internal fun lasted(from: String, to: String): String =
    secondsBetween(from, to).let { if (it < 60) "$it s" else "${(it + 30) / 60} min" }

private fun secondsBetween(from: String, to: String): Long = maxOf(0, isoSeconds(to) - isoSeconds(from))

/** Points right while folded, down while open. */
@Composable
private fun Chevron(open: Boolean) =
    Icon(
        I.chevronRight,
        12.dp,
        C.fg4,
        Modifier.rotate(animateFloatAsState(if (open) 90f else 0f, Motion.spec(Motion.PAGE)).value),
    )

/** The words of a talk or call under its card's head. */
@Composable
private fun Conversation(said: @Composable () -> Unit) {
    Box(Modifier.fillMaxWidth().height(1.dp).background(C.surface3))
    Column(Modifier.padding(Space.s12), verticalArrangement = Arrangement.spacedBy(look().gap)) { said() }
}

private fun Modifier.folds(open: Boolean, toggle: () -> Unit) =
    clickable(
            role = Role.Button,
            onClickLabel = if (open) "Fold the conversation" else "Show the conversation",
            onClick = toggle,
        )
        .pointerHoverIcon(PointerIcon.Hand)
        .semantics { stateDescription = if (open) "Unfolded" else "Folded" }

/** A closed talk's, call's or critical report's card: folded until it is pressed, with what was said in it (D-FJ). */
@Composable
private fun Record(
    icon: Glyph,
    tint: Color,
    title: String,
    sub: String,
    row: ChatRow,
    chat: ChatState,
    unfolded: Boolean = chat.unfolded[row.item.str("id").orEmpty()] == true,
    subLines: Int = Int.MAX_VALUE,
    said: @Composable () -> Unit,
) {
    val key = row.item.str("id").orEmpty()
    val open = row.said.isNotEmpty() && unfolded
    Column(
        Modifier.fillMaxWidth()
            .clip(RoundedCornerShape(Radius.xl))
            .border(1.dp, C.surface3, RoundedCornerShape(Radius.xl))
            .animateContentSize(Motion.spec(Motion.PAGE))
    ) {
        Row(
            Modifier.fillMaxWidth()
                .then(if (row.said.isEmpty()) Modifier else Modifier.folds(open) { chat.unfolded[key] = !open })
                .padding(horizontal = Space.s12, vertical = Space.s8),
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(Space.s10),
        ) {
            Icon(icon, 15.dp, tint)
            Column(Modifier.weight(1f)) {
                Text(title, style = T.bodySm.copy(lineHeight = 18.2.sp), color = C.fg)
                Text(
                    sub,
                    style = T.meta.copy(lineHeight = 16.8.sp),
                    color = C.fg4,
                    maxLines = subLines,
                    overflow = TextOverflow.Ellipsis,
                )
            }
            if (row.said.isNotEmpty()) Chevron(open)
        }
        if (open) Conversation(said)
    }
}

/**
 * A pending approval (approved chat window): what it does, the request, Decline and Approve (Windows: D and A keys).
 */
@Composable
fun ApprovalCard(a: JsonObject, keys: Boolean, modifier: Modifier = Modifier, decide: (Boolean) -> Unit) {
    // A and D are handled by the conversation as a whole (the newest card, while all of it shows, never while typing):
    // [keys] is true on that card only.
    Column(
        modifier
            .fillMaxWidth()
            .clip(RoundedCornerShape(Radius.lg))
            .background(C.surface)
            .border(1.dp, C.lineSolid, RoundedCornerShape(Radius.lg))
    ) {
        Row(
            Modifier.fillMaxWidth()
                .drawBehind {
                    edge(Side.Bottom, C.surface3)
                }
                .padding(horizontal = Space.s14, vertical = Space.s10),
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(Space.s8),
        ) {
            Icon(I.shield, 14.dp, C.fg)
            // What it does, whole: this title is what the owner approves.
            Text(requestTitle(a), style = T.label, color = C.fg, modifier = Modifier.weight(1f))
            Text(agentName(a.str("agent").orEmpty()), style = T.meta, color = C.fg4, maxLines = 1)
        }
        // The request scrolls inside a card of at most 220 (prototype); a long payload never grows the card past it.
        Column(
            Modifier.heightIn(max = 220.dp)
                .verticalScroll(rememberScrollState())
                .padding(horizontal = Space.s14, vertical = Space.s10),
            verticalArrangement = Arrangement.spacedBy(Space.s4),
        ) {
            RequestFields(a)
        }
        val phone = LocalPhone
        Row(
            Modifier.fillMaxWidth().padding(start = Space.s14, end = Space.s14, bottom = Space.s12),
            horizontalArrangement = Arrangement.spacedBy(Space.s8, Alignment.End),
        ) {
            val cell = if (phone) Modifier.weight(1f) else Modifier
            Btn(
                "Decline",
                { decide(false) },
                cell,
                kind = Kind.Solid,
                hint = if (keys) "D" else null,
                size = if (isPhone()) BtnSize.Main else BtnSize.Normal,
            )
            Btn(
                "Approve",
                { decide(true) },
                cell,
                kind = Kind.Primary,
                hint = if (keys) "A" else null,
                size = if (isPhone()) BtnSize.Main else BtnSize.Normal,
            )
        }
    }
}

/** "mail" -> "Mail Agent", "core" -> "Clark". */
fun agentName(slug: String): String =
    when (slug) {
        "core",
        "" -> "Clark"
        else -> slug.split('-', '_').joinToString(" ") { it.replaceFirstChar(Char::uppercaseChar) } + " Agent"
    }

/**
 * The talk that is open now: unfolded with what is said in it until it is folded; folded it still shows the last words
 * here.
 */
@Composable
internal fun TalkCard(
    talk: JsonObject,
    chat: ChatState,
    messages: List<JsonObject>,
    modifier: Modifier = Modifier,
    said: @Composable () -> Unit,
    end: () -> Unit,
) {
    val here = LocalShell.current.hereTalk?.collectAsState()?.value
    // Counted from when the talk opened (the view's `since`), not from when this card was composed.
    var seconds by remember { mutableStateOf(0L) }
    LaunchedEffect(talk.str("id"), talk.str("since")) {
        while (true) {
            seconds = talk.str("since")?.let(::secondsSince)?.coerceAtLeast(0) ?: (seconds + 1)
            delay(1000)
        }
    }
    val key = "live:" + talk.str("id") // not the closed talk's key: its card starts folded
    val open = messages.isNotEmpty() && chat.unfolded[key] != false
    Column(
        modifier
            .fillMaxWidth()
            .clip(RoundedCornerShape(Radius.x2))
            .background(C.surface)
            .border(1.dp, C.tint4, RoundedCornerShape(Radius.x2))
            .animateContentSize(Motion.spec(Motion.PAGE))
    ) {
        Row(
            Modifier.padding(horizontal = Space.s12, vertical = Space.s10),
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(Space.s8),
        ) {
            Row(
                Modifier.weight(1f)
                    .then(if (messages.isEmpty()) Modifier else Modifier.folds(open) { chat.unfolded[key] = !open }),
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(Space.s8),
            ) {
                WaveBars(here?.level)
                Text(
                    "Talking on ${talk.str("device") ?: "a device"} · ${seconds / 60}:${(seconds % 60).toString().padStart(2, '0')}",
                    style = T.meta,
                    color = C.fg3,
                    modifier = Modifier.weight(1f, fill = false).padding(start = Space.s4),
                )
                if (messages.isNotEmpty()) Chevron(open)
            }
            here?.mute?.let { mute ->
                Box(
                    Modifier.size(26.dp)
                        .clip(CircleShape)
                        .background(fade(if (here.muted) C.fg else C.tint3, Motion.PAGE))
                        .pressRow(mute, CircleShape)
                        .semantics { contentDescription = if (here.muted) "Unmute" else "Mute" },
                    contentAlignment = Alignment.Center,
                ) {
                    Icon(I.mic, 13.dp, fade(if (here.muted) C.black else C.fg, Motion.PAGE))
                }
            }
            Btn("End", end, kind = Kind.DangerOutline, size = BtnSize.Row)
        }
        if (open) Conversation(said)
        else
            here
                ?.said
                ?.takeIf { it.isNotBlank() }
                ?.let {
                    Text(
                        it,
                        style = T.body,
                        color = C.fg3,
                        modifier = Modifier.padding(start = Space.s12, end = Space.s12, bottom = Space.s10),
                    )
                }
    }
}

/** The talk's sound on this device; null (another device talks): a still line. */
@Composable
private fun WaveBars(level: StateFlow<Float>?) {
    val now = level?.collectAsState()
    Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(3.dp)) {
        for ((i, h) in listOf(6, 12, 16, 10, 14).withIndex()) Box(
            Modifier.width(2.dp)
                .height(h.dp)
                .graphicsLayer { scaleY = barScale(now?.value ?: 0f, i) }
                .clip(RoundedCornerShape(Radius.xs))
                .background(C.fg)
        )
    }
}

@Composable
internal fun CallCard(call: JsonObject, modifier: Modifier = Modifier) {
    val ringing = call.str("state") == "ringing"
    Row(
        modifier
            .fillMaxWidth()
            .clip(RoundedCornerShape(Radius.xl))
            .border(1.dp, C.surface3, RoundedCornerShape(Radius.xl))
            .padding(horizontal = Space.s12, vertical = Space.s8),
        verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.spacedBy(Space.s10),
    ) {
        Icon(I.callPhone, 16.dp, if (ringing) C.warn else C.fg3)
        Column {
            Text(if (ringing) "Clark is calling" else "Call with Clark", style = T.bodySm, color = C.fg)
            Text(
                listOfNotNull(call.str("state"), call.str("device")?.let { "on $it" }, call.str("reason"))
                    .joinToString(" · "),
                style = T.meta,
                color = C.fg4,
            )
        }
    }
}
