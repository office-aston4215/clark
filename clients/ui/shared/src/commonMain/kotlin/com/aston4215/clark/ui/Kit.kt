package com.aston4215.clark.ui

import androidx.compose.animation.AnimatedVisibility
import androidx.compose.animation.core.Animatable
import androidx.compose.animation.core.InfiniteRepeatableSpec
import androidx.compose.animation.core.InfiniteTransition
import androidx.compose.animation.core.LinearEasing
import androidx.compose.animation.core.animateDpAsState
import androidx.compose.animation.core.animateFloat
import androidx.compose.animation.core.infiniteRepeatable
import androidx.compose.animation.core.rememberInfiniteTransition
import androidx.compose.animation.core.tween
import androidx.compose.animation.expandVertically
import androidx.compose.animation.fadeIn
import androidx.compose.animation.fadeOut
import androidx.compose.animation.shrinkVertically
import androidx.compose.foundation.Canvas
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
import androidx.compose.foundation.layout.ColumnScope
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.RowScope
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.offset
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.layout.widthIn
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.selection.toggleable
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.LocalContentColor
import androidx.compose.material3.Text
import androidx.compose.material3.minimumInteractiveComponentSize
import androidx.compose.runtime.Composable
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.State
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateMapOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.alpha
import androidx.compose.ui.draw.clip
import androidx.compose.ui.draw.drawBehind
import androidx.compose.ui.draw.drawWithContent
import androidx.compose.ui.draw.rotate
import androidx.compose.ui.draw.shadow
import androidx.compose.ui.geometry.CornerRadius
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.geometry.Size
import androidx.compose.ui.graphics.Brush
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.PathEffect
import androidx.compose.ui.graphics.RectangleShape
import androidx.compose.ui.graphics.Shape
import androidx.compose.ui.graphics.drawOutline
import androidx.compose.ui.graphics.drawscope.DrawScope
import androidx.compose.ui.graphics.drawscope.Stroke
import androidx.compose.ui.graphics.drawscope.translate
import androidx.compose.ui.graphics.vector.PathParser
import androidx.compose.ui.input.key.key
import androidx.compose.ui.input.pointer.PointerIcon
import androidx.compose.ui.input.pointer.pointerHoverIcon
import androidx.compose.ui.layout.layout
import androidx.compose.ui.layout.onPlaced
import androidx.compose.ui.layout.positionInParent
import androidx.compose.ui.semantics.LiveRegionMode
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.heading
import androidx.compose.ui.semantics.liveRegion
import androidx.compose.ui.semantics.role
import androidx.compose.ui.semantics.selected
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.semantics.stateDescription
import androidx.compose.ui.text.SpanStyle
import androidx.compose.ui.text.buildAnnotatedString
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.text.withStyle
import androidx.compose.ui.unit.Dp
import androidx.compose.ui.unit.TextUnit
import androidx.compose.ui.unit.dp
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.compose.LocalLifecycleOwner
import kotlinx.coroutines.launch

// The components every board repeats, from the approved mockups. Pages build
// from these; a page that needs something they lack adds it here, in the same style.

private val logoPath by lazy { PathParser().parsePathString(LOGO_PATH).toPath() }

/** The owner's white wolf mark, fitted into [width] x [height] (the boards draw it 18 x 27). */
@Composable
fun Logo(modifier: Modifier = Modifier, width: Dp = 18.dp, height: Dp = 27.dp, color: Color = C.white) {
    Canvas(modifier.size(width, height)) {
        val b = logoPath.getBounds()
        val k = minOf(size.width / b.width, size.height / b.height)
        translate((size.width - b.width * k) / 2 - b.left * k, (size.height - b.height * k) / 2 - b.top * k) {
            this.drawContext.transform.scale(k, k, Offset.Zero)
            drawPath(logoPath, color)
        }
    }
}

private val glassBrush =
    Brush.verticalGradient( // the boards' 160deg sheen, near enough
        0f to C.white.copy(alpha = 0.085f),
        0.45f to C.white.copy(alpha = 0.02f),
        1f to C.white.copy(alpha = 0.035f),
    )

/**
 * A glass panel: dark tint over the aurora, the boards' gradient sheen, a hairline border and the top highlight.
 * ponytail: no backdrop blur (Compose has no backdrop-filter); the tint is a little denser instead.
 */
fun Modifier.glass(
    shape: Shape = RoundedCornerShape(Radius.card),
    tint: Color = C.glassCard,
    sheen: Brush = glassBrush,
): Modifier =
    this.shadow(
            30.dp,
            shape,
            ambientColor = Color.Black.copy(alpha = 0.85f),
            spotColor = Color.Black.copy(alpha = 0.85f),
        )
        .clip(shape)
        .background(tint)
        .background(sheen)
        .border(1.dp, C.tint3, shape)
        .drawBehind { edge(Side.Top, C.tint3, inset = Radius.sheet) }

