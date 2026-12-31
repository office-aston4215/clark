package com.aston4215.clark.ui

import androidx.compose.animation.core.animateFloatAsState
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.focusable
import androidx.compose.foundation.gestures.Orientation
import androidx.compose.foundation.gestures.draggable
import androidx.compose.foundation.gestures.rememberDraggableState
import androidx.compose.foundation.hoverable
import androidx.compose.foundation.interaction.MutableInteractionSource
import androidx.compose.foundation.interaction.collectIsFocusedAsState
import androidx.compose.foundation.interaction.collectIsHoveredAsState
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.ColumnScope
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.RowScope
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.layout.wrapContentHeight
import androidx.compose.foundation.layout.wrapContentWidth
import androidx.compose.foundation.text.BasicTextField
import androidx.compose.foundation.text.KeyboardActions
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.key
import androidx.compose.runtime.mutableFloatStateOf
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberUpdatedState
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.autofill.ContentDataType
import androidx.compose.ui.draw.shadow
import androidx.compose.ui.focus.FocusRequester
import androidx.compose.ui.focus.focusRequester
import androidx.compose.ui.focus.onFocusChanged
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.SolidColor
import androidx.compose.ui.graphics.graphicsLayer
import androidx.compose.ui.input.key.Key
import androidx.compose.ui.input.key.KeyEventType
import androidx.compose.ui.input.key.key
import androidx.compose.ui.input.key.onKeyEvent
import androidx.compose.ui.input.key.onPreviewKeyEvent
import androidx.compose.ui.input.key.type
import androidx.compose.ui.input.pointer.PointerIcon
import androidx.compose.ui.input.pointer.pointerHoverIcon
import androidx.compose.ui.layout.onSizeChanged
import androidx.compose.ui.platform.LocalFocusManager
import androidx.compose.ui.semantics.CustomAccessibilityAction
import androidx.compose.ui.semantics.contentDataType
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.customActions
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.TextStyle
import androidx.compose.ui.text.input.ImeAction
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.text.input.PasswordVisualTransformation
import androidx.compose.ui.text.input.VisualTransformation
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.Dp
import androidx.compose.ui.unit.dp
import androidx.compose.ui.zIndex
import kotlin.math.roundToInt
import kotlin.math.sign
import kotlinx.serialization.json.JsonElement
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.contentOrNull

// What the Settings pages are built from (boards W-60a, A-60a): sections of rows whose controls end on one edge, fields
// that save when they are left, and lists put in order by dragging.

/** The height of what a Settings row links to, a button's: 30 on Windows, 40 on the phone. */
@Composable internal fun controlHeight(): Dp = if (isPhone()) 40.dp else 30.dp

/** The text size of a row, a field and a button: 13 on Windows, 14 on the phone. */
@Composable internal fun rowText() = if (isPhone()) T.lead else T.bodySm

/**
 * A titled part of a Settings page: plain on Windows, where the page is one card, a glass card of its own on the phone.
 */
@Composable
internal fun Part(
    title: String,
    meta: String? = null,
    modifier: Modifier = Modifier,
    action: (@Composable () -> Unit)? = null,
    content: @Composable ColumnScope.() -> Unit,
) {
    val phone = isPhone()
    Column(
        modifier
            .fillMaxWidth()
            .then(if (phone) Modifier.glass().padding(PaddingValues(Space.s16, Space.s14)) else Modifier)
    ) {
        TitleRow(
            title,
            Modifier.fillMaxWidth().heightIn(min = if (phone) 24.dp else 30.dp).padding(bottom = Space.s2),
            gap = Space.s10,
        ) {
            Text(
                meta.orEmpty(),
                style = T.meta,
                color = C.fg3,
                maxLines = 1,
                overflow = TextOverflow.Ellipsis,
                modifier = Modifier.weight(1f),
            )
            action?.invoke()
        }
        content()
    }
}

/**
 * One setting: its name over what it does, the control at the right edge; [under]: a wide control goes below on the
 * phone.
 */
