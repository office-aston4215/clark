package com.aston4215.clark.ui

import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.hoverable
import androidx.compose.foundation.interaction.MutableInteractionSource
import androidx.compose.foundation.interaction.collectIsFocusedAsState
import androidx.compose.foundation.interaction.collectIsHoveredAsState
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.IntrinsicSize
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.offset
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.layout.widthIn
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.BasicTextField
import androidx.compose.foundation.text.KeyboardActions
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.runtime.staticCompositionLocalOf
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.autofill.ContentDataType
import androidx.compose.ui.draw.alpha
import androidx.compose.ui.draw.clip
import androidx.compose.ui.draw.rotate
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.SolidColor
import androidx.compose.ui.graphics.TransformOrigin
import androidx.compose.ui.graphics.graphicsLayer
import androidx.compose.ui.input.key.Key
import androidx.compose.ui.input.key.KeyEventType
import androidx.compose.ui.input.key.key
import androidx.compose.ui.input.key.onPreviewKeyEvent
import androidx.compose.ui.input.key.type
import androidx.compose.ui.input.pointer.PointerIcon
import androidx.compose.ui.input.pointer.pointerHoverIcon
import androidx.compose.ui.layout.onSizeChanged
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.ui.semantics.contentDataType
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.input.ImeAction
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.text.input.PasswordVisualTransformation
import androidx.compose.ui.text.input.VisualTransformation
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.Dp
import androidx.compose.ui.unit.IntOffset
import androidx.compose.ui.unit.IntSize
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.compose.ui.window.Popup
import androidx.compose.ui.window.PopupProperties

// What the owner types into or picks from.

/** How high a field is: 36, on the phone 40. */
@Composable internal fun fieldHeight(): Dp = if (isPhone()) 40.dp else 36.dp

internal val FIELD = RoundedCornerShape(Radius.lg)

/**
 * The frame of everything typed into or picked from: a hairline, stronger under the pointer, 2 px in the text colour
 * with the cursor.
 */
@Composable
internal fun Modifier.fieldFrame(source: MutableInteractionSource): Modifier {
    val focused by source.collectIsFocusedAsState()
    val hover by source.collectIsHoveredAsState()
    return hoverable(source)
        .clip(FIELD)
        .background(C.field)
        .border(if (focused) 2.dp else 1.dp, fade(if (focused) C.fg else if (hover) C.tint5 else C.tint4), FIELD)
}

/** Keeps the window a secret field is in out of screenshots, recordings and the recents thumbnail (Android's host). */
val LocalPrivate = staticCompositionLocalOf<@Composable () -> Unit> { {} }

/** What a field holds: it picks the phone's keyboard and its Enter key. */
enum class Field {
    Text,
    Email,
    Url,
    Code,
    Search,
}

/**
 * A labelled text field (label 12 over the field). Never reset by a snapshot: the caller owns [value]. A [secret] is
 * masked, never autocorrected and never offered to autofill (prototype SecureField).
 */
