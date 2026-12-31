package com.aston4215.clark.ui

import androidx.compose.foundation.Image
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.hoverable
import androidx.compose.foundation.interaction.MutableInteractionSource
import androidx.compose.foundation.interaction.collectIsHoveredAsState
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.ExperimentalLayoutApi
import androidx.compose.foundation.layout.FlowRow
import androidx.compose.foundation.layout.FlowRowScope
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.BasicTextField
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.draw.rotate
import androidx.compose.ui.focus.onFocusChanged
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.SolidColor
import androidx.compose.ui.input.pointer.PointerIcon
import androidx.compose.ui.input.pointer.pointerHoverIcon
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.role
import androidx.compose.ui.semantics.selected
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.semantics.stateDescription
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.unit.Dp
import androidx.compose.ui.unit.dp
import com.aston4215.clark.ui.res.Res
import com.aston4215.clark.ui.res.logo_dooray
import com.aston4215.clark.ui.res.logo_github
import com.aston4215.clark.ui.res.logo_google
import com.aston4215.clark.ui.res.logo_kakaotalk
import com.aston4215.clark.ui.res.logo_notion
import com.aston4215.clark.ui.res.logo_slack
import org.jetbrains.compose.resources.painterResource

// What the owner picks from instead of typing, and the whole numbers they do type (spec 2026-12-29-guided-ui-design).

/** A labelled part of a form: the label 12 over its control. */
@Composable
internal fun FormPart(
    label: String,
    modifier: Modifier = Modifier,
    help: String? = null,
    content: @Composable () -> Unit,
) =
    Column(modifier, verticalArrangement = Arrangement.spacedBy(Space.s6)) {
        Text(label, style = T.meta, color = C.fg3)
        content()
        if (help != null) Text(help, style = T.meta, color = C.fg4)
    }

/** One of several choices, or a switch among many: a pill, outlined and lit while it is chosen. */
@Composable
internal fun ChoiceChip(
    label: String,
    on: Boolean,
    icon: Glyph? = null,
    several: Boolean = false,
    enabled: Boolean = true,
    onClick: () -> Unit,
) {
    val source = remember { MutableInteractionSource() }
    val hover by source.collectIsHoveredAsState()
    Row(
        Modifier.touchTarget()
            .height(controlHeight())
            .focusRing(source, CircleShape)
            .background(fade(if (on) C.tint4 else if (hover) C.tint2 else C.glassBase), CircleShape)
            .border(1.dp, fade(if (on) C.fg3 else C.tint3), CircleShape)
            .hoverable(source)
            .clickable(source, null, enabled = enabled, onClick = onClick)
            .pointerHoverIcon(PointerIcon.Hand)
            .semantics {
                selected = on
                role = if (several) Role.Checkbox else Role.RadioButton
            }
            .padding(horizontal = Space.s14),
        verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.spacedBy(Space.s6),
    ) {
        if (icon != null) Icon(icon, 14.dp, if (on) C.fg else C.fg3)
        Text(label, style = rowText(), color = if (!enabled) C.fg4 else if (on) C.fg else C.fg2, maxLines = 1)
    }
}

/** Pills that wrap, 8 apart both ways. On the phone their 48 touch height already parts the lines of a 40 pill by 8. */
@OptIn(ExperimentalLayoutApi::class)
@Composable
internal fun ChipFlow(modifier: Modifier = Modifier, content: @Composable FlowRowScope.() -> Unit) =
    FlowRow(
        modifier,
        horizontalArrangement = Arrangement.spacedBy(Space.s8),
        verticalArrangement = Arrangement.spacedBy(if (isPhone()) 0.dp else Space.s8),
        itemVerticalAlignment = Alignment.CenterVertically,
        content = content,
    )

/** The one chosen of a few, as pills that wrap. */
@Composable
internal fun <X> ChoiceChips(
    options: List<Pair<X, String>>,
    chosen: X?,
    modifier: Modifier = Modifier,
    onPick: (X) -> Unit,
) =
    ChipFlow(modifier) {
        for ((key, label) in options) ChoiceChip(label, key == chosen) { onPick(key) }
    }

/** Any number of a few, as pills that wrap. */
@Composable
internal fun <X> ChoiceSet(
    options: List<Pair<X, String>>,
    chosen: Set<X>,
    modifier: Modifier = Modifier,
    onChange: (Set<X>) -> Unit,
) =
    ChipFlow(modifier) {
        for ((key, label) in options) ChoiceChip(label, key in chosen, several = true) {
            onChange(if (key in chosen) chosen - key else chosen + key)
        }
    }

/**
 * A choice with a line that explains it: a hairline card, its outline stronger while it is chosen. [lead] stands before
 * the words (an icon, a logo), [tail] after them; both are centred on the card.
 */