@Composable
internal fun SettingRow(
    label: String,
    help: String? = null,
    first: Boolean = false,
    under: Boolean = false,
    helpColor: Color = C.fg3,
    labelStyle: TextStyle = rowText(),
    helpStyle: TextStyle = T.meta,
    control: @Composable RowScope.() -> Unit,
) {
    val phone = isPhone()
    val words: @Composable (Modifier) -> Unit = { m ->
        Column(m, verticalArrangement = Arrangement.spacedBy(Space.s2)) {
            Text(label, style = labelStyle, color = C.fg)
            if (help != null) Text(help, style = helpStyle, color = helpColor)
        }
    }
    val row = Modifier.fillMaxWidth().hairline(!first)
    if (phone && under)
        Column(row.padding(vertical = Space.s12), verticalArrangement = Arrangement.spacedBy(Space.s10)) {
            words(Modifier)
            Row(
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(Space.s8),
                content = control,
            )
        }
    else
        Row(
            row.padding(vertical = Space.s8).heightIn(min = if (phone) 40.dp else 32.dp),
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(if (phone) Space.s14 else Space.s24),
        ) {
            words(Modifier.weight(1f))
            Row(
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(Space.s8),
                content = control,
            )
        }
}

/** Where a control will be, before its value came. */
@Composable internal fun ControlBone(modifier: Modifier) = rememberBones().Block(modifier.height(fieldHeight()), FIELD)

/**
 * A one-line field with its [unit] inside, so every control of a page ends on one edge. A [secret] is masked, never
 * autocorrected and never offered to autofill. [mono]: an address, a command or a key's name. [lead] stands before the
 * text ("$"), [icon] after it.
 */
@Composable
internal fun LineField(
    label: String,
    value: String,
    onChange: (String) -> Unit,
    modifier: Modifier,
    unit: String? = null,
    lead: String? = null,
    icon: Glyph? = null,
    placeholder: String = "",
    secret: Boolean = false,
    mono: Boolean = false,
    onLeave: () -> Unit = {},
    onEnter: () -> Unit,
) {
    if (secret) LocalPrivate.current()
    val source = remember { MutableInteractionSource() }
    val focus = LocalFocusManager.current
    var entered by remember { mutableStateOf(false) } // the first focus event says "not focused": that is no leaving
    val phone = isPhone()
    val style =
        (if (secret || mono) T.mono else rowText().num).copy(
            color = C.fg,
            textAlign = if (unit != null) TextAlign.End else TextAlign.Start,
        )
    BasicTextField(
        value,
        onChange,
        singleLine = true,
        textStyle = style,
        cursorBrush = SolidColor(C.fg),
        interactionSource = source,
        visualTransformation = if (secret) PasswordVisualTransformation('•') else VisualTransformation.None,
        keyboardOptions =
            KeyboardOptions(
                autoCorrectEnabled = false,
                imeAction = ImeAction.Done,
                keyboardType =
                    when {
                        secret -> KeyboardType.Password
                        !unit.isNullOrEmpty() || lead != null -> KeyboardType.Decimal
                        else -> KeyboardType.Text
                    },
            ),
        keyboardActions =
            KeyboardActions(
                onDone = {
                    onEnter()
                    focus.clearFocus()
                }
            ),
        modifier =
            modifier
                .height(fieldHeight())
                .onFocusChanged {
                    if (it.isFocused) entered = true
                    else if (entered) {
                        entered = false
                        onLeave()
                    }
                }
                .onPreviewKeyEvent {
                    if (it.type == KeyEventType.KeyDown && it.key == Key.Enter) {
                        onEnter()
                        if (phone) focus.clearFocus()
                        true
                    } else false
                }
                .semantics {
                    contentDescription = label
                    if (secret) contentDataType = ContentDataType.None
                },
        decorationBox = { inner ->
            Row(
                Modifier.fieldFrame(source).padding(horizontal = Space.s12),
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(Space.s6),
            ) {
                if (lead != null) Text(lead, style = rowText(), color = C.fg4)
                Box(
                    Modifier.weight(1f),
                    contentAlignment = if (unit != null) Alignment.CenterEnd else Alignment.CenterStart,
                ) {
                    if (value.isEmpty())
                        Text(
                            placeholder,
                            style = if (mono) T.mono else if (icon != null && !phone) T.meta else rowText(),
                            color = C.fg4,
                            maxLines = 1,
                            overflow = TextOverflow.Ellipsis,
                        )
                    inner()
                }
                if (!unit.isNullOrEmpty()) Text(unit, style = rowText(), color = C.fg4, maxLines = 1)
                if (icon != null) Icon(icon, 14.dp, C.fg4)
            }
        },
    )
}

