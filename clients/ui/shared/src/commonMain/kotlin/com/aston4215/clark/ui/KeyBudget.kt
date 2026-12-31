package com.aston4215.clark.ui

import androidx.compose.foundation.Canvas
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.BoxWithConstraints
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.layout.wrapContentHeight
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.geometry.CornerRadius
import androidx.compose.ui.geometry.Size
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.ui.semantics.clearAndSetSemantics
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.text.rememberTextMeasurer
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.unit.Dp
import androidx.compose.ui.unit.dp
import kotlin.math.roundToLong
import kotlinx.serialization.json.JsonObject

// What a key used of its 5 hours, week and month (boards KeysBudget*, D-FY).

internal enum class Span(val id: String, val long: String, val short: String, val every: String) {
    FiveHours("five_hour", "5 hours", "5h", "every 5 hours"),
    Week("week", "Week", "Week", "every 7 days"),
    Month("month", "Month", "Month", "every month"),
}

internal fun JsonObject.span(s: Span): JsonObject? = obj("usage")?.rows("spans")?.firstOrNull { it.str("span") == s.id }

/** A subscription: its limits are the provider's, not the owner's. */
internal fun JsonObject.subscription(): Boolean = str("kind") == "token"

private fun JsonObject.tracked(): Boolean = subscription() || Span.entries.any { span(it)?.num("percent") != null }

internal fun percentWord(p: Double?): String = p?.let { "${it.toLong()}%" } ?: "—"

internal fun usageColor(p: Double?, text: Boolean): Color =
    when {
        p == null -> C.fg3
        p >= 100 -> if (text) C.dangerFg else C.danger
        p >= 80 -> C.warn
        else -> C.fg
    }

/** "$1,234.50", "72,400" characters, "1.5" hours. */
internal fun amount(v: Double, unit: String?): String {
    fun grouped(n: Long) = n.toString().reversed().chunked(3).joinToString(",").reversed()
    if (unit == "characters") return grouped(v.roundToLong())
    val hundredths = (v * 100).roundToLong()
    val text = "${grouped(hundredths / 100)}.${(hundredths % 100).toString().padStart(2, '0')}"
    return if (unit == "usd") "$" + text else text.trimEnd('0').trimEnd('.')
}

/** The models Clark knows no price for, as both a key and Home name them (D-FY); null when there are none. */
internal fun unpricedWord(o: JsonObject): String? =
    strings(o, "unpriced")
        .takeIf { it.isNotEmpty() }
        ?.let { "No known price for ${it.joinToString(", ")}: its use is not in these numbers." }

internal fun refreshWord(k: JsonObject, s: Span): String {
    val at = k.span(s)?.str("refresh_at")
    return when {
        at != null && k.subscription() && k.span(s)?.num("percent") == null -> "Refreshed ${atWhen(at)}, not read since"
        at != null -> "Refreshes ${atWhen(at)}"
        !k.subscription() -> ""
        k.obj("usage")?.str("read_at") == null -> "Not read yet"
        else -> "No limit on this plan"
    }
}

/** "$4.10 of $5.00"; nothing for a subscription, whose provider tells only the percentage. */
private fun usedWord(k: JsonObject, s: Span): String {
    if (k.subscription()) return ""
    val unit = k.obj("usage")?.str("unit")
    val w = k.span(s)
    val of = w?.num("amount") ?: return "No budget"
    return "${amount(w.num("used") ?: 0.0, unit)} of ${amount(of, unit)}" + if (unit == "usd") "" else " $unit"
}

@Composable
private fun Meter(percent: Double?, high: Int, modifier: Modifier = Modifier) =
    Canvas(modifier.height(high.dp)) {
        val round = CornerRadius(size.height / 2)
        drawRoundRect(C.track, cornerRadius = round)
        if (percent != null && percent > 0)
            drawRoundRect(
                usageColor(percent, false),
                size =
                    Size(
                        (size.width * (percent.coerceAtMost(100.0) / 100).toFloat()).coerceAtLeast(size.height),
                        size.height,
                    ),
                cornerRadius = round,
            )
    }

