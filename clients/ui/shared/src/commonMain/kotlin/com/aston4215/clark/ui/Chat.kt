package com.aston4215.clark.ui

import androidx.compose.animation.core.LinearEasing
import androidx.compose.animation.core.RepeatMode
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
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxHeight
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.layout.widthIn
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.LazyItemScope
import androidx.compose.foundation.lazy.LazyListLayoutInfo
import androidx.compose.foundation.lazy.LazyListState
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.lazy.rememberLazyListState
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.selection.SelectionContainer
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.MutableState
import androidx.compose.runtime.SideEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.key
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.produceState
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.rememberUpdatedState
import androidx.compose.runtime.setValue
import androidx.compose.runtime.snapshotFlow
import androidx.compose.runtime.withFrameMillis
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.alpha
import androidx.compose.ui.draw.clip
import androidx.compose.ui.draw.drawBehind
import androidx.compose.ui.draw.drawWithContent
import androidx.compose.ui.focus.FocusRequester
import androidx.compose.ui.geometry.CornerRadius
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.geometry.Size
import androidx.compose.ui.graphics.Brush
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.LinearGradientShader
import androidx.compose.ui.graphics.PathEffect
import androidx.compose.ui.graphics.ShaderBrush
import androidx.compose.ui.graphics.drawscope.Stroke
import androidx.compose.ui.input.key.Key
import androidx.compose.ui.input.key.KeyEventType
import androidx.compose.ui.input.key.isAltPressed
import androidx.compose.ui.input.key.isCtrlPressed
import androidx.compose.ui.input.key.key
import androidx.compose.ui.input.key.onKeyEvent
import androidx.compose.ui.input.key.onPreviewKeyEvent
import androidx.compose.ui.input.key.type
import androidx.compose.ui.input.pointer.PointerIcon
import androidx.compose.ui.input.pointer.pointerHoverIcon
import androidx.compose.ui.platform.ClipEntry
import androidx.compose.ui.platform.LocalClipboard
import androidx.compose.ui.semantics.LiveRegionMode
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.heading
import androidx.compose.ui.semantics.liveRegion
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.TextStyle
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.LineHeightStyle
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.text.style.TextDecoration
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.Dp
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.compose.ui.window.Popup
import androidx.compose.ui.window.PopupProperties
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.launch
import kotlinx.serialization.json.JsonObject

/**
 * The conversation with Clark, value for value the prototype's Windows ChatView and ChatRowView, on the phone too
 * (D-FJ, D-HU): Clark's words as plain text under "Clark · time", the owner's in bubbles, days, the red "Caught up"
 * line, what Clark does now, the composer. Clark's own are the colours, the logo, the voice button, the approval card
 * and the talk and call cards. Windows' right column, Android's first screen. [header] false: the folded panel's bar
 * stands for it.
 */