/** A glass card with the boards' padding (16 18); its children stack with no gap. */
@Composable
fun Glass(
    modifier: Modifier = Modifier,
    padding: PaddingValues = PaddingValues(horizontal = Space.s18, vertical = Space.s16),
    content: @Composable ColumnScope.() -> Unit,
) {
    Column(modifier.glass().padding(padding), content = content)
}

/** The title row of a card or a part of a page (13 Medium in the text colour); [rest] is what stands beside it. */
@Composable
internal fun TitleRow(
    title: String,
    modifier: Modifier = Modifier,
    gap: Dp = 0.dp,
    icon: Glyph? = null,
    rest: @Composable RowScope.() -> Unit,
) =
    Row(modifier, verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(gap)) {
        if (icon != null) Icon(icon, 14.dp, C.fg3, Modifier.padding(end = Space.s8))
        Text(
            title,
            style = T.label,
            color = C.fg,
            maxLines = 1,
            overflow = TextOverflow.Ellipsis,
            modifier = Modifier.semantics { heading() },
        )
        rest()
    }

/**
 * A titled glass section: "Title ...... meta" (or a [header] of its own) over its rows. Padded 16 18 (phone 14 16); the
 * rows sit 8 below the title, 4 on the phone. [fill] gives the rows the rest of a section whose height is set.
 */
@Composable
fun Section(
    title: String,
    modifier: Modifier = Modifier,
    meta: String? = null,
    metaColor: Color = C.fg3,
    fill: Boolean = false,
    icon: Glyph? = null,
    header: (@Composable RowScope.() -> Unit)? = null,
    content: @Composable ColumnScope.() -> Unit,
) {
    val phone = isPhone()
    Glass(modifier, padding = if (phone) PaddingValues(Space.s16, Space.s14) else PaddingValues(Space.s18, Space.s16)) {
        TitleRow(title, icon = icon) {
            if (header != null) header()
            else {
                Spacer(Modifier.weight(1f).widthIn(min = Space.s8))
                if (meta != null)
                    Text(
                        meta,
                        style = T.bodySm,
                        color = metaColor,
                        maxLines = 1,
                        overflow = TextOverflow.Ellipsis,
                        modifier = Modifier.padding(start = Space.s8),
                    )
            }
        }
        Column(
            (if (fill) Modifier.weight(1f) else Modifier).padding(top = if (phone) Space.s4 else Space.s8),
            content = content,
        )
    }
}

/** A count in a page header's line: the number bold, the word muted. */
data class Stat(val value: String, val label: String, val color: Color = C.fg)

private val STAT_BONES = listOf(52.dp, 86.dp, 78.dp)

/** How high a Windows page's header is with its counts: the button row, the gap and the counts. */
internal val PAGE_HEAD = 52.dp

/** Title, its quiet subtitle, the counts line, and the actions at the right (every page board). */
@Composable
fun PageHeader(
    title: String,
    subtitle: String? = null,
    stats: List<Stat> = emptyList(),
    bones: Bones? = null,
    actions: @Composable RowScope.() -> Unit = {},
) {
    val menu = LocalMenuButton.current
    if (menu != null) { // phone (board A-12): a 56 bar, menu | title over subtitle | actions; the stats under it
        Column(Modifier.fillMaxWidth()) {
            Row(
                Modifier.bleed(Space.s10).height(56.dp).padding(end = Space.s4),
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(Space.s6),
            ) {
                menu()
                Column(Modifier.weight(1f).onAurora()) {
                    Text(title, style = T.pageTitle, color = C.fg)
                    if (subtitle != null)
                        Text(subtitle, style = T.meta, color = C.fg4, maxLines = 1, overflow = TextOverflow.Ellipsis)
                    else bones?.Line(130.dp, modifier = Modifier.semanticsLabel("Loading"))
                }
                Row(
                    horizontalArrangement = Arrangement.spacedBy(Space.s4),
                    verticalAlignment = Alignment.CenterVertically,
                    content = actions,
                )
            }
            if (bones != null && stats.isEmpty())
                Row(
                    Modifier.padding(start = Space.s2, top = Space.s4),
                    horizontalArrangement = Arrangement.spacedBy(Space.s14),
                ) {
                    for (w in STAT_BONES) bones.Line(w, 16.dp)
                }
            if (stats.isNotEmpty())
                Row(
                    Modifier.padding(start = Space.s2, top = Space.s4).onAurora(),
                    horizontalArrangement = Arrangement.spacedBy(Space.s14),
                ) {
                    for (s in stats) Row {
                        Text(s.value, style = T.bodySm.copy(fontWeight = FontWeight.Medium), color = s.color)
                        Text(" ${s.label}", style = T.bodySm, color = C.fg4)
                    }
                }
        }
        return
    }
    Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.Top) {
        Column(Modifier.weight(1f)) {
            Column(Modifier.onAurora()) {
                // as high as the buttons at the right, so the title is centred on them
                Box(Modifier.heightIn(min = 30.dp), Alignment.CenterStart) {
                    Row(Modifier, Arrangement.spacedBy(Space.s12), Alignment.CenterVertically) {
                        Text(
                            title,
                            style = T.pageTitle.copy(shadow = shadowed),
                            color = C.fg,
                            modifier = Modifier.alignByBaseline(),
                        )
                        if (subtitle != null)
                            Text(
                                subtitle,
                                style = T.bodySm.copy(shadow = shadowed),
                                color = C.fg4,
                                modifier = Modifier.alignByBaseline(),
                            )
                        else bones?.Line(140.dp, 16.dp, Modifier.semanticsLabel("Loading"))
                    }
                }
                if (bones != null && stats.isEmpty())
                    Row(Modifier.padding(top = Space.s4), horizontalArrangement = Arrangement.spacedBy(Space.s16)) {
                        for (w in STAT_BONES) bones.Line(w)
                    }
                if (stats.isNotEmpty())
                    Row(Modifier.padding(top = Space.s4), horizontalArrangement = Arrangement.spacedBy(Space.s16)) {
                        for (s in stats) Row {
                            Text(
                                s.value,
                                style = T.meta.copy(fontWeight = FontWeight.Medium, shadow = shadowed),
                                color = s.color,
                            )
                            Text(" ${s.label}", style = T.meta.copy(shadow = shadowed), color = C.fg4)
                        }
                    }
            }
        }
        Row(
            horizontalArrangement = Arrangement.spacedBy(Space.s8),
            verticalAlignment = Alignment.CenterVertically,
            content = actions,
        )
    }
}