/** The three small meters of a key's row. */
@Composable
internal fun KeyMeters(k: JsonObject, modifier: Modifier = Modifier) {
    if (!k.tracked()) return Text("No budget set", modifier, style = T.meta, color = C.fg3)
    BoxWithConstraints(modifier) {
        val tight = maxWidth < 244.dp // "Month 104%" does not fit a third of it: the number goes under the word
        Row(horizontalArrangement = Arrangement.spacedBy(Space.s14)) {
            for (s in Span.entries) {
                val p = k.span(s)?.num("percent")
                Column(
                    Modifier.weight(1f).clearAndSetSemantics {
                        contentDescription = "${s.long}: " + if (p == null) "not known" else "${percentWord(p)} used"
                    },
                    verticalArrangement = Arrangement.spacedBy(Space.s4),
                ) {
                    val words =
                        @Composable {
                            Text(s.short, style = T.meta, color = C.fg3)
                            Text(percentWord(p), style = T.meta.num, color = usageColor(p, true))
                        }
                    if (tight) Column { words() }
                    else Row(Modifier.fillMaxWidth(), Arrangement.SpaceBetween) { words() }
                    Meter(p, 4, Modifier.fillMaxWidth())
                }
            }
        }
    }
}

/** Under an open key: its use, and for an API key the form that sets its budgets. */
@Composable
internal fun KeyUsage(ops: OpRunner, k: JsonObject) {
    var editing by remember { mutableStateOf(false) }
    if (editing) BudgetForm(ops, k) { editing = false }
    else {
        val sub = k.subscription()
        val tracked = k.tracked()
        val read = k.obj("usage")?.str("read_at")
        var checking by remember { mutableStateOf(false) } // ops.busy is the whole page's: Remove is no check
        Row(Modifier.fillMaxWidth(), Arrangement.spacedBy(Space.s10), Alignment.CenterVertically) {
            Text(if (sub) "Usage" else "Budget", style = T.label, color = C.fg)
            Text(
                if (!sub) {
                    if (tracked) "Counted by Clark" else "Not set"
                } else providerName(k.str("provider")) + (read?.let { ", ${ago(it)}" } ?: ""),
                style = T.meta,
                color = C.fg3,
                modifier = Modifier.weight(1f),
            )
            if (sub)
                Btn(
                    if (checking) "Checking…" else "Check now",
                    {
                        checking = true
                        ops.run(
                                "key.usage",
                                args("provider" to k.str("provider"), "label" to k.str("label")),
                                toast = "Usage is up to date",
                            )
                            .invokeOnCompletion { checking = false }
                    },
                    icon = I.retry,
                    enabled = !ops.busy,
                )
            else Btn(if (tracked) "Edit" else "Set budget", { editing = true })
        }
        if (tracked) SpanLines(k)
        unpricedWord(k.obj("usage") ?: EMPTY)?.let { Text(it, style = T.meta, color = C.warn) }
    }
}

/** The width of the longest of [words] in a line of the details. */
@Composable
private fun widest(words: List<String>): Dp {
    val measurer = rememberTextMeasurer()
    return with(LocalDensity.current) {
        words.maxOf { measurer.measure(it, T.bodySm.num, maxLines = 1).size.width }.toDp()
    }
}

/**
 * The three spans of an open key. A column is as wide as its longest text: nothing is cut, and the lines stay aligned.
 */
@Composable
private fun SpanLines(k: JsonObject) {
    val used = widest(Span.entries.map { usedWord(k, it) })
    val refresh = widest(Span.entries.map { refreshWord(k, it) })
    Column(verticalArrangement = Arrangement.spacedBy(if (stacked()) Space.s16 else 0.dp)) {
        for (s in Span.entries) SpanLine(k, s, used, refresh)
    }
}