@Composable
fun Chat(chrome: WindowChrome?, header: Boolean = true) {
    val shell = LocalShell.current
    val client = shell.client
    val chat = remember(client) { ChatState.of(client) }
    val feed by chat.feed.collectAsState()
    val status by shell.status.collectAsState()
    val connection by client.connection.collectAsState()
    val onScreen by shell.onScreen.collectAsState()
    val shown = onScreen && LocalChatShown.current
    val through = unreadThrough(feed.items)
    // Read only while the owner can see the conversation, and once more when it shows again.
    LaunchedEffect(shown) { if (!shown) chat.hidden() }
    LaunchedEffect(through, shown) { if (through != null && shown) chat.read(feed.items, through) }
    val state = feed.state
    val stopped = state?.flag("emergency_stop") ?: (status?.flag("emergency_stop") == true)
    val phone = !shell.wide
    val list = rememberLazyListState()
    val scope = rememberCoroutineScope()
    val opened = remember { nowSeconds() } // a Clark message arriving after this is typed out; history shows at once
    val composer = remember { FocusRequester() }
    var composerFocused by remember { mutableStateOf(false) }
    val hovered = remember { mutableStateOf<String?>(null) } // Windows: the row Ctrl+C copies when nothing is selected
    LaunchedEffect(feed.items) { chat.settle(feed.items) }
    val connected = connection is Connection.Connected
    LaunchedEffect(connected) {
        if (connected) {
            chat.historyEnd = false
            chat.olderFailed = false
        }
    } // a reconnect may bring more history
    val closed = connection as? Connection.Closed
    var away by remember { mutableStateOf(closed != null) } // kept through a try to reconnect, so nothing blinks
    SideEffect { if (connected) away = false else if (closed != null) away = true }
    // The stored message replaces its pending copy in the same frame, under the same key (the row stays where it is).
    val storedIds = remember(feed.items) { feed.items.mapNotNullTo(HashSet()) { it.str("id") } }
    val stored = remember(feed.items) { feed.items.filter { it.str("kind") in CHAT_KINDS } }
    val items = chat.outbox.filter { it.str("id") !in storedIds }.reversed() + stored
    // Core reads items and state apart: a talk that just closed can be in both, and then it is the closed one.
    val talk = state?.obj("conversation")?.takeIf { "talk:" + it.str("id") !in storedIds }
    val (rows, saidNow) = remember(items, talk) { chatRows(items, talk) }
    val approvals = state?.rows("approvals").orEmpty().filter { it.str("id") !in chat.decided }
    // The one card A and D decide, and the only one that shows them: the newest, while the owner sees all of it.
    val newestAsk = approvals.maxByOrNull { it.str("at").orEmpty() }?.str("id")
    var keyed by remember { mutableStateOf<String?>(null) }
    LaunchedEffect(newestAsk, phone) {
        snapshotFlow { newestAsk.takeIf { !phone && list.layoutInfo.showsAll("ap$newestAsk") } }.collect { keyed = it }
    }
    LaunchedEffect(state) {
        state?.let { s -> chat.prune(s.rows("approvals").mapNotNullTo(HashSet()) { it.str("id") }) }
    }
    val asked = items.filter { !it.flag("waits") && it.str("refused") == null }
    val busy = !away && state?.obj("core")?.flag("answering") == true
    val thinking = busy && asked.firstOrNull()?.flag("streaming") != true
    val now =
        ChatNow(
            rows,
            saidNow,
            talk,
            state?.obj("call"),
            approvals,
            thinking,
            thinkingInTalk = thinking && asked.firstOrNull() === saidNow.lastOrNull(),
            doing(state?.obj("core")?.str("tool")),
        )
    LaunchedEffect(chat.goTo, feed.loaded, approvals.size) {
        val place = chat.goTo ?: return@LaunchedEffect
        if (!feed.loaded) return@LaunchedEffect
        val first = place == "approval" && approvals.isNotEmpty()
        chat.following = !first
        val lead = listOf(thinking && !now.thinkingInTalk, talk != null, now.call != null).count { it }
        val index =
            if (first)
                approvalIndex(lead, rows.map { it.item.str("at").orEmpty() }, approvals.map { it.str("at").orEmpty() })
            else 0
        if (index < list.layoutInfo.totalItemsCount) list.scrollToItem(index)
        chat.goTo = null
    }
    // Windows: opening or showing the window puts the cursor in the composer. Not [onScreen]: that turns true at
    // the first key or click after coming back, and the cursor would leave the field it was meant for.
    val open by shell.open.collectAsState()
    LaunchedEffect(open) { if (open && !phone) runCatching { composer.requestFocus() } }
    Column(
        Modifier.fillMaxSize()
            .background(C.bg)
            .chatKeys(chat, phone, { composerFocused }, { keyed?.takeIf { it == newestAsk } }, { hovered.value })
    ) {
        val pressing by shell.stop.pending.collectAsState()
        val errors by client.viewErrors.collectAsState()
        if (header)
            Header(
                chrome,
                connection,
                coreNow(feed, errors),
                clarkNow(watched(client, "agents") { it }, errors),
                pressing,
            )
        StatusCards(chat, connection, stopped, pressing, feed.state ?: status)
        Box(Modifier.padding(horizontal = Space.s16)) { Stale(client, "feed") }
        val jumping = followNewest(chat, list, items, now)
        Box(Modifier.weight(1f).fillMaxWidth()) {
            val some = rows.isNotEmpty() || approvals.isNotEmpty() || talk != null || now.call != null
            when {
                !some && !feed.loaded && !away && "feed" in errors ->
                    Loaded(null as Any?, client, "feed", "The conversation") {}
                !some && !feed.loaded && !away -> ChatSkeleton()
                !some && !feed.loaded -> NotConnected()
                !some -> EmptyChat()
                else -> {
                    ChatList(chat, now, list, opened, keyed, hovered)
                    ChatScrollbar(list, Modifier.align(Alignment.CenterEnd).fillMaxHeight())
                }
            }
            if (!chat.following && some) JumpButton(chat, list, jumping, scope, Modifier.align(Alignment.BottomEnd))
        }
        val stopProblem by shell.stop.problem.collectAsState()
        (chat.problem ?: stopProblem?.takeIf { stopped || pressing != null })?.let { ChatProblem(it) }
        Composer(
            chat,
            phone,
            busy,
            away && closed?.code != OUTDATED,
            composer,
            { composerFocused = it },
            onTalk = { chat.run("talk") },
        )
    }
}

/**
 * What the conversation shows now: [rows] newest first, the open [talk] with its messages [saidNow], the open [call].
 */
private class ChatNow(
    val rows: List<ChatRow>,
    val saidNow: List<JsonObject>,
    val talk: JsonObject?,
    val call: JsonObject?,
    val approvals: List<JsonObject>,
    val thinking: Boolean,
    val thinkingInTalk: Boolean,
    val doing: Doing,
)

/**
 * Windows' keys in the whole conversation: A and D decide the approval card [keyed], Ctrl+C copies the row [hovered].
 */
@Composable
private fun Modifier.chatKeys(
    chat: ChatState,
    phone: Boolean,
    typing: () -> Boolean,
    keyed: () -> String?,
    hovered: () -> String?,
): Modifier {
    var armed by remember { mutableStateOf(true) } // A or D decides once per press, never by key repeat
    val clipboard = LocalClipboard.current
    val scope = rememberCoroutineScope()
    return this.onPreviewKeyEvent { e ->
            if (phone) return@onPreviewKeyEvent false
            val ad = e.key == Key.A || e.key == Key.D
            if (e.type == KeyEventType.KeyUp && ad) armed = true
            if (e.type != KeyEventType.KeyDown) return@onPreviewKeyEvent false
            if (!ad) {
                armed = true
                return@onPreviewKeyEvent false
            }
            // A and D decide the [keyed] approval card from anywhere in the conversation, never while typing.
            if (!typing() && !e.isCtrlPressed && !e.isAltPressed) {
                if (!armed) return@onPreviewKeyEvent true // held down: the next card waits for a new press
                val id = keyed() ?: return@onPreviewKeyEvent false
                armed = false
                chat.decide(id, e.key == Key.A)
                return@onPreviewKeyEvent true
            }
            false
        }
        .onKeyEvent { e ->
            // Ctrl+C that nothing selected took: the row under the pointer, whole (prototype ChatRowView).
            if (phone || e.type != KeyEventType.KeyDown || e.key != Key.C || !e.isCtrlPressed) return@onKeyEvent false
            val text = hovered() ?: return@onKeyEvent false
            scope.launch { clipboard.setClipEntry(plainClip(KeepWords.strip(text))) }
            true
        }
}