/** Text tabs over a hairline, [under] below them; the selected one is underlined (gap 22). */
@Composable
fun Tabs(
    labels: List<String>,
    selected: Int,
    onSelect: (Int) -> Unit,
    modifier: Modifier = Modifier,
    halo: Boolean = true,
    counts: List<Int> = emptyList(),
    under: Dp = 10.dp,
) {
    // The underline slides from the tab left to the one picked (each tab's x and width as laid out).
    val spans = remember { mutableStateMapOf<Int, Pair<Float, Float>>() }
    val left = remember { Animatable(Float.NaN) }
    val width = remember { Animatable(0f) }
    val target = spans[selected]
    LaunchedEffect(target) {
        val (x, w) = target ?: return@LaunchedEffect
        if (left.value.isNaN() || Motion.reduced.value) {
            left.snapTo(x)
            width.snapTo(w)
            return@LaunchedEffect
        }
        launch { left.animateTo(x, Motion.spec(Motion.PANEL)) }
        width.animateTo(w, Motion.spec(Motion.PANEL))
    }
    Box(
        modifier.fillMaxWidth().drawBehind {
            edge(Side.Bottom, C.tint3)
            if (!left.value.isNaN())
                drawLine(
                    C.fg,
                    Offset(left.value, size.height - 1.dp.toPx()),
                    Offset(left.value + width.value, size.height - 1.dp.toPx()),
                    2.dp.toPx(),
                )
        }
    ) {
        Row(if (halo) Modifier.onAurora() else Modifier, horizontalArrangement = Arrangement.spacedBy(Space.s22)) {
            labels.forEachIndexed { i, label ->
                val on = i == selected
                val n = counts.getOrElse(i) { 0 }
                Text(
                    buildAnnotatedString {
                        append(label)
                        if (n > 0) withStyle(SpanStyle(color = C.warn)) { append(" $n") }
                    },
                    style = T.bodySm,
                    color = fade(if (on) C.fg else C.fg4),
                    modifier =
                        Modifier.onPlaced { spans[i] = it.positionInParent().x to it.size.width.toFloat() }
                            .press { onSelect(i) }
                            .semantics {
                                this.selected = on
                                role = Role.Tab
                            }
                            .padding(bottom = under),
                )
            }
        }
    }
}

/**
 * The boards' segmented control: pills in a glass capsule, the chosen one lit. [small]: inside a card's title or a row
 * of facts.
 */
@Composable
internal fun Segmented(labels: List<String>, selected: Int, onSelect: (Int) -> Unit, small: Boolean = false) {
    Row(
        Modifier.border(1.dp, C.tint3, CircleShape)
            .background(C.glassBase, CircleShape)
            .padding(if (small) Space.s2 else Space.s4),
        horizontalArrangement = Arrangement.spacedBy(Space.s2),
    ) {
        labels.forEachIndexed { i, label -> SegItem(label, i == selected, small) { onSelect(i) } }
    }
}