/**
 * A field that saves when it is left, and at Enter. What is typed is never replaced by a snapshot; [onSave] gets the
 * text and what to call when it was refused, which puts the stored value back; [onLeft]: left with nothing typed.
 * [value] null: not read yet.
 */
@Composable
internal fun SavedField(
    label: String,
    value: String?,
    modifier: Modifier = Modifier.width(112.dp),
    unit: String? = null,
    placeholder: String = "",
    onLeft: () -> Unit = {},
    onSave: (String, refused: () -> Unit) -> Unit,
) {
    if (value == null) return ControlBone(modifier)
    var typed by remember { mutableStateOf<String?>(null) }
    var sent by remember { mutableStateOf(false) }
    LaunchedEffect(value) {
        if (sent) {
            typed = null
            sent = false
        }
    }
    val commit = {
        val text = typed?.trim()
        if (text != null && !sent) {
            if (text == value) typed = null
            else {
                sent = true
                onSave(text) {
                    typed = null
                    sent = false
                }
            }
        }
    }
    val last by rememberUpdatedState(commit)
    DisposableEffect(Unit) { onDispose { last() } } // the page is left with the cursor still in the field
    LineField(
        label,
        typed ?: value,
        {
            typed = it
            sent = false
        },
        modifier,
        unit,
        placeholder = placeholder,
        onLeave = {
            if (typed.isNullOrBlank()) onLeft()
            commit()
        },
        onEnter = commit,
    )
}

/** The settings `settings.set` takes, as the pages read and save them. [values] null: not read yet. */
internal class SettingValues(val ops: OpRunner, val values: JsonObject?) {
    /** A value as its field shows it; 30.0 as 30. */
    fun text(key: String, part: String? = null): String? {
        val v = if (part == null) values?.get(key) else (values?.get(key) as? JsonObject)?.get(part)
        return (v as? JsonPrimitive)?.contentOrNull?.removeSuffix(".0") ?: if (values == null) null else ""
    }

    /** One number of `memory.bundle`, whose five are one setting. */
    fun saveBundle(part: String, n: JsonPrimitive, refused: () -> Unit) {
        bundle = JsonObject((bundle ?: values?.obj("memory.bundle") ?: return) + (part to n))
        save("memory.bundle", bundle!!) {
            bundle = null
            refused()
        }
    }

    /** All five numbers of `memory.bundle` at once. */
    fun saveBundle(all: JsonObject) {
        bundle = all
        save("memory.bundle", all) { bundle = null }
    }

    private var bundle: JsonObject? = null // as saved here: a second number typed before the snapshot keeps the first

    fun save(key: String, value: JsonElement, refused: () -> Unit = {}) {
        ops.run("settings.set", args("key" to key, "value" to value), toast = "Saved", inOrder = true) { d ->
                d.str("warning")?.let { Toast.show("Saved · $it") }
            }
            .invokeOnCompletion { if (ops.problem != null) refused() }
    }
}

/**
 * A typed number as the settings take it: whole, or with decimals when [decimals]; null when it is not one of at least
 * [min].
 */