/** Above the messages, one at a time: an update is needed, the stop waits for its answer, or the stop is on. */
@Composable
private fun StatusCards(
    chat: ChatState,
    connection: Connection,
    stopped: Boolean,
    pressing: Boolean?,
    state: JsonObject?,
) {
    val closed = connection as? Connection.Closed
    if (closed != null && closed.code == OUTDATED) {
        val core = coreIsOlder(closed.reason)
        if (chat.updateLater)
            StatusCard(
                C.warn,
                if (core) "Clark needs an update" else "This app needs an update",
                if (core) "Update Clark on the Main PC to connect again."
                else "It is older than Clark on the Main PC and cannot connect.",
                "Details",
            ) {
                chat.updateLater = false
            }
        else UpdateDialog(closed, core, LocalShell.current.client::retryNow) { chat.updateLater = true }
    } else if (pressing != null)
        StatusCard(
            C.warn,
            coreLine(connection, null, pressing),
            if (connection is Connection.Connected) "Waiting for Clark Core's answer."
            else "It is sent as soon as Clark Core can be reached.",
            null,
        ) {}
    else if (stopped) StopCard(state)
}

/** Keeps the newest item in view while following, and loads older pages. Returns whether a jump's own scroll runs. */
@Composable
private fun followNewest(
    chat: ChatState,
    list: LazyListState,
    items: List<JsonObject>,
    now: ChatNow,
): MutableState<Boolean> {
    // The newest item stays in view while following: new items, a growing answer, a new approval.
    val newest = items.firstOrNull()
    LaunchedEffect(
        newest?.str("id"),
        newest?.str("body")?.length,
        now.approvals.size,
        now.thinking,
        now.talk?.str("id"),
    ) {
        if (chat.following && list.layoutInfo.totalItemsCount > 0) list.scrollToItem(0)
    }
    val jumping = remember { mutableStateOf(false) } // the jump's own scroll never ends following
    LaunchedEffect(list) {
        snapshotFlow {
            Triple(
                list.isScrollInProgress,
                list.firstVisibleItemIndex == 0 && list.firstVisibleItemScrollOffset <= 2,
                jumping.value, // a finger that takes over the jump's scroll ends following as any other does
            )
        }
            .collect { (moving, atNewest, jump) ->
                if (atNewest) {
                    chat.following = true
                    jumping.value = false
                } else if (moving && !jump) chat.following = false
            }
    }
    val count by rememberUpdatedState(items.size) // the collector outlives this composition's list
    LaunchedEffect(
        list
    ) { // the oldest item shown: load the page before it, again when that page went into closed cards
        snapshotFlow {
            Triple(list.layoutInfo.visibleItemsInfo.lastOrNull()?.index, list.layoutInfo.totalItemsCount, count)
        }
            .collect { (last, total, n) ->
                if (last != null && last >= total - 2 && n >= 20) chat.loadOlder()
            }
    }
    return jumping
}

/** Whether [m] types out: it streams, it is newer than the conversation's opening, or it had not typed out. */
private fun typed(m: JsonObject, chat: ChatState, opened: Long) =
    // A message still typing out keeps typing, also once its stream has ended.
    m.flag("streaming") ||
        isoSeconds(m.str("at").orEmpty()) > opened ||
        (chat.typedOut[m.str("id").orEmpty()] ?: Int.MAX_VALUE) < m.str("body").orEmpty().length

/** A talk's or a call's messages inside its card. */
@Composable
private fun Said(messages: List<JsonObject>, chat: ChatState, opened: Long, hovered: MutableState<String?>) {
    for (m in messages) key(m.str("id")) {
        Copied(m.str("body"), hovered) { Message(m, typed(m, chat, opened), chat, said = true) }
    }
}

@Composable
private fun ChatList(
    chat: ChatState,
    now: ChatNow,
    list: LazyListState,
    opened: Long,
    keyed: String?,
    hovered: MutableState<String?>,
) {
    val look = look()
    val rows = now.rows
    val clipboard = LocalClipboard.current
    CompositionLocalProvider(LocalClipboard provides remember(clipboard) { strippingClipboard(clipboard) }) {
        LazyColumn(
            Modifier.fillMaxSize().fadeAtNewest(list),
            state = list,
            reverseLayout = true,
            contentPadding = PaddingValues(horizontal = Space.s16, vertical = look.gap),
            verticalArrangement = Arrangement.spacedBy(look.gap, Alignment.Top),
        ) {
            if (now.thinking && !now.thinkingInTalk) item(key = "live") { DoingNow(now.doing) }
            now.talk?.let { t ->
                item(key = "talk:" + t.str("id")) {
                    TalkCard(
                        t,
                        chat,
                        now.saidNow,
                        rowMotion(),
                        {
                            Said(now.saidNow, chat, opened, hovered)
                            if (now.thinkingInTalk) DoingNow(now.doing)
                        },
                    ) {
                        chat.run("talk", args("end" to true))
                    }
                }
            }
            now.call?.let { call -> item(key = "call") { CallCard(call, rowMotion()) } }
            // A pending approval sits in time order among the messages (board W-10: after the request
            // that asked for it).
            val times = rows.map { it.item.str("at").orEmpty() }
            val places = now.approvals.groupBy { approvalPlace(times, it.str("at").orEmpty()) }
            fun approvalItems(place: Int) =
                places[place]
                    .orEmpty()
                    .sortedByDescending { it.str("at") }
                    .forEach { a ->
                        item(key = "ap" + a.str("id")) {
                            ApprovalCard(a, keys = a.str("id") == keyed, rowMotion()) { ok ->
                                chat.decide(a.str("id").orEmpty(), ok)
                            }
                        }
                    }
            rows.forEachIndexed { i, row ->
                val item = row.item
                approvalItems(i)
                // a stored message has the id of its pending copy: the row stays
                item(key = item.str("id")) {
                    DatedRow(row, rows.getOrNull(i + 1)?.item, chat, opened, hovered)
                }
            }
            approvalItems(rows.size)
            if (chat.loadingOlder)
                item(key = "older") {
                    Box(Modifier.fillMaxWidth(), contentAlignment = Alignment.Center) { Spinner(14.dp) }
                }
            if (chat.olderFailed)
                item(key = "older-failed") {
                    Row(
                        Modifier.fillMaxWidth(),
                        Arrangement.spacedBy(Space.s12, Alignment.CenterHorizontally),
                        Alignment.CenterVertically,
                    ) {
                        Text("Could not load older messages", style = look.note, color = C.fg3)
                        Btn("Retry", { chat.loadOlder(retry = true) })
                    }
                }
        }
    }
}