@Composable
internal fun ChoiceCard(
    title: String,
    sub: String?,
    on: Boolean,
    modifier: Modifier = Modifier,
    enabled: Boolean = true,
    lead: (@Composable () -> Unit)? = null,
    tail: (@Composable () -> Unit)? = null,
    onClick: () -> Unit,
) {
    val source = remember { MutableInteractionSource() }
    val hover by source.collectIsHoveredAsState()
    val shape = RoundedCornerShape(Radius.xl)
    Row(
        modifier
            .fillMaxWidth()
            .heightIn(min = 52.dp)
            .focusRing(source, shape)
            .clip(shape)
            .background(fade(if (on) C.tint3 else if (hover) C.tint2 else Color.Transparent))
            .border(1.dp, fade(if (on) C.fg3 else C.tint3), shape)
            .hoverable(source)
            .clickable(source, null, enabled = enabled, onClick = onClick)
            .pointerHoverIcon(PointerIcon.Hand)
            .semantics {
                selected = on
                role = Role.RadioButton
            }
            .padding(horizontal = Space.s14, vertical = Space.s10),
        verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.spacedBy(Space.s12),
    ) {
        lead?.invoke()
        Column(Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(1.dp)) {
            Text(title, style = rowText(), color = if (enabled) C.fg else C.fg4)
            if (sub != null) Text(sub, style = T.meta, color = if (enabled) C.fg3 else C.fg4)
        }
        tail?.invoke()
    }
}

/** Digits only, at most [digits] of them: what a whole-number field keeps of what was typed or pasted. */
internal fun wholeDigits(text: String, digits: Int): String = text.filter { it in '0'..'9' }.take(digits)

/**
 * A whole number the owner types, centred in its box, the [unit] beside it. The caller owns [value], so an empty or a
 * wrong number stays as typed; [ok] false outlines it in red.
 */
@Composable
internal fun WholeField(
    label: String,
    value: String,
    onChange: (String) -> Unit,
    modifier: Modifier = Modifier,
    unit: String? = null,
    digits: Int = 4,
    width: Dp = 64.dp,
    ok: Boolean = true,
    onLeave: () -> Unit = {},
) {
    val source = remember { MutableInteractionSource() }
    var entered by remember { mutableStateOf(false) }
    Row(
        modifier,
        verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.spacedBy(Space.s8),
    ) {
        BasicTextField(
            value,
            { onChange(wholeDigits(it, digits)) },
            singleLine = true,
            textStyle = rowText().num.copy(color = C.fg, textAlign = TextAlign.Center),
            cursorBrush = SolidColor(C.fg),
            interactionSource = source,
            keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Number),
            modifier =
                Modifier.width(width)
                    .height(fieldHeight())
                    .onFocusChanged {
                        if (entered && !it.isFocused) onLeave() // the first event says "not focused": no leaving
                        entered = it.isFocused
                    }
                    .semantics { contentDescription = label },
            decorationBox = { inner ->
                Box(
                    Modifier.fieldFrame(source)
                        .then(if (ok) Modifier else Modifier.border(1.dp, C.danger, FIELD))
                        .padding(horizontal = Space.s8),
                    contentAlignment = Alignment.Center,
                ) {
                    inner()
                }
            },
        )
        if (unit != null) Text(unit, style = rowText(), color = C.fg3)
    }
}

/** How many seconds each unit of a typed length has. */
internal enum class TimeUnit(val label: String, val seconds: Int) {
    Seconds("seconds", 1),
    Minutes("minutes", 60),
    Hours("hours", 3600),
    Days("days", 86400),
}

/** [seconds] as the largest of [units] that says it in a whole number: 5400 is 90 minutes, 7200 is 2 hours. */
internal fun spanOf(seconds: Int, units: List<TimeUnit>): Pair<Int, TimeUnit> =
    units
        .sortedByDescending { it.seconds }
        .firstOrNull { seconds >= it.seconds && seconds % it.seconds == 0 }
        ?.let {
            seconds / it.seconds to it
        } ?: units.minBy { it.seconds }.let { seconds / it.seconds to it }

/**
 * A length of time: a typed whole number and its unit, one of [units]. [onChange] gets the seconds, null while there is
 * no number, or one outside [range].
 */