/** One pill: the chosen one lit, a faint tint under the pointer; both fade. */
@Composable
internal fun SegItem(label: String, on: Boolean, small: Boolean = false, onClick: () -> Unit) {
    val source = remember { MutableInteractionSource() }
    val hover by source.collectIsHoveredAsState()
    Box(
        Modifier.height(if (small) 22.dp else if (isPhone()) 36.dp else 28.dp)
            .focusRing(source, CircleShape)
            .background(fade(if (on) C.tint4 else if (hover) C.tint2 else Color.Transparent), CircleShape)
            .hoverable(source)
            .clickable(source, null, onClick = onClick)
            .pointerHoverIcon(PointerIcon.Hand)
            .semantics {
                selected = on
                role = Role.Tab
            }
            .padding(horizontal = if (small) Space.s12 else Space.s14),
        contentAlignment = Alignment.Center,
    ) {
        Text(
            label,
            style = if (small) T.meta else T.bodySm,
            color = fade(if (on || hover) C.fg else C.fg3),
            maxLines = 1,
        )
    }
}

/** The fainter sheen of [C.glassSheet]. */
internal val sheetBrush =
    Brush.verticalGradient(0f to C.white.copy(alpha = 0.045f), 0.3f to C.white.copy(alpha = 0.012f))

/** How high a button is: 26 in a list's row on Windows, 48 for a phone screen's one main button. */
enum class BtnSize {
    Row,
    Normal,
    Main,
}

@Composable
private fun BtnSize.height(): Dp =
    when (this) {
        BtnSize.Row -> if (isPhone()) 40.dp else 26.dp
        BtnSize.Normal -> if (isPhone()) 40.dp else 30.dp
        BtnSize.Main -> if (isPhone()) 48.dp else 40.dp
    }

enum class Kind {
    Pill,
    Primary,
    Danger,
    DangerOutline,
    Solid,
    Quiet,
    QuietDanger,
}

/**
 * A button as the boards draw them ([size]): Pill = glass outline (the common one), Primary = white, Danger = red,
 * DangerOutline = a glass pill in the danger text colour (Remove), Solid = the chat's square surface button, Quiet =
 * text only, QuietDanger = the same in the danger text colour. [hint] is a key cap (Windows approvals: A, D); [on]:
 * what it acts on, for a screen reader, where a page has several with the same word.
 */
@Composable
fun Btn(
    text: String,
    onClick: () -> Unit,
    modifier: Modifier = Modifier,
    kind: Kind = Kind.Pill,
    icon: Glyph? = null,
    enabled: Boolean = true,
    hint: String? = null,
    size: BtnSize = BtnSize.Normal,
    on: String? = null,
) {
    val source = remember { MutableInteractionSource() }
    val hover by source.collectIsHoveredAsState()
    val shape = if (kind == Kind.Solid) RoundedCornerShape(Radius.md) else CircleShape
    val (bg, fg, line) =
        when (kind) {
            Kind.Pill -> Triple(if (hover) C.tint3 else C.glassBase, C.fg, C.tint4)
            Kind.Primary -> Triple(if (hover) C.white else C.fg, C.black, Color.Transparent)
            Kind.Danger -> Triple(C.danger, C.white, Color.Transparent)
            Kind.DangerOutline ->
                Triple(if (hover) C.tint3 else C.glassBase, C.dangerFg, C.dangerFg.copy(alpha = 0.35f))
            Kind.Solid -> Triple(if (hover) C.surface3 else C.surface2, C.fg, C.lineSolid)
            Kind.Quiet,
            Kind.QuietDanger ->
                Triple(
                    if (hover) C.tint2 else Color.Transparent,
                    if (kind == Kind.Quiet) C.fg3 else C.dangerFg,
                    Color.Transparent,
                )
        }
    val strong = kind == Kind.Primary || kind == Kind.Danger || kind == Kind.Solid
    Row(
        modifier
            .then(if (on == null) Modifier else Modifier.semanticsLabel("$text: $on"))
            .touchTarget()
            .height(size.height())
            .focusRing(source, shape, if (kind == Kind.Primary) 3.dp else 0.dp)
            .clip(shape)
            .background(fade(bg))
            .border(1.dp, line, shape)
            .hoverable(source)
            .clickable(source, null, enabled = enabled, role = Role.Button, onClick = onClick)
            .pointerHoverIcon(PointerIcon.Hand)
            .padding(
                horizontal =
                    if (kind == Kind.Primary || kind == Kind.Danger) Space.s16
                    else if (kind == Kind.Solid) Space.s12 else Space.s14
            ),
        verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.spacedBy(Space.s6, Alignment.CenterHorizontally),
    ) {
        val color = if (enabled) fg else fg.copy(alpha = 0.4f)
        if (icon != null) Icon(icon, 14.dp, color)
        Text(
            text,
            style = if (strong) rowText().copy(fontWeight = FontWeight.Medium) else rowText(),
            color = color,
            maxLines = 1,
        )
        if (hint != null) KeyCap(hint, dark = kind == Kind.Primary)
    }
}