@Composable
private fun SpanLine(k: JsonObject, s: Span, usedWide: Dp, refreshWide: Dp) {
    val p = k.span(s)?.num("percent")
    val used = usedWord(k, s)
    if (stacked())
        Column(verticalArrangement = Arrangement.spacedBy(Space.s8)) {
            Row(Modifier.fillMaxWidth(), Arrangement.SpaceBetween) {
                Text(s.long, style = rowText(), color = C.fg)
                Text(percentWord(p), style = rowText().num, color = usageColor(p, true))
            }
            Meter(p, 6, Modifier.fillMaxWidth())
            Row(Modifier.fillMaxWidth(), Arrangement.spacedBy(Space.s12)) {
                Text(used, style = T.meta.num, color = C.fg3, modifier = Modifier.weight(1f))
                Text(refreshWord(k, s), style = T.meta.num, color = C.fg3)
            }
        }
    else
        Row(
            Modifier.fillMaxWidth().heightIn(min = 28.dp),
            Arrangement.spacedBy(Space.s12),
            Alignment.CenterVertically,
        ) {
            Text(s.long, style = T.bodySm, color = C.fg, modifier = Modifier.width(56.dp))
            Meter(p, 6, Modifier.weight(1f))
            Text(
                percentWord(p),
                style = T.bodySm.num,
                color = usageColor(p, true),
                textAlign = TextAlign.End,
                modifier = Modifier.width(40.dp),
            )
            if (used.isNotEmpty())
                Text(used, style = T.bodySm.num, color = C.fg3, maxLines = 1, modifier = Modifier.width(usedWide))
            Text(
                refreshWord(k, s),
                style = T.bodySm.num,
                color = C.fg3,
                maxLines = 1,
                modifier = Modifier.padding(start = Space.s12).width(refreshWide),
            )
        }
}

// --- the form

private val GROUPED = Regex("""[1-9]\d{0,2}(,\d{3})+(\.\d*)?""") // "1,234.50"; "5,5" is no number

/** A positive [v] in plain digits, no exponent and no grouping: the digits of `toString`, which read back as [v]. */
private fun plain(v: Double): String {
    val s = v.toString() // "5.0", "1.000000055E7", "1.0E-4"
    val mantissa = s.substringBefore('E')
    val digits = mantissa.replace(".", "")
    val point = mantissa.indexOf('.') + s.substringAfter('E', "0").toInt()
    val whole = if (point <= 0) "0" else digits.take(point).padEnd(point, '0')
    val part = (if (point <= 0) "0".repeat(-point) + digits else digits.drop(point)).trimEnd('0')
    return if (part.isEmpty()) whole else "$whole.$part"
}

/** One span of the form as typed. An empty amount means not tracked. */
internal data class BudgetDraft(val amount: String = "", val date: String = "", val time: String = "") {
    val empty: Boolean
        get() = amount.isBlank()

    val number: Double?
        get() =
            amount
                .trim()
                .let { if (GROUPED.matches(it)) it.replace(",", "") else it }
                .toDoubleOrNull()
                ?.takeIf { it > 0 && it.isFinite() }

    val at: String?
        get() = isoAt(date.trim(), time.trim())

    val ok: Boolean
        get() = empty || number != null && at != null
}

internal fun draft(w: JsonObject?): BudgetDraft {
    val of = w?.num("amount") ?: return BudgetDraft()
    val at = w.str("refresh_at").orEmpty()
    return BudgetDraft(plain(of), isoDay(at), clockTime(at))
}

/** `key.budget`'s arguments: the spans left empty are left out, which clears them. */
internal fun budgetArgs(k: JsonObject, drafts: List<BudgetDraft>): JsonObject =
    args(
        "provider" to k.str("provider"),
        "label" to k.str("label"),
        *Span.entries
            .zip(drafts)
            .filter { (_, d) -> !d.empty }
            .map { (s, d) -> s.id to args("amount" to d.number, "refresh_at" to d.at) }
            .toTypedArray(),
    )