@Composable
internal fun SpanField(
    label: String,
    seconds: Int?,
    units: List<TimeUnit>,
    range: IntRange,
    modifier: Modifier = Modifier,
    onChange: (Int?) -> Unit,
) {
    val start = remember { seconds?.let { spanOf(it, units) } }
    var text by remember { mutableStateOf(start?.first?.toString().orEmpty()) }
    var unit by remember { mutableStateOf(start?.second ?: units.first()) }
    fun value(t: String, u: TimeUnit) =
        t.toLongOrNull()?.times(u.seconds)?.takeIf { it in range.first..range.last }?.toInt()
    Row(
        modifier,
        verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.spacedBy(Space.s8),
    ) {
        WholeField(
            label,
            text,
            {
                text = it
                onChange(value(it, unit))
            },
            digits = 5,
            ok = value(text, unit) != null,
        )
        if (units.size == 1) Text(unit.label, style = rowText(), color = C.fg3)
        else if (units.size > 3 && isPhone()) // four pills are wider than a phone's dialog
            SelectField(
                unit.name,
                units.map { it.name to it.label },
                {
                    unit = TimeUnit.valueOf(it)
                    onChange(value(text, unit))
                },
                Modifier.width(wideControl()),
            )
        else
            Segmented(
                // the phone has no room for two whole words beside the number
                units.map { if (isPhone() && units.all { u -> u.seconds < 3600 }) it.label.take(3) else it.label },
                units.indexOf(unit),
                {
                    unit = units[it]
                    onChange(value(text, unit))
                },
            )
    }
}

/** "HH:mm" as its two numbers, or null. */
internal fun clockParts(text: String?): Pair<Int, Int>? {
    val m = Regex("""(\d{1,2}):(\d{2})""").matchEntire(text.orEmpty()) ?: return null
    val (h, min) = m.destructured
    return (h.toInt() to min.toInt()).takeIf { it.first <= 23 && it.second <= 59 }
}

/** A time of day on the 24-hour clock, hour and minute typed as whole numbers; [onChange] gets "HH:mm" or null. */
@Composable
internal fun ClockField(label: String, time: String?, modifier: Modifier = Modifier, onChange: (String?) -> Unit) {
    var hour by remember { mutableStateOf(clockParts(time)?.first?.toString()?.padStart(2, '0').orEmpty()) }
    var minute by remember { mutableStateOf(clockParts(time)?.second?.toString()?.padStart(2, '0').orEmpty()) }
    fun told() {
        val h = hour.toIntOrNull()?.takeIf { it <= 23 }
        val m = minute.toIntOrNull()?.takeIf { it <= 59 }
        onChange(if (h == null || m == null) null else "${"$h".padStart(2, '0')}:${"$m".padStart(2, '0')}")
    }
    Row(
        modifier,
        verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.spacedBy(Space.s6),
    ) {
        WholeField(
            "$label, hour",
            hour,
            {
                hour = it
                told()
            },
            digits = 2,
            width = 48.dp,
            ok = (hour.toIntOrNull() ?: 24) <= 23,
            onLeave = { if (hour.isNotEmpty()) hour = hour.padStart(2, '0') },
        )
        Text(":", style = rowText(), color = C.fg3)
        WholeField(
            "$label, minute",
            minute,
            {
                minute = it
                told()
            },
            digits = 2,
            width = 48.dp,
            ok = (minute.toIntOrNull() ?: 60) <= 59,
            onLeave = { if (minute.isNotEmpty()) minute = minute.padStart(2, '0') },
        )
    }
}

/** What most owners never open: a line that unfolds. */
@Composable
internal fun Fold(title: String, open: Boolean = false, content: @Composable () -> Unit) {
    var shown by remember { mutableStateOf(open) }
    val source = remember { MutableInteractionSource() }
    Column(verticalArrangement = Arrangement.spacedBy(Space.s10)) {
        Row(
            Modifier.touchTarget()
                .focusRing(source, FIELD)
                .clickable(source, null, role = Role.Button) { shown = !shown }
                .pointerHoverIcon(PointerIcon.Hand)
                .semantics { stateDescription = if (shown) "Expanded" else "Collapsed" }
                .padding(vertical = Space.s4),
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(Space.s6),
        ) {
            Icon(I.chevronRight, 12.dp, C.fg4, Modifier.rotate(if (shown) 90f else 0f))
            Text(title, style = T.meta, color = C.fg3)
        }
        if (shown) content()
    }
}

/** The services with a logo of their own. */
internal enum class Brand {
    Google,
    Notion,
    GitHub,
    Slack,
    Dooray,
    KakaoTalk,
}

/** A service's own logo, in its own colours. */
@Composable
internal fun BrandMark(brand: Brand, size: Dp = 20.dp, modifier: Modifier = Modifier) =
    Image(
        painterResource(
            when (brand) {
                Brand.Google -> Res.drawable.logo_google
                Brand.Notion -> Res.drawable.logo_notion
                Brand.GitHub -> Res.drawable.logo_github
                Brand.Slack -> Res.drawable.logo_slack
                Brand.Dooray -> Res.drawable.logo_dooray
                Brand.KakaoTalk -> Res.drawable.logo_kakaotalk
            }
        ),
        null, // its name stands beside it
        modifier.size(size),
    )