/** A square icon button (rail, caption, composer). */
@Composable
fun IconBtn(
    glyph: Glyph,
    label: String,
    onClick: () -> Unit,
    modifier: Modifier = Modifier,
    size: Dp = 36.dp,
    selected: Boolean = false,
    color: Color = if (selected) C.fg else C.fg3,
    iconSize: Dp = 16.dp,
    shape: Shape = RoundedCornerShape(Radius.md),
    enabled: Boolean = true,
) {
    val source = remember { MutableInteractionSource() }
    val hover by source.collectIsHoveredAsState()
    val lit = hover && enabled
    Box(
        modifier
            .touchTarget()
            .size(size)
            .focusRing(source, shape)
            .clip(shape)
            .background(fade(if (selected) C.tint3 else if (lit) C.tint2 else Color.Transparent))
            .hoverable(source)
            .clickable(source, null, enabled = enabled, role = Role.Button, onClick = onClick)
            .then(if (enabled) Modifier.pointerHoverIcon(PointerIcon.Hand) else Modifier)
            .semanticsLabel(label),
        contentAlignment = Alignment.Center,
    ) {
        Icon(glyph, iconSize, fade(if (lit && !selected) C.fg else color))
    }
}

/**
 * The phone's 48 touch target around a smaller drawn control (prototype Button.kt, c647871c); Windows keeps its size.
 */
@Composable fun Modifier.touchTarget(): Modifier = if (isPhone()) minimumInteractiveComponentSize() else this

/**
 * A 2 px ring in the text colour while the control has keyboard focus (prototype FocusRing). [out]: how far outside the
 * control it runs, round words and what is as light as the ring.
 */
@Composable
fun Modifier.focusRing(source: MutableInteractionSource, shape: Shape, out: Dp = 0.dp): Modifier {
    val focused by source.collectIsFocusedAsState()
    if (!focused) return this
    if (out == 0.dp) return border(2.dp, C.fg, shape)
    return drawWithContent {
        drawContent()
        val o = out.toPx()
        val ring = shape.createOutline(Size(size.width + 2 * o, size.height + 2 * o), layoutDirection, this)
        translate(-o, -o) { drawOutline(ring, C.fg, style = Stroke(2.dp.toPx())) }
    }
}

@Composable
fun KeyCap(key: String, dark: Boolean = false) {
    Text(
        key,
        style = T.caption.copy(letterSpacing = TextUnit.Unspecified),
        color = if (dark) C.fg5 else C.fg4,
        modifier =
            Modifier.border(
                    1.dp,
                    if (dark) Color.Black.copy(alpha = 0.3f) else C.lineSolid,
                    RoundedCornerShape(Radius.sm),
                )
                .padding(horizontal = Space.s4),
    )
}

/** A status dot; [halo] adds the boards' 3 px ring of the same colour. */
@Composable
fun Dot(color: Color, size: Dp = 8.dp, halo: Boolean = false, modifier: Modifier = Modifier) {
    val c = fade(color, Motion.PAGE) // a state change (Online, Offline) fades
    Canvas(modifier.size(size)) {
        if (halo) drawCircle(c.copy(alpha = 0.16f), radius = this.size.minDimension / 2 + 3.dp.toPx())
        drawCircle(c)
    }
}

/**
 * One row of a section's list: dot, title over its sub, the trailing values or buttons; a hairline above all but the
 * first. Windows 13 over 12, gap 10; the phone 14 over 13, gap 12, and a chevron when the row opens something.
 */
@Composable
fun ListRow(
    title: String,
    sub: String? = null,
    dot: Color? = null,
    first: Boolean = false,
    minHeight: Dp = 48.dp,
    note: String? = null,
    noteColor: Color = C.fg4,
    onClick: (() -> Unit)? = null,
    trailing: @Composable RowScope.() -> Unit = {},
) {
    val phone = isPhone()
    Row(
        Modifier.fillMaxWidth()
            .hairline(!first)
            .pressRow(onClick)
            .heightIn(min = minHeight)
            .padding(vertical = Space.s6),
        verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.spacedBy(if (phone) Space.s12 else Space.s10),
    ) {
        if (dot != null) Dot(dot, halo = dot.lit)
        Column(Modifier.weight(1f)) {
            Text(
                title,
                style = if (phone) T.body else T.bodySm,
                color = C.fg,
                maxLines = 1,
                overflow = TextOverflow.Ellipsis,
            )
            if (!sub.isNullOrEmpty())
                Text(
                    sub,
                    style = if (phone) T.bodySm else T.meta,
                    color = C.fg4,
                    maxLines = 1,
                    overflow = TextOverflow.Ellipsis,
                )
            if (note != null)
                Text(note, style = T.meta, color = noteColor, maxLines = 1, overflow = TextOverflow.Ellipsis)
        }
        CompositionLocalProvider(LocalContentColor provides C.fg3) {
            Row(
                horizontalArrangement = Arrangement.spacedBy(Space.s6),
                verticalAlignment = Alignment.CenterVertically,
                content = trailing,
            )
        }
        if (phone && onClick != null) Icon(I.chevronRight, 14.dp, C.fg4)
    }
}