fun settingNumber(text: String, decimals: Boolean = false, min: Int = 1): JsonPrimitive? {
    val whole = text.toIntOrNull()
    if (whole != null) return if (whole >= min) JsonPrimitive(whole) else null
    val d = text.toDoubleOrNull()?.takeIf { decimals && it.isFinite() && it > 0 } ?: return null
    return JsonPrimitive(d)
}

/**
 * A number setting with its [unit]; [part]: one number of a setting that holds several, which [onSave] saves with the
 * others.
 */
@Composable
internal fun NumberRow(
    v: SettingValues,
    key: String,
    label: String,
    unit: String,
    help: String? = null,
    first: Boolean = false,
    decimals: Boolean = false,
    min: Int = 1,
    onSave: ((JsonPrimitive, () -> Unit) -> Unit)? = null,
    part: String? = null,
) {
    SettingRow(label, help, first) {
        SavedField(label, v.text(key, part), unit = unit) { text, refused ->
            val n = settingNumber(text, decimals, min)
            when {
                n == null -> {
                    Toast.show(
                        "Not saved · $label takes a ${if (decimals) "" else "whole "}number${if (min > 0) " above 0" else ""}",
                        bad = true,
                    )
                    refused()
                }
                n.content == v.text(key, part) -> refused() // the same number, typed another way
                onSave != null -> onSave(n, refused)
                else -> v.save(key, n, refused)
            }
        }
    }
}

/**
 * A control of Choices.kt for a stored [value] (null: not read yet): [field] tells each change, and what it holds is
 * saved when the cursor leaves it, at Enter, and at once when the cursor is not in it. One left without a valid value
 * goes back to the stored one, and so does one that was refused.
 */
@Composable
internal fun <X : Any> SavedOnLeave(
    value: X?,
    onSave: (X, refused: () -> Unit) -> Unit,
    field: @Composable (X, Modifier, (X?) -> Unit) -> Unit,
) {
    if (value == null) return ControlBone(Modifier.width(112.dp))
    var again by remember { mutableIntStateOf(0) }
    key(value, again) {
        var now by remember { mutableStateOf<X?>(value) }
        var sent by remember { mutableStateOf<X>(value) }
        var inside by remember { mutableStateOf(false) }
        val commit = {
            val x = now
            if (x == null) {
                Toast.show("Not saved · the value is not valid", bad = true)
                again++
            } else if (x != sent) {
                sent = x
                onSave(x) { again++ }
            }
        }
        val last by rememberUpdatedState(commit)
        DisposableEffect(Unit) { onDispose { if (now != null) last() } } // the page is left with the cursor in it
        field(
            value,
            Modifier.onFocusChanged {
                    if (inside && !it.hasFocus) commit()
                    inside = it.hasFocus
                }
                .onPreviewKeyEvent {
                    (it.type == KeyEventType.KeyDown && it.key == Key.Enter).also { enter -> if (enter) commit() }
                },
        ) {
            now = it
            if (!inside && it != null) commit()
        }
    }
}

/**
 * A length of time kept in seconds, typed with its unit. One the server holds with a fraction (2.5) keeps the plain
 * field: whole numbers would round it.
 */
@Composable
internal fun SpanControl(v: SettingValues, key: String, label: String) {
    val stored = v.text(key)
    if (stored != null && stored.toIntOrNull() == null)
        SavedField(label, stored, unit = "sec") { text, refused ->
            settingNumber(text, decimals = true)?.let { v.save(key, it, refused) } ?: refused()
        }
    else
        SavedOnLeave(stored?.toInt(), { n, refused -> v.save(key, JsonPrimitive(n), refused) }) { n, m, change ->
            SpanField(label, n, listOf(TimeUnit.Seconds, TimeUnit.Minutes), 1..86_400, m, change)
        }
}