/** One row with what stands above it: its day when the [older] row is of another one, and the "Caught up" line. */
@Composable
private fun DatedRow(
    row: ChatRow,
    older: JsonObject?,
    chat: ChatState,
    opened: Long,
    hovered: MutableState<String?>,
) {
    val item = row.item
    val look = look()
    Column(verticalArrangement = Arrangement.spacedBy(look.gap)) {
        val day = chatDay(item.str("at").orEmpty())
        if (older == null || chatDay(older.str("at").orEmpty()) != day) DayDivider(day)
        val seen = chat.caughtUpAfter
        if (seen != null && (item.str("at") == seen || row.said.any { it.str("at") == seen })) CaughtUp()
        when (item.str("kind")) {
            "talk" -> TalkRecord(row, chat) { Said(row.said, chat, opened, hovered) }
            "call" -> CallRecord(row, chat) { Said(row.said, chat, opened, hovered) }
            else ->
                Copied(item.str("body"), hovered) {
                    if (item.str("label") == "critical") CriticalRecord(item, chat)
                    else Message(item, typed(item, chat, opened), chat)
                }
        }
    }
}

/**
 * [scope]: the conversation's. Following takes the button off the screen, and a scope of its own would end the scroll.
 */
@Composable
private fun JumpButton(
    chat: ChatState,
    list: LazyListState,
    jumping: MutableState<Boolean>,
    scope: CoroutineScope,
    modifier: Modifier,
) {
    val phone = LocalPhone
    IconBtn(
        I.arrowDown,
        "Scroll to the latest message",
        {
            jumping.value = true
            chat.following = true
            scope.launch {
                try {
                    if (Motion.reduced.value) list.scrollToItem(0) else list.animateScrollToItem(0)
                } finally {
                    jumping.value = false
                }
            }
        },
        modifier
            .padding(end = Space.s12, bottom = Space.s16)
            .clip(CircleShape)
            .background(C.raised)
            .border(1.dp, C.lineSolid, CircleShape),
        size = if (phone) 48.dp else 32.dp,
        iconSize = if (phone) 20.dp else 16.dp,
        shape = CircleShape,
        color = C.fg,
    )
}

@Composable
private fun ChatProblem(text: String) =
    Text(
        keepWords(text),
        Modifier.padding(start = Space.s16, end = Space.s16, bottom = Space.s8).semantics {
            liveRegion = LiveRegionMode.Polite
        },
        C.dangerFg,
        style = look().note,
    )

/**
 * The rows fade into the background above the composer instead of being cut; at the newest message nothing is dimmed.
 */
private fun Modifier.fadeAtNewest(list: LazyListState) = drawWithContent {
    drawContent()
    val h = 40.dp.toPx()
    val below =
        if (list.firstVisibleItemIndex > 0) 1f
        else (list.firstVisibleItemScrollOffset / 12.dp.toPx()).coerceAtMost(1f) // full before a row passes the padding
    if (below > 0f)
        drawRect(
            Brush.verticalGradient(listOf(C.bg.copy(alpha = 0f), C.bg), size.height - h, size.height),
            Offset(0f, size.height - h),
            Size(size.width, h),
            alpha = below,
        )
}

private val CHAT_KINDS = setOf("message", "talk", "call")

/**
 * The one row (its index in the newest-first [rows], or their count) an approval of [at] is drawn above: the first that
 * is not newer. A message that was not sent stays on top with its old time, so the rows are not always in time order.
 */
internal fun approvalPlace(rows: List<String>, at: String): Int =
    rows.indexOfFirst { it <= at }.let { if (it < 0) rows.size else it }

/**
 * The oldest approval's place in the newest-first list: after [lead] cards, the rows above it and every newer approval.
 */
internal fun approvalIndex(lead: Int, rows: List<String>, approvals: List<String>): Int =
    lead + approvalPlace(rows, approvals.min()) + approvals.size - 1

/** The item [key] is on screen from edge to edge. */
private fun LazyListLayoutInfo.showsAll(key: String): Boolean = visibleItemsInfo.any {
    it.key == key && it.offset >= viewportStartOffset && it.offset + it.size <= viewportEndOffset
}

/** While the pointer is over a row, Ctrl+C copies its [text]. */
@Composable
private fun Copied(text: String?, hovered: MutableState<String?>, row: @Composable () -> Unit) {
    val source = remember { MutableInteractionSource() }
    val over by source.collectIsHoveredAsState()
    LaunchedEffect(over, text) { if (over) hovered.value = text else if (hovered.value == text) hovered.value = null }
    DisposableEffect(text) { onDispose { if (hovered.value == text) hovered.value = null } } // scrolled away
    Box(Modifier.fillMaxWidth().hoverable(source)) { row() }
}