/** A row's trailing words (Windows 12, phone 13), clickable when they are an action (the phone's "Try again"). */
@Composable
fun Trail(text: String, color: Color = C.fg3, onClick: (() -> Unit)? = null) =
    Text(
        text,
        style = if (isPhone()) T.bodySm else T.meta,
        color = color,
        maxLines = 1,
        modifier = Modifier.press(onClick = onClick),
    )

/** "label ...... value" lines (card footers, detail facts). */
@Composable
fun Facts(rows: List<Pair<String, String>>) {
    Column(verticalArrangement = Arrangement.spacedBy(Space.s4)) {
        for ((label, value) in rows) Row {
            Text(label, style = T.meta, color = C.fg4)
            Text(
                value,
                style = T.meta,
                color = C.fg,
                textAlign = TextAlign.End,
                maxLines = 1,
                overflow = TextOverflow.Ellipsis,
                modifier = Modifier.weight(1f).padding(start = Space.s12),
            )
        }
    }
}

/**
 * The boards' switch: 34 x 20, white with a black knob when on, line-solid with a fg-4 knob when off. [saving]: the
 * change is not answered yet, so it is dimmed, takes no press and says so.
 */
@Composable
fun Toggle(on: Boolean, modifier: Modifier = Modifier, saving: Boolean = false, onChange: (Boolean) -> Unit) {
    val x by animateDpAsState(if (on) 14.dp else 0.dp, Motion.spec(Motion.SCRIM))
    val source = remember { MutableInteractionSource() }
    Box(
        modifier
            .size(34.dp, 20.dp)
            .focusRing(source, CircleShape, 3.dp)
            .alpha(if (saving) 0.5f else 1f)
            .clip(CircleShape)
            .background(fade(if (on) C.fg else C.lineSolid, Motion.SCRIM))
            .toggleable(on, source, null, enabled = !saving, role = Role.Switch, onValueChange = onChange)
            .semantics { if (saving) stateDescription = "Saving" }
            .pointerHoverIcon(PointerIcon.Hand)
            .padding(Space.s2),
        contentAlignment = Alignment.CenterStart,
    ) {
        Box(
            Modifier.offset(x = x)
                .size(16.dp)
                .clip(CircleShape)
                .background(fade(if (on) C.black else C.fg4, Motion.SCRIM))
        )
    }
}

/** "‹ Memory": the way back from a detail. */
@Composable
fun BackLink(text: String, onClick: () -> Unit) {
    Row(
        Modifier.press(onClick = onClick).onAurora(),
        verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.spacedBy(Space.s4),
    ) {
        Icon(I.back, 14.dp, C.fg3)
        Text(text, style = T.bodySm, color = C.fg3)
    }
}

/** A 20-high outlined tag (state, group, service, route); [dashed] for "+ Add". */
@Composable
fun Tag(
    text: String,
    color: Color = C.fg3,
    modifier: Modifier = Modifier,
    border: Color = C.tint4,
    dashed: Boolean = false,
    onClick: (() -> Unit)? = null,
) {
    Row(
        modifier
            .height(20.dp)
            .let { if (dashed) it.dashed(Radius.xl, border) else it.border(1.dp, border, CircleShape) }
            .clip(CircleShape)
            .press(CircleShape, onClick)
            .padding(horizontal = Space.s8),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        Text(text, style = T.meta, color = color, maxLines = 1)
    }
}

/** A state as the boards print it: an 8 px dot with its halo, then the word. */
@Composable
fun StateTag(text: String, dot: Color, color: Color = C.fg3) {
    Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(Space.s6)) {
        Dot(dot, halo = dot.lit)
        Text(text, style = T.meta, color = color, maxLines = 1)
    }
}

/**
 * Empty and error states (board W-90): a ringed icon, a line, a reason and one action, centred in the height it is
 * given.
 */
@Composable
fun Notice(
    icon: Glyph,
    title: String,
    body: String? = null,
    modifier: Modifier = Modifier,
    danger: Boolean = false,
    action: String? = null,
    details: String? = null,
    onAction: () -> Unit = {},
) {
    Column(
        modifier.fillMaxWidth().padding(vertical = Space.s32),
        horizontalAlignment = Alignment.CenterHorizontally,
        verticalArrangement = Arrangement.spacedBy(Space.s8, Alignment.CenterVertically),
    ) {
        Box(Modifier.size(44.dp).border(1.dp, C.tint4, CircleShape), contentAlignment = Alignment.Center) {
            Icon(icon, 18.dp, if (danger) C.dangerFg else C.fg3)
        }
        Text(title, style = T.body.copy(fontWeight = FontWeight.Medium), color = C.fg)
        if (body != null)
            Text(
                body,
                style = T.bodySm,
                color = C.fg4,
                modifier = Modifier.widthIn(max = 280.dp),
                textAlign = TextAlign.Center,
            )
        if (action != null) Btn(action, onAction)
        if (details != null)
            Fold("Technical details") {
                Text(details, style = T.meta, color = C.fg3, modifier = Modifier.widthIn(max = 280.dp))
            }
    }
}