/** [Fold] on a Settings page: a card of its own on the phone, where the page is no card. */
@Composable
internal fun PageFold(title: String, content: @Composable ColumnScope.() -> Unit) =
    Column(if (isPhone()) Modifier.fillMaxWidth().glass().padding(PaddingValues(Space.s16, Space.s10)) else Modifier) {
        Fold(title) { Column(Modifier.fillMaxWidth(), content = content) }
    }

/** The field a press opened has the cursor. */
@Composable
internal fun Modifier.focusFirst(): Modifier {
    val focus = remember { FocusRequester() }
    LaunchedEffect(Unit) { focus.requestFocus() }
    return focusRequester(focus)
}

/** A select's width beside its label, or a field's for a long value. */
@Composable internal fun wideControl() = if (isPhone()) 164.dp else 184.dp

/** A select whose last choice, [other], turns it into a field for a value the list does not have. */
@Composable
internal fun PickOrType(
    label: String,
    value: String?,
    options: List<Pair<String, String>>,
    other: String,
    placeholder: String,
    onSave: (String, refused: () -> Unit) -> Unit,
) {
    val width = Modifier.width(wideControl())
    if (value == null) return ControlBone(width)
    var typing by remember(value) { mutableStateOf(false) }
    if (typing)
        return SavedField(label, "", width.focusFirst(), placeholder = placeholder, onLeft = { typing = false }) {
            text,
            _ ->
            if (text == value) typing = false else onSave(text) { typing = false }
        }
    val typeIt = "\u0000other"
    SelectField(
        value,
        (options + (value to value)).distinctBy { it.first } + (typeIt to other),
        { if (it == typeIt) typing = true else if (it != value) onSave(it) {} },
        width.semantics { contentDescription = label },
        fit = true,
    )
}

// --- a list in order of use

/** The list with its entry at [from] put at [to]. */
fun <X> List<X>.moved(from: Int, to: Int): List<X> = toMutableList().apply { add(to, removeAt(from)) }

/** Where an entry at [from], dragged [dy] px over rows [step] px high, lands in a list of [size]. */
fun dropIndex(from: Int, dy: Float, step: Float, size: Int): Int =
    (from + (dy / step).roundToInt()).coerceIn(0, size - 1)

/**
 * Rows in order of use. The grip at a row's left is dragged, or focused and moved with the arrow keys: the row lifts,
 * the others make room, and the drop saves with the op [move] names for the entry, its new place and the new order. The
 * new order shows at once and goes back when it is refused. [onGrab]: a drag starts (an open row closes); [more]: what
 * is under a row; [head]: the height of the first line of a row that has more, where its grip and number stand.
 */