/**
 * Every line keeps its full line height, the text in its middle (the prototype's lines; Compose trims the first and
 * last).
 */
internal val TextStyle.boxed
    get() =
        copy(
            lineHeightStyle = LineHeightStyle(LineHeightStyle.Alignment.Center, LineHeightStyle.Trim.None),
            lineBreak = phraseBreak,
        )

/** The type of every row, the space between rows, the speaker's size. */
internal class ChatLook(
    val text: TextStyle,
    val name: TextStyle,
    val meta: TextStyle,
    val note: TextStyle,
    val gap: Dp,
    val speak: Dp,
)

internal val LocalPhone
    @Composable get() = !LocalShell.current.wide

@Composable
internal fun phoneText(size: Double, weight: Int = 400, line: Double = 1.5) =
    T.body.copy(fontSize = size.sp, lineHeight = (size * line).sp, fontWeight = FontWeight(weight)).boxed

@Composable
internal fun look(): ChatLook =
    ChatLook(
        T.chat.boxed,
        T.meta.copy(fontWeight = FontWeight.SemiBold).boxed,
        T.meta.boxed,
        T.meta.boxed,
        16.dp,
        12.dp,
    )

/** An approval or voice card fades in when it arrives and out when it goes; the messages come and go at once. */
private fun LazyItemScope.rowMotion(): Modifier =
    Modifier.animateItem(
        fadeInSpec = Motion.spec(Motion.PAGE),
        placementSpec = null,
        fadeOutSpec = Motion.spec(Motion.HOVER),
    )

/** Clark was not reached and no message is here yet: the faint logo and two words, nothing else (owner, 2026-12-22). */
@Composable
private fun NotConnected() =
    Column(
        Modifier.fillMaxSize(),
        Arrangement.spacedBy(Space.s16, Alignment.CenterVertically),
        Alignment.CenterHorizontally,
    ) {
        Logo(width = 48.dp, height = 72.dp, color = C.fg.copy(alpha = 0.2f))
        Text("Not connected", color = C.fg4, style = T.chat.boxed)
    }

/** No messages yet, over dotted bubbles where messages will be. */
@Composable
private fun EmptyChat() {
    val title = "No messages yet"
    val text =
        if (LocalPhone) "Ask Clark anything, or hold the side key to talk."
        else "Ask Clark anything, or press the microphone to talk."
    Box(
        Modifier.fillMaxSize().drawBehind {
            val dots =
                Stroke(1.dp.toPx(), pathEffect = PathEffect.dashPathEffect(floatArrayOf(2.dp.toPx(), 5.dp.toPx())))
            fun bubble(x: Dp, y: Int, w: Int, h: Int) =
                drawRoundRect(
                    C.fg.copy(alpha = 0.12f),
                    Offset(x.toPx(), y.dp.toPx()),
                    Size(w.dp.toPx(), h.dp.toPx()),
                    CornerRadius(14.dp.toPx()),
                    dots,
                )
            bubble(16.dp, 30, 250, 60)
            bubble(maxOf(16.dp, size.width.toDp() - 230.dp), 110, 214, 36)
            bubble(16.dp, 166, 290, 70)
        },
        Alignment.Center,
    ) {
        Column(Modifier.widthIn(max = 300.dp), horizontalAlignment = Alignment.CenterHorizontally) {
            val shape = RoundedCornerShape(Radius.x2)
            Box(Modifier.size(48.dp).background(C.bg, shape).border(1.dp, C.lineSolid, shape), Alignment.Center) {
                Icon(I.chat, 22.dp, C.fg3)
            }
            Text(
                title,
                Modifier.padding(top = Space.s14),
                C.fg,
                textAlign = TextAlign.Center,
                style = T.body.copy(fontSize = 17.sp, lineHeight = 25.sp, fontWeight = FontWeight.SemiBold).boxed,
            )
            Text(text, Modifier.padding(top = Space.s8), C.fg3, textAlign = TextAlign.Center, style = T.body.boxed)
        }
    }
}

/** A plain-text clipboard entry (the platform's own). */
expect fun plainClip(text: String): ClipEntry

/** The conversation's thin overlay scrollbar (Windows); nothing on the phone. */
@Composable expect fun ChatScrollbar(list: LazyListState, modifier: Modifier)

/** The state beside "Clark": a 6 dot, 6 on, the words on one line; only "Not connected" while Clark is out of reach. */
@Composable
internal fun StatusLine(connection: Connection, core: JsonObject?, pending: Boolean?, style: TextStyle = T.meta.boxed) {
    val line =
        coreLine(connection, core, pending).let {
            if (connection is Connection.Closed || pending != null) it else "Clark Core · $it"
        }
    Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(Space.s6)) {
        Dot(coreDot(connection, core, pending), 6.dp)
        Text(line, style = style, color = C.fg4, maxLines = 1, overflow = TextOverflow.Ellipsis)
    }
}

/** Clark's orb as Clark is now ([coreOrb]). */
@Composable
internal fun CoreOrb(connection: Connection, core: JsonObject?, clark: JsonObject?, size: Dp) =
    Orb(coreOrb(connection, core, clark), size, rememberClock(Motion.reduced.value), mini = true)

/**
 * Clark's orb, "Clark" and the state: the head of the conversation and of the tray card. [nameEnd]: kept free after the
 * name.
 */