/** A list with nothing in it yet: what it will hold, and the one thing that fills it. */
@Composable
fun EmptyState(icon: Glyph, title: String, text: String? = null, action: Pair<String, () -> Unit>? = null) =
    Notice(icon, title, text, action = action?.first, onAction = { action?.second?.invoke() })

/** A refusal or failure of the last op, in the danger colour; nothing when there is none. */
@Composable
fun ProblemLine(text: String?) {
    val last = remember { arrayOf<String?>(null) } // the words stay while the line folds away
    if (text != null) last[0] = text
    AnimatedVisibility(
        text != null,
        enter = fadeIn(Motion.spec(Motion.SCRIM)) + expandVertically(Motion.spec(Motion.SCRIM)),
        exit = fadeOut(Motion.spec(Motion.HOVER)) + shrinkVertically(Motion.spec(Motion.SCRIM)),
    ) {
        Row(
            Modifier.padding(vertical = Space.s4).semantics { liveRegion = LiveRegionMode.Polite },
            horizontalArrangement = Arrangement.spacedBy(Space.s6),
            verticalAlignment = Alignment.CenterVertically,
        ) {
            Icon(I.warning, 14.dp, C.dangerFg)
            Text(last[0].orEmpty(), style = T.bodySm, color = C.dangerFg)
        }
    }
}

/** A page's scrolling column with the boards' page padding (22 28). */
@Composable
fun PageColumn(modifier: Modifier = Modifier, content: @Composable ColumnScope.() -> Unit) {
    val scroll = rememberScrollState()
    val phone = isPhone() // phone: padding 0 16 16 under a 56 header, gap 12 (board A-12)
    Column(
        modifier
            .fillMaxSize()
            .verticalScroll(scroll)
            .padding(
                PaddingValues(
                    start = if (phone) Space.s16 else Space.s28,
                    end = if (phone) Space.s16 else Space.s28,
                    top = if (phone) 0.dp else Space.s22,
                    bottom = if (phone) Space.s16 else Space.s22,
                )
            ),
        verticalArrangement = Arrangement.spacedBy(if (phone) Space.s12 else Space.s14),
        content = content,
    )
}

/** Widens a child by [by] on each side of its parent's padding (the phone header sits 6 from the edge, the page 16). */
fun Modifier.bleed(by: Dp): Modifier = layout { measurable, constraints ->
    val extra = by.roundToPx() * 2
    val p =
        measurable.measure(
            constraints.copy(minWidth = constraints.minWidth + extra, maxWidth = constraints.maxWidth + extra)
        )
    layout(p.width - extra, p.height) { p.place(-extra / 2, 0) }
}

internal fun Modifier.semanticsLabel(label: String): Modifier = semantics { contentDescription = label }

/** True on the phone (the shell gives a page its menu button there). */
@Composable fun isPhone(): Boolean = LocalMenuButton.current != null

/** A status colour that gets the boards' halo (ok, warn, danger). */
val Color?.lit: Boolean
    get() = this == C.ok || this == C.warn || this == C.danger

/** A side of what is drawn. */
enum class Side {
    Top,
    Bottom,
    Left,
    Right,
}

/** A line [thick] wide just inside a [side], whole at every density; [inset] keeps it off the corners. */
fun DrawScope.edge(side: Side, color: Color, thick: Dp = 1.dp, inset: Dp = 0.dp) {
    val w = thick.toPx()
    val i = inset.toPx()
    when (side) {
        Side.Top -> drawRect(color, Offset(i, 0f), Size(size.width - 2 * i, w))
        Side.Bottom -> drawRect(color, Offset(i, size.height - w), Size(size.width - 2 * i, w))
        Side.Left -> drawRect(color, Offset(0f, i), Size(w, size.height - 2 * i))
        Side.Right -> drawRect(color, Offset(size.width - w, i), Size(w, size.height - 2 * i))
    }
}

/** Puts the words of a text-only button on the left edge of what stands above and below it. */
fun Modifier.flushStart(): Modifier = offset(x = -Space.s14)

/** [flushStart] for the right edge. */
fun Modifier.flushEnd(): Modifier = offset(x = Space.s14)

/**
 * A hairline along the top edge (the boards' `border-top: 1px solid var(--tint-2)` rows); none when [show] is false.
 */
fun Modifier.hairline(show: Boolean = true): Modifier = if (!show) this else drawBehind { edge(Side.Top, C.tint2) }