@Composable
internal fun <X> SortRows(
    ops: OpRunner,
    items: List<X>,
    id: (X) -> String,
    name: (X) -> String,
    minHeight: Dp,
    move: (X, Int, List<X>) -> Pair<String, JsonObject>,
    onGrab: () -> Unit = {},
    head: Dp? = null,
    more: @Composable ColumnScope.(X) -> Unit = {},
    row: @Composable RowScope.(X) -> Unit,
) {
    val phone = isPhone()
    val ids = items.map(id)
    var order by remember { mutableStateOf<List<String>?>(null) } // as dropped, until the snapshot has it
    var pending by remember { mutableIntStateOf(0) }
    LaunchedEffect(ids) { if (pending == 0 || order == ids) order = null }
    val shown =
        order?.takeIf { it.size == ids.size && it.containsAll(ids) }?.map { o -> items[ids.indexOf(o)] } ?: items
    var held by remember { mutableStateOf<String?>(null) }
    var pulled by remember { mutableFloatStateOf(0f) }
    var step by remember { mutableFloatStateOf(1f) }
    val from = if (held == null) -1 else shown.indexOfFirst { id(it) == held }
    val dy = if (from < 0) 0f else pulled.coerceIn(-from * step, (shown.lastIndex - from) * step)
    val to = if (from < 0) -1 else dropIndex(from, dy, step, shown.size)
    fun put(a: Int, b: Int) {
        if (a < 0 || a == b || b !in shown.indices) return
        val next = shown.moved(a, b)
        val (op, args) = move(shown[a], b, next)
        order = next.map(id)
        pending++
        ops.run(op, args, toast = "Saved", inOrder = true).invokeOnCompletion {
            pending--
            if (ops.problem != null) order = null
        }
    }
    Column {
        shown.forEachIndexed { i, x ->
            key(id(x)) {
                val me = i == from
                val by =
                    if (from < 0 || me) 0f else if (i in from + 1..to) -step else if (i in to until from) step else 0f
                val slide by animateFloatAsState(by, Motion.spec(Motion.PAGE))
                var height by remember { mutableIntStateOf(1) }
                Column(
                    Modifier.zIndex(if (me) 1f else 0f)
                        .graphicsLayer { translationY = if (from < 0) 0f else if (me) dy else slide }
                        .then(
                            if (me)
                                Modifier.shadow(12.dp, FIELD)
                                    .background(C.surface3, FIELD)
                                    .border(1.dp, C.lineStrong, FIELD)
                            else Modifier.hairline(i + sign(by) > 0)
                        )
                ) {
                    Row(
                        Modifier.fillMaxWidth().heightIn(min = minHeight).onSizeChanged { height = it.height },
                        verticalAlignment = if (head == null) Alignment.CenterVertically else Alignment.Top,
                        horizontalArrangement = Arrangement.spacedBy(if (phone) Space.s8 else Space.s10),
                    ) {
                        val first = if (head == null) Modifier else Modifier.height(head).wrapContentHeight()
                        Grip(
                            name(x),
                            up = { put(i, i - 1) },
                            down = { put(i, i + 1) },
                            Modifier.draggable(
                                rememberDraggableState { pulled += it },
                                Orientation.Vertical,
                                startDragImmediately = true,
                                onDragStarted = {
                                    pulled = 0f
                                    step = height.toFloat()
                                    held = id(x)
                                    onGrab()
                                },
                                onDragStopped = {
                                    held = null
                                    put(from, to)
                                },
                            ),
                            first,
                        )
                        Text(
                            "${i + 1 + if (me) to - from else sign(by).toInt()}",
                            style = T.meta.num,
                            color = C.fg4,
                            modifier = first.width(10.dp),
                        )
                        row(x)
                    }
                    more(x)
                }
            }
        }
    }
}

/** The six dots a row is dragged by; the arrow keys, and a screen reader's actions, move it one place. */
@Composable
private fun Grip(name: String, up: () -> Unit, down: () -> Unit, drag: Modifier, place: Modifier) {
    val phone = isPhone()
    val source = remember { MutableInteractionSource() }
    val hover by source.collectIsHoveredAsState()
    val focused by source.collectIsFocusedAsState()
    // wider than its place in the row: the dots stand at the row's left edge
    Box(place.width(if (phone) 22.dp else 19.dp).wrapContentWidth(Alignment.End, unbounded = true)) {
        Box(
            Modifier.size(if (phone) 32.dp else 24.dp, if (phone) 44.dp else 32.dp)
                .focusRing(source, FIELD)
                .then(drag)
                .hoverable(source)
                .onKeyEvent {
                    if (it.type != KeyEventType.KeyDown || (it.key != Key.DirectionUp && it.key != Key.DirectionDown))
                        false
                    else {
                        if (it.key == Key.DirectionUp) up() else down()
                        true
                    }
                }
                .focusable(interactionSource = source)
                .pointerHoverIcon(PointerIcon.Hand)
                .semantics {
                    contentDescription = "Move $name"
                    customActions =
                        listOf(
                            CustomAccessibilityAction("Move up") {
                                up()
                                true
                            },
                            CustomAccessibilityAction("Move down") {
                                down()
                                true
                            },
                        )
                },
            contentAlignment = Alignment.Center,
        ) {
            Icon(I.grip, 16.dp, fade(if (hover || focused) C.fg else C.fg4))
        }
    }
}