@Composable
fun Input(
    value: String,
    onChange: (String) -> Unit,
    modifier: Modifier = Modifier,
    label: String? = null,
    placeholder: String = "",
    secret: Boolean = false,
    mono: Boolean = false,
    lines: Int = 1,
    enabled: Boolean = true,
    field: Field = Field.Text,
    last: Boolean = true,
    onSubmit: (() -> Unit)? = null,
) {
    if (secret) LocalPrivate.current()
    val source = remember { MutableInteractionSource() }
    Column(modifier, verticalArrangement = Arrangement.spacedBy(Space.s6)) {
        if (label != null) Text(label, style = T.meta, color = C.fg3)
        val style = (if (mono || secret) T.mono else rowText()).copy(color = C.fg)
        val action =
            if (lines > 1) ImeAction.Default
            else if (field == Field.Search) ImeAction.Search else if (last) ImeAction.Done else ImeAction.Next
        val type =
            when {
                field == Field.Code -> KeyboardType.NumberPassword
                secret -> KeyboardType.Password
                field == Field.Email -> KeyboardType.Email
                field == Field.Url -> KeyboardType.Uri
                else -> null
            }
        val keyboard =
            if (type == null) KeyboardOptions(imeAction = action)
            else KeyboardOptions(keyboardType = type, autoCorrectEnabled = false, imeAction = action)
        BasicTextField(
            value,
            onChange,
            enabled = enabled,
            singleLine = lines == 1,
            minLines = lines,
            textStyle = style,
            cursorBrush = SolidColor(C.fg),
            interactionSource = source,
            // Enter (or the keyboard's Done) on a one-line field runs [onSubmit], the dialog's main button
            modifier =
                (if (secret) Modifier.semantics { contentDataType = ContentDataType.None } else Modifier)
                    .onPreviewKeyEvent {
                        if (onSubmit != null && lines == 1 && it.type == KeyEventType.KeyDown && it.key == Key.Enter) {
                            onSubmit()
                            true
                        } else false
                    },
            visualTransformation = if (secret) PasswordVisualTransformation('•') else VisualTransformation.None,
            keyboardOptions = keyboard,
            keyboardActions = KeyboardActions(onDone = { onSubmit?.invoke() }, onSearch = { onSubmit?.invoke() }),
            decorationBox = { inner ->
                Box(
                    Modifier.fillMaxWidth()
                        .heightIn(min = fieldHeight())
                        .fieldFrame(source)
                        .padding(horizontal = Space.s12, vertical = Space.s8),
                    contentAlignment = if (lines == 1) Alignment.CenterStart else Alignment.TopStart,
                ) {
                    // words, not a secret: the text font, as in the fields beside it
                    if (value.isEmpty()) Text(placeholder, style = if (secret) rowText() else style, color = C.fg4)
                    inner()
                }
            },
        )
    }
}

/** A dropdown that looks like a field (12 label over the field); [plain]: only its words and the chevron. */
@Composable
fun SelectField(
    value: String,
    options: List<Pair<String, String>>,
    onPick: (String) -> Unit,
    modifier: Modifier = Modifier,
    label: String? = null,
    placeholder: String = "",
    fit: Boolean = false,
    plain: Boolean = false,
) {
    var open by remember { mutableStateOf(false) }
    val source = remember { MutableInteractionSource() }
    var drawn by remember { mutableStateOf(IntSize.Zero) }
    Column(modifier, verticalArrangement = Arrangement.spacedBy(Space.s6)) {
        if (label != null) Text(label, style = T.meta, color = C.fg3)
        Box {
            Row(
                Modifier.fillMaxWidth()
                    .height(if (plain) 32.dp else fieldHeight())
                    .then(if (plain) Modifier.focusRing(source, FIELD, 3.dp) else Modifier.fieldFrame(source))
                    .onSizeChanged { drawn = it }
                    .clickable(source, null, onClick = { open = true })
                    .pointerHoverIcon(PointerIcon.Hand)
                    .padding(start = if (plain) 0.dp else Space.s12, end = if (plain) 0.dp else Space.s10),
                verticalAlignment = Alignment.CenterVertically,
            ) {
                val shown = options.firstOrNull { it.first == value }?.second ?: value
                Text(
                    shown.ifEmpty { placeholder },
                    style = rowText(),
                    color = if (shown.isEmpty()) C.fg4 else C.fg,
                    maxLines = 1,
                    overflow = TextOverflow.Ellipsis,
                    textAlign = if (plain) TextAlign.End else null,
                    modifier = Modifier.weight(1f),
                )
                if (options.isNotEmpty())
                    Icon(I.chevronRight, 12.dp, C.fg4, Modifier.padding(start = Space.s6).rotate(90f))
            }
            if (open)
                Menu(
                    options,
                    IntOffset(0, drawn.height + 4),
                    { open = false },
                    if (fit) with(LocalDensity.current) { drawn.width.toDp() } else null,
                ) {
                    onPick(it)
                    open = false
                }
        }
    }
}