@Composable
fun ClarkHead(connection: Connection, core: JsonObject?, clark: JsonObject?, pending: Boolean?, nameEnd: Dp = 0.dp) =
    Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(Space.s10)) {
        CoreOrb(connection, core, clark, 40.dp)
        Column(Modifier.weight(1f)) {
            Text(
                "Clark",
                Modifier.padding(end = nameEnd),
                C.fg,
                maxLines = 1,
                style = T.chat.copy(fontWeight = FontWeight.SemiBold, lineHeight = 20.sp).boxed,
            )
            StatusLine(connection, core, pending)
        }
    }

/** "Clark" and the state on the phone, 10 after the orb (the conversation) or the mark (the drawer). */
@Composable
internal fun PhoneClarkWords(
    connection: Connection,
    core: JsonObject?,
    pending: Boolean?,
    modifier: Modifier = Modifier,
) =
    Column(modifier.padding(start = Space.s10)) {
        Text("Clark", style = phoneText(17.0, 500, 1.3), color = C.fg, maxLines = 1)
        StatusLine(connection, core, pending, phoneText(12.5, line = 1.3))
    }

@Composable
private fun Header(
    chrome: WindowChrome?,
    connection: Connection,
    core: JsonObject?,
    clark: JsonObject?,
    pending: Boolean?,
) {
    if (LocalPhone)
        return Row(
            Modifier.fillMaxWidth()
                .drawBehind {
                    edge(Side.Bottom, C.lineSolid)
                }
                .padding(bottom = 1.dp)
                .heightIn(min = 60.dp)
                .padding(start = Space.s2, end = Space.s12),
            verticalAlignment = Alignment.CenterVertically,
        ) {
            LocalMenuButton.current?.invoke()
            CoreOrb(connection, core, clark, 40.dp)
            PhoneClarkWords(
                connection,
                core,
                pending,
                Modifier.weight(1f).semantics(mergeDescendants = true) { heading() },
            )
        }
    val content: @Composable () -> Unit = {
        Row(
            Modifier.fillMaxWidth()
                .height(60.dp)
                .drawBehind {
                    edge(Side.Bottom, C.surface3)
                }
                .padding(start = Space.s16, end = Space.s12, bottom = 1.dp)
                .semantics { heading() },
            verticalAlignment = Alignment.CenterVertically,
        ) {
            // the caption buttons lie over the name's line only
            ClarkHead(connection, core, clark, pending, nameEnd = if (chrome != null) 126.dp else 0.dp)
        }
    }
    if (chrome != null) chrome.DragArea(Modifier.fillMaxWidth()) { content() } else content()
}

/**
 * What does not work, as a soft card under the header; its button is under the words on the phone, beside them else.
 */
@Composable
private fun StatusCard(dot: Color, title: String, text: String, button: String?, onClick: () -> Unit) {
    val phone = LocalPhone
    val shape = RoundedCornerShape(Radius.x2)
    Row(
        Modifier.padding(horizontal = Space.s16, vertical = Space.s4)
            .padding(top = Space.s12)
            .fillMaxWidth()
            .background(C.pop, shape)
            .border(1.dp, C.lineSolid, shape)
            .padding(horizontal = Space.s20, vertical = Space.s16)
            .semantics { liveRegion = LiveRegionMode.Polite }
    ) {
        Dot(dot, 10.dp, modifier = Modifier.padding(top = Space.s6))
        Column(Modifier.padding(start = Space.s14).weight(1f)) {
            Text(
                title,
                color = C.fg,
                style = T.body.copy(fontSize = 14.5.sp, lineHeight = 21.sp, fontWeight = FontWeight.SemiBold).boxed,
            )
            Text(
                text,
                Modifier.padding(top = Space.s4),
                C.fg3,
                style = T.label.copy(fontWeight = FontWeight.Normal).boxed,
            )
            if (phone && button != null) Btn(button, onClick, Modifier.padding(top = Space.s4), kind = Kind.Primary)
        }
        if (!phone && button != null)
            Btn(
                button,
                onClick,
                Modifier.padding(start = Space.s14).align(Alignment.CenterVertically),
                kind = Kind.Primary,
            )
    }
}

/** Board W-85 / A-35: the app and Clark Core speak different protocols; the older one must be updated. */
@Composable
private fun UpdateDialog(closed: Connection.Closed, coreOlder: Boolean, retry: () -> Unit, onLater: () -> Unit) {
    val core = namedProtocol(closed.reason)
    Dialog(
        if (coreOlder) "Update Clark on the Main PC" else "Update this app",
        onLater,
        width = 460.dp,
        buttons = {
            Btn("Later", onLater)
            if (coreOlder) Btn("Retry", retry)
        },
    ) { // nothing reconnects by itself after OUTDATED
        DialogText(
            if (coreOlder) "Clark on the Main PC is older than this app. This app connects again once Clark is updated."
            else "Clark on the Main PC is newer than this app. This app connects again once it is updated."
        )
        Fold("Technical details") {
            Facts(
                listOf(
                    "This app" to "protocol $UI_PROTOCOL",
                    "Clark Core" to (core?.let { "protocol $it" } ?: "newer"),
                )
            )
        }
    }
}