/** The boards' dashed hairline (New agent card, + Add chip, add tiles). */
fun Modifier.dashed(radius: Dp, color: Color = C.tint4): Modifier = drawBehind {
    val w = 1.dp.toPx()
    drawRoundRect(
        color,
        Offset(w / 2, w / 2),
        Size(size.width - w, size.height - w),
        CornerRadius(radius.toPx()),
        style = Stroke(w, pathEffect = PathEffect.dashPathEffect(floatArrayOf(4.dp.toPx(), 3.dp.toPx()))),
    )
}

/**
 * A tap target without the ripple (the boards have none), with the hand pointer on Windows; nothing when [onClick] is
 * null. The focus ring runs round the words, or along the control's own [shape].
 */
@Composable
fun Modifier.press(shape: Shape? = null, onClick: (() -> Unit)?): Modifier {
    if (onClick == null) return this
    val source = remember { MutableInteractionSource() }
    return (if (shape == null) focusRing(source, RoundedCornerShape(Radius.sm), 3.dp) else focusRing(source, shape))
        .clickable(source, null, onClick = onClick)
        .pointerHoverIcon(PointerIcon.Hand)
}

/** [press] for a row or card that opens something: a faint tint fades in under the pointer. */
@Composable
fun Modifier.pressRow(
    onClick: (() -> Unit)?,
    shape: Shape = RectangleShape,
    source: MutableInteractionSource = remember { MutableInteractionSource() },
): Modifier {
    if (onClick == null) return this
    val hover by source.collectIsHoveredAsState()
    return focusRing(source, shape)
        .clip(shape)
        .background(fade(if (hover) C.tint1 else Color.Transparent))
        .hoverable(source)
        .clickable(source, null, role = Role.Button, onClick = onClick)
        .pointerHoverIcon(PointerIcon.Hand)
}

/** The 12 px ring that turns while Clark waits (board W-61). */
@Composable
fun Spinner(size: Dp = 12.dp, color: Color = C.fg) {
    val turn by rememberInfiniteTransition().calmFloat(0f, 360f, infiniteRepeatable(tween(900, easing = LinearEasing)))
    Canvas(Modifier.size(size).rotate(turn)) {
        val w = 1.5.dp.toPx()
        drawCircle(C.fg5, radius = this.size.minDimension / 2 - w / 2, style = Stroke(w))
        drawArc(
            color,
            -90f,
            90f,
            false,
            topLeft = Offset(w / 2, w / 2),
            size = Size(this.size.width - w, this.size.height - w),
            style = Stroke(w),
        )
    }
}

/** The phone's way back from a sub-screen: the header's menu button becomes Back (boards A-12d, A-13d, A-16m). */
@Composable
fun PhoneBack(onBack: () -> Unit, content: @Composable () -> Unit) {
    CompositionLocalProvider(
        LocalMenuButton provides { IconBtn(I.back, "Back", onBack, size = 44.dp, iconSize = 20.dp, color = C.fg3) },
        content = content,
    )
}

/** A quiet line where a list has nothing yet ("No sessions yet."). */
@Composable
fun Empty(text: String) = Text(text, style = T.bodySm, color = C.fg4, modifier = Modifier.padding(vertical = Space.s8))

/**
 * Removes what the whole page is about; in a row it is [Kind.QuietDanger], and the button that confirms it
 * [Kind.Danger].
 */
@Composable
fun DangerPill(text: String, onClick: () -> Unit, modifier: Modifier = Modifier) =
    Btn(text, onClick, modifier, Kind.DangerOutline)

/**
 * [InfiniteTransition.animateFloat] that holds at [from] while the system asks for reduced motion or the window is out
 * of view ([inView]): spinners, skeletons, waves and pulses keep still then.
 */
@Composable
fun InfiniteTransition.calmFloat(
    from: Float,
    to: Float,
    spec: InfiniteRepeatableSpec<Float>,
): State<Float> =
    if (Motion.reduced.value || !inView()) remember { mutableStateOf(from) } else animateFloat(from, to, spec)

/**
 * The window may be seen: STARTED, so not minimized, not in the background and, on Windows, not wholly behind others
 * (Main.kt).
 */
@Composable
internal fun inView(): Boolean {
    val state by LocalLifecycleOwner.current.lifecycle.currentStateFlow.collectAsState()
    return state.isAtLeast(Lifecycle.State.STARTED)
}

/** A refused sign-in: red words in a red-edged box. */
@Composable
fun ErrorBox(text: String) {
    val box = RoundedCornerShape(Radius.xl)
    Text(
        text,
        style = T.bodySm.copy(fontWeight = FontWeight.Medium),
        color = C.dangerFg,
        modifier =
            Modifier.fillMaxWidth()
                .clip(box)
                .background(C.danger.copy(alpha = 0.07f))
                .border(1.dp, C.danger.copy(alpha = 0.35f), box)
                .padding(horizontal = Space.s14, vertical = Space.s12),
    )
}