@Composable
private fun BudgetForm(ops: OpRunner, k: JsonObject, close: () -> Unit) {
    var drafts by remember {
        mutableStateOf(Span.entries.map { draft(k.span(it)) })
    } // a snapshot never replaces what is typed
    val stacked = stacked()
    val unit = k.obj("usage")?.str("unit")
    val wide = if (unit == "usd") 132.dp else 168.dp // "100000 characters"
    val ready = drafts.all { it.ok } && !ops.busy
    val save = { if (ready) ops.run("key.budget", budgetArgs(k, drafts), toast = "Saved") { close() } }
    fun put(i: Int, d: BudgetDraft) {
        drafts = drafts.mapIndexed { j, old -> if (j == i) d else old }
    }
    val amountField: @Composable (Int, Modifier) -> Unit = { i, m ->
        LineField(
            "${Span.entries[i].long} budget",
            drafts[i].amount,
            { put(i, drafts[i].copy(amount = it)) },
            m,
            unit = unit.takeIf { it != "usd" },
            lead = "$".takeIf { unit == "usd" },
            onEnter = { save() },
        )
    }
    val dateField: @Composable (Int, Modifier) -> Unit = { i, m ->
        LineField(
            "${Span.entries[i].long}, next refresh date",
            drafts[i].date,
            { put(i, drafts[i].copy(date = it)) },
            m,
            icon = I.calendar,
            placeholder = "YYYY-MM-DD",
            onEnter = { save() },
        )
    }
    val timeField: @Composable (Int, Modifier) -> Unit = { i, m ->
        LineField(
            "${Span.entries[i].long}, next refresh time",
            drafts[i].time,
            { put(i, drafts[i].copy(time = it)) },
            m,
            icon = I.clock,
            placeholder = "HH:MM",
            onEnter = { save() },
        )
    }
    Text("Edit budget", style = T.label, color = C.fg, modifier = Modifier.heightIn(min = 30.dp).wrapContentHeight())
    if (stacked)
        Text(
            "Budget, then the date and time of the next refresh. Leave a budget empty to not track it.",
            style = T.meta,
            color = C.fg3,
        )
    else
        Row(horizontalArrangement = Arrangement.spacedBy(Space.s10)) {
            Spacer(Modifier.width(56.dp))
            Text("Amount", style = T.meta, color = C.fg3, modifier = Modifier.width(wide))
            Text("Next refresh", style = T.meta, color = C.fg3, modifier = Modifier.width(230.dp))
            Text("Then", style = T.meta, color = C.fg3)
        }
    Column(verticalArrangement = Arrangement.spacedBy(if (stacked) Space.s18 else Space.s8)) {
        for ((i, s) in Span.entries.withIndex()) {
            if (stacked)
                Column(verticalArrangement = Arrangement.spacedBy(Space.s8)) {
                    Row(Modifier.fillMaxWidth(), Arrangement.SpaceBetween, Alignment.CenterVertically) {
                        Text(s.long, style = rowText(), color = C.fg)
                        Text(s.every, style = T.meta, color = C.fg3)
                    }
                    amountField(i, Modifier.fillMaxWidth())
                    Row(horizontalArrangement = Arrangement.spacedBy(Space.s8)) {
                        dateField(i, Modifier.weight(1.25f))
                        timeField(i, Modifier.weight(1f))
                    }
                }
            else
                Row(
                    horizontalArrangement = Arrangement.spacedBy(Space.s10),
                    verticalAlignment = Alignment.CenterVertically,
                ) {
                    Text(s.long, style = T.bodySm, color = C.fg, modifier = Modifier.width(56.dp))
                    amountField(i, Modifier.width(wide))
                    dateField(i, Modifier.width(132.dp))
                    timeField(i, Modifier.width(88.dp))
                    Text(s.every, style = T.meta, color = C.fg3)
                }
        }
    }
    if (!stacked) Text("Leave a budget empty to not track it.", style = T.meta, color = C.fg3)
    Row(Modifier.fillMaxWidth(), Arrangement.spacedBy(Space.s8, Alignment.End)) {
        Btn("Cancel", close)
        Btn("Save", { save() }, kind = Kind.Primary, enabled = ready)
    }
}