/** The emergency stop is on; Resume asks for the unlock on Android. */
@Composable
private fun StopCard(state: JsonObject?) {
    val shell = LocalShell.current
    val scope = rememberCoroutineScope()
    var asking by remember { mutableStateOf(false) }
    val since = state?.str("stop_since")?.let { "Stopped at ${clockTime(it)}. " }.orEmpty()
    StatusCard(
        C.danger,
        "Emergency stop is on",
        "${since}No Agent runs and no call rings until you resume Clark.",
        "Resume Clark",
    ) {
        asking = true
    }
    if (asking && !shell.wide)
        Popup(
            popupPositionProvider = WindowOrigin,
            onDismissRequest = { asking = false },
            properties = PopupProperties(focusable = true),
        ) {
            ClearStopSheet({ asking = false }) {
                asking = false
                scope.launch { setStop(shell, false) }
            } // board A-38
        }
    else if (asking)
        Dialog(
            "Resume Clark?",
            { asking = false },
            buttons = {
                Btn("Keep stopped", { asking = false })
                Btn(
                    "Resume Clark",
                    {
                        asking = false
                        scope.launch { setStop(shell, false) }
                    },
                    kind = Kind.Primary,
                )
            },
        ) {
            DialogText("Agents and open tasks continue, calls may ring and Clark may control your devices.")
        }
}

@Composable
private fun DayDivider(label: String) {
    Row(
        verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.spacedBy(Space.s10),
    ) {
        Box(Modifier.weight(1f).height(1.dp).background(C.lineSolid))
        Text(label, style = T.meta.boxed, color = C.fg4)
        Box(Modifier.weight(1f).height(1.dp).background(C.lineSolid))
    }
}

/**
 * Unread conversation activity ends here: a red line with the words at its right end (Clark's own, owner 2026-12-22).
 */
@Composable
private fun CaughtUp() {
    Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(Space.s8)) {
        Box(Modifier.weight(1f).height(1.dp).background(C.danger))
        Text("Caught up", style = T.meta.copy(fontWeight = FontWeight.Medium), color = C.danger)
    }
}

/** What Clark does before its answer, in one word. */
internal enum class Doing(val icon: Glyph) {
    Thinking(I.reasoning),
    Searching(I.search),
    Reading(I.eye),
    Writing(I.tasks),
    Working(I.tasks),
}

private val DOING =
    mapOf(
            Doing.Searching to setOf("search", "glob", "grep"),
            Doing.Reading to setOf("read", "fetch", "get", "list", "look"),
            Doing.Writing to setOf("write", "edit", "create", "update"),
        )
        .flatMap { (doing, words) -> words.map { it to doing } }
        .toMap()
private val TOOL_WORD = Regex("[A-Z]?[a-z]+")

/** By the verb in the running tool's name, the last one (`file_read`, `WebSearch`); a tool without one is just work. */
internal fun doing(tool: String?): Doing =
    if (tool == null) Doing.Thinking
    else TOOL_WORD.findAll(tool).mapNotNull { DOING[it.value.lowercase()] }.lastOrNull() ?: Doing.Working

/** [Doing] in the conversation: a light runs over the word. */
@Composable
private fun DoingNow(doing: Doing) {
    val at by
        rememberInfiniteTransition()
            .calmFloat(
                -1.6f,
                0.2f,
                infiniteRepeatable(tween(2000, easing = LinearEasing)),
            ) // still: the light is past the words
    val light =
        object : ShaderBrush() {
            override fun createShader(size: Size) =
                LinearGradientShader(
                    Offset(size.width * at, 0f),
                    Offset(size.width * (at + 2.5f), 0f),
                    listOf(C.fg4, C.fg4, C.fg, C.fg4, C.fg4),
                    listOf(0f, 0.4f, 0.5f, 0.6f, 1f),
                )
        }
    Row(
        Modifier.semantics(mergeDescendants = true) { liveRegion = LiveRegionMode.Polite },
        Arrangement.spacedBy(Space.s8),
        Alignment.CenterVertically,
    ) {
        Icon(doing.icon, 16.dp, C.fg4)
        Text("${doing.name}…", style = T.bodySm.boxed.copy(brush = light))
    }
}

/** [said]: inside a talk's or call's card, where every word of Clark was spoken. */
@Composable
private fun Message(item: JsonObject, typed: Boolean, chat: ChatState, said: Boolean = false) {
    val body = item.str("body").orEmpty()
    val look = look()
    if (item.str("from") != "core") return OwnerMessage(item, body, look, chat)
    Column(Modifier.fillMaxWidth()) {
        Row(
            Modifier.padding(bottom = Space.s4).semantics(mergeDescendants = true) {},
            verticalAlignment = Alignment.CenterVertically,
        ) {
            Text("Clark", style = look.name, color = C.fg, maxLines = 1)
            Text(
                clockTime(item.str("at").orEmpty()),
                Modifier.padding(start = Space.s8),
                style = look.meta.num,
                color = C.fg4,
                maxLines = 1,
            )
            if (said || item.flag("spoken"))
                Icon(
                    I.speak,
                    look.speak,
                    C.fg4,
                    Modifier.padding(start = Space.s6).semanticsLabel("Spoken"),
                )
        }
        if (item.flag("error"))
            return@Column SelectionContainer { Text(keepWords(body), color = C.dangerFg, style = look.note) }
        val shownText =
            revealed(
                body,
                typed && !Motion.reduced.value,
                item.flag("streaming"),
                item.str("id").orEmpty(),
                chat.typedOut,
            )
        val typing = shownText.length < body.length
        // nothing under an answer: no Copy, Try again or Read aloud (owner, 2026-12-04)
        SelectionContainer {
            MarkdownBody(
                keepWords(shownText),
                look.text,
                C.fg,
                streaming = typing || item.flag("streaming"),
                typing = typing,
            )
        }
    }
}