/** A dropdown's list, under its field. */
@Composable
fun Menu(
    options: List<Pair<String, String>>,
    offset: IntOffset,
    onDismiss: () -> Unit,
    fit: Dp? = null,
    onPick: (String) -> Unit,
) {
    Popup(offset = offset, onDismissRequest = onDismiss, properties = PopupProperties(focusable = true)) {
        val shown = entered(Motion.SCRIM)
        Column(
            Modifier.graphicsLayer {
                    alpha = shown.value
                    scaleY = 0.94f + 0.06f * shown.value
                    transformOrigin = TransformOrigin(0.5f, 0f)
                }
                .widthIn(min = fit ?: 180.dp, max = 320.dp)
                .then(if (fit != null) Modifier.width(IntrinsicSize.Max) else Modifier)
                .clip(RoundedCornerShape(Radius.x2))
                .background(C.pop)
                .border(1.dp, C.tint4, RoundedCornerShape(Radius.x2))
                .heightIn(max = 280.dp)
                .verticalScroll(rememberScrollState())
                .padding(Space.s4)
        ) {
            for ((key, text) in options) Text(
                text,
                style = T.bodySm,
                color = C.fg,
                maxLines = 1,
                overflow = TextOverflow.Ellipsis,
                modifier =
                    Modifier.fillMaxWidth()
                        .clip(RoundedCornerShape(Radius.md))
                        .press(RoundedCornerShape(Radius.md)) { onPick(key) }
                        .padding(horizontal = Space.s10, vertical = Space.s8),
            )
        }
    }
}

/** A search field in a glass capsule (32 high; the page headers' search). */
@Composable
fun SearchField(
    value: String,
    onChange: (String) -> Unit,
    placeholder: String,
    modifier: Modifier = Modifier,
    onSearch: (() -> Unit)? = null,
) {
    val source = remember { MutableInteractionSource() }
    val focused by source.collectIsFocusedAsState()
    Row(
        modifier
            .height(32.dp)
            .border(if (focused) 2.dp else 1.dp, fade(if (focused) C.fg else C.tint4), CircleShape)
            .background(C.glassBase, CircleShape)
            .padding(horizontal = Space.s14),
        verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.spacedBy(Space.s6),
    ) {
        Icon(I.search, 14.dp, C.fg4)
        BasicTextField(
            value,
            onChange,
            singleLine = true,
            textStyle = T.bodySm.copy(color = C.fg),
            cursorBrush = SolidColor(C.fg),
            interactionSource = source,
            keyboardOptions =
                KeyboardOptions(imeAction = if (onSearch != null) ImeAction.Search else ImeAction.Default),
            keyboardActions = KeyboardActions(onSearch = { onSearch?.invoke() }),
            modifier =
                Modifier.weight(1f).onPreviewKeyEvent {
                    if (onSearch != null && it.type == KeyEventType.KeyDown && it.key == Key.Enter) {
                        onSearch()
                        true
                    } else false
                },
            decorationBox = { inner ->
                Box {
                    if (value.isEmpty()) Text(placeholder, style = T.bodySm, color = C.fg4)
                    inner()
                }
            },
        )
    }
}

/**
 * Six cells over one hidden field: digits only, paste fills them all; while it has the focus, the next empty cell is
 * outlined.
 */
@Composable
fun CodeCells(value: String, onChange: (String) -> Unit, error: Boolean) {
    val source = remember { MutableInteractionSource() }
    val focused by source.collectIsFocusedAsState()
    BasicTextField(
        value,
        { onChange(it.filter(Char::isDigit).take(6)) },
        singleLine = true,
        cursorBrush = SolidColor(Color.Transparent),
        interactionSource = source,
        textStyle = T.body.copy(color = Color.Transparent),
        keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.NumberPassword),
        decorationBox = { inner ->
            Box {
                Box(Modifier.size(1.dp)) { inner() }
                Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(Space.s8)) {
                    repeat(6) { i ->
                        val current = focused && i == value.length
                        val cell = RoundedCornerShape(Radius.xl)
                        Box(
                            Modifier.weight(1f)
                                .height(48.dp)
                                .clip(cell)
                                .background(C.field)
                                .border(
                                    if (current) 1.5.dp else 1.dp,
                                    when {
                                        error -> C.danger.copy(alpha = 0.6f)
                                        current -> C.fg3
                                        else -> C.tint4
                                    },
                                    cell,
                                ),
                            contentAlignment = Alignment.Center,
                        ) {
                            Text(
                                value.getOrNull(i)?.toString() ?: "",
                                style = T.title2.copy(fontSize = 20.sp, fontWeight = FontWeight.SemiBold),
                                color = C.fg,
                                textAlign = TextAlign.Center,
                            )
                        }
                    }
                }
            }
        },
    )
}