/** The owner's bubble; under it why it was not sent, with Retry and Delete, and a speaker when it was spoken. */
@Composable
private fun OwnerMessage(item: JsonObject, body: String, look: ChatLook, chat: ChatState) =
    Column(Modifier.fillMaxWidth(), horizontalAlignment = Alignment.End) {
        val phone = LocalPhone
        val refused = item.str("refused")
        val shape = RoundedCornerShape(16.dp, 16.dp, 4.dp, 16.dp)
        val line = if (refused != null) C.danger.copy(alpha = 0.6f) else C.lineSolid
        Row(Modifier.fillMaxWidth()) {
            Spacer(Modifier.weight(0.16f))
            Box(Modifier.weight(0.84f), contentAlignment = Alignment.CenterEnd) {
                SelectionContainer {
                    Text(
                        keepWords(body),
                        style = look.text,
                        color = C.fg,
                        modifier =
                            Modifier.background(C.raised, shape)
                                .border(1.dp, line, shape)
                                .padding(horizontal = Space.s12, vertical = Space.s8)
                                .semantics { contentDescription = "You: $body" },
                    )
                }
            }
        }
        val note = refused?.let { "Not sent. $it" } ?: if (item.flag("waits")) "Waiting to be sent." else null
        if (note != null)
            Row(
                Modifier.padding(top = Space.s6),
                Arrangement.spacedBy(Space.s6),
                Alignment.CenterVertically,
            ) {
                Text(
                    keepWords(note),
                    Modifier.weight(1f, fill = false).semantics { liveRegion = LiveRegionMode.Polite },
                    if (refused != null) C.dangerFg else C.fg4,
                    style = look.note,
                )
                if (refused != null) {
                    var asking by remember { mutableStateOf(false) }
                    TextLink("Retry", C.fg) { chat.retry(item) }
                    TextLink("Delete", C.dangerFg) { asking = true }
                    if (asking)
                        Dialog(
                            "Delete this message?",
                            { asking = false },
                            buttons = {
                                Btn("Cancel", { asking = false })
                                Btn(
                                    "Delete",
                                    {
                                        asking = false
                                        chat.remove(item)
                                    },
                                    kind = Kind.Danger,
                                )
                            },
                        ) {
                            DialogText(
                                "“${if (body.length > 200) body.take(200) + "…" else body}” was not sent. This ${if (phone) "phone" else "PC"} has the only copy, and it is deleted for good."
                            )
                        }
                }
            }
        if (item.flag("spoken"))
            Icon(
                I.speak,
                look.speak,
                C.fg4,
                Modifier.padding(top = Space.s2).semanticsLabel("Spoken"),
            )
    }

/** A word that acts: underlined, with a 48 target on the phone. */
@Composable
private fun TextLink(text: String, color: Color, onClick: () -> Unit) {
    val phone = LocalPhone
    Box(
        Modifier.height(if (phone) 48.dp else 20.dp)
            .clip(RoundedCornerShape(Radius.sm))
            .clickable(role = Role.Button, onClick = onClick)
            .pointerHoverIcon(PointerIcon.Hand)
            .padding(horizontal = if (phone) Space.s8 else Space.s2),
        Alignment.Center,
    ) {
        Text(text, color = color, style = look().note.copy(textDecoration = TextDecoration.Underline))
    }
}

/**
 * Characters a second for a message with [left] still hidden: live output is out within half a second; a message that
 * is complete is there almost at once and still looks like live output (owner, 2026-12-22).
 */
internal fun revealSpeed(speed: Float, left: Int, streaming: Boolean): Float =
    maxOf(speed, if (streaming) left * 2f else left / 0.15f)

/**
 * The text typed out in 20 steps a second (prototype Reveal): 60 characters a second, or faster (`revealSpeed`); that
 * speed holds until it has caught up. [typing] false shows it at once (history, reduced motion). [done] keeps the count
 * per [id] outside the row, which the list disposes when it scrolls away, so scrolling back never types it out again.
 */
@Composable
private fun revealed(
    text: String,
    typing: Boolean,
    streaming: Boolean,
    id: String,
    done: MutableMap<String, Int>,
): String {
    if (!typing) return text
    var shown by remember(id) { mutableStateOf(done[id] ?: 0) }
    val latest by rememberUpdatedState(text)
    val live by rememberUpdatedState(streaming)
    LaunchedEffect(id) {
        while (true) {
            snapshotFlow { shown < latest.length }.first { it }
            var speed = 60f
            var due = 0f
            var last = withFrameMillis { it }
            while (shown < latest.length) {
                delay(50)
                val now = withFrameMillis { it }
                speed = revealSpeed(speed, latest.length - shown, live)
                due += (now - last) * speed / 1000f
                last = now
                shown = minOf(latest.length, shown + due.toInt())
                due -= due.toInt()
                done[id] = shown
            }
        }
    }
    var end = shown.coerceAtMost(text.length)
    if (end in 1 until text.length && text[end - 1].isHighSurrogate()) end-- // never half an emoji
    return text.substring(0, end)
}

/**
 * The conversation while its first page loads: grey shapes with one pulse, at the bottom where the newest messages sit;
 * nothing for the first 140 ms.
 */
@Composable
private fun ChatSkeleton() {
    val a by rememberInfiniteTransition().calmFloat(1f, 0.45f, infiniteRepeatable(tween(800), RepeatMode.Reverse))
    val shown by
        produceState(false) {
            delay(140)
            value = true
        }
    if (shown)
        Column(
            Modifier.fillMaxSize().padding(Space.s16).alpha(a).semanticsLabel("Loading"),
            verticalArrangement = Arrangement.spacedBy(Space.s16, Alignment.Bottom),
        ) {
            for ((w, h, side) in
                listOf(
                    Triple(250, 60, Alignment.Start),
                    Triple(214, 36, Alignment.End),
                    Triple(290, 70, Alignment.Start),
                )) Box(Modifier.align(side).size(w.dp, h.dp).background(C.raised, RoundedCornerShape(14.dp)))
        }
}
