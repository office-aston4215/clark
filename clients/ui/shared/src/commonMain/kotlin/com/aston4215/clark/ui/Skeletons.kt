package com.aston4215.clark.ui

import androidx.compose.foundation.border
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.ColumnScope
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxHeight
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.runtime.Composable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.RectangleShape
import androidx.compose.ui.unit.Dp
import androidx.compose.ui.unit.dp

// The loading state of each page but Home: the real page's cards, rows and gaps, with bars where its data will be.
// A page that changes its layout changes here too; SkeletonShotTest draws them all.

// ---- pieces: the shapes of Section, ListRow, Fact, Btn and a field

private val WIDTHS = listOf(132.dp, 104.dp, 148.dp, 92.dp, 120.dp, 110.dp)

@Composable
internal fun Bones.Panel(
    title: Dp,
    modifier: Modifier = Modifier,
    meta: Dp? = null,
    big: Boolean = false,
    fill: Boolean = false,
    content: @Composable ColumnScope.() -> Unit,
) {
    val phone = isPhone()
    Glass(modifier, padding = if (phone) PaddingValues(Space.s16, Space.s14) else PaddingValues(Space.s18, Space.s16)) {
        Row(Modifier.fillMaxWidth(), Arrangement.SpaceBetween) {
            Line(title, 16.dp)
            if (meta != null) Line(meta, 16.dp)
        }
        Column(
            (if (fill) Modifier.weight(1f) else Modifier)
                .fillMaxWidth()
                .padding(top = if (phone) Space.s4 else if (big) Space.s12 else Space.s8),
            content = content,
        )
    }
}

/** [n] ListRows: the dot, a title over its line, then the trailing words or a button. */
@Composable
internal fun Bones.Rows(
    n: Int,
    minHeight: Dp,
    dot: Boolean = false,
    sub: Boolean = true,
    trail: Dp? = 52.dp,
    pill: Dp? = null,
) {
    val phone = isPhone()
    repeat(n) { i ->
        Row(
            Modifier.fillMaxWidth().hairline(i > 0).heightIn(min = minHeight).padding(vertical = Space.s6),
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(if (phone) Space.s12 else Space.s10),
        ) {
            if (dot) Block(Modifier.size(8.dp))
            Column(Modifier.weight(1f)) {
                Line(WIDTHS[i % WIDTHS.size], 16.dp)
                if (sub) Line(WIDTHS[(i + 2) % WIDTHS.size] * 0.8f, if (phone) 16.dp else 15.dp)
            }
            if (trail != null) Line(trail)
            if (pill != null) Pill(pill)
        }
    }
}

@Composable
internal fun Bones.FactLines(n: Int) =
    Column(verticalArrangement = Arrangement.spacedBy(Space.s4)) {
        repeat(n) { i ->
            Row(Modifier.fillMaxWidth(), Arrangement.SpaceBetween) {
                Line(WIDTHS[i % WIDTHS.size] * 0.5f)
                Line(WIDTHS[(i + 3) % WIDTHS.size] * 0.7f)
            }
        }
    }

@Composable
internal fun Bones.Pill(width: Dp, height: Dp = 30.dp) =
    Block(
        (if (isPhone() && height >= 28.dp) Modifier.padding(vertical = (44.dp - height) / 2) else Modifier).size(
            width,
            height,
        )
    ) // a phone button's touch height

/** The outline of an inner card, still: a filled block that large would outshine the words. */
@Composable
private fun Frame(modifier: Modifier, content: @Composable ColumnScope.() -> Unit = {}) =
    Column(modifier.border(1.dp, C.tint3, RoundedCornerShape(Radius.xl)), content = content)

// ---- Agents

/** The orbs' names under their places: Clark's and the first six. */
@Composable
internal fun Bones.AgentOrbs() = OrbField { unit ->
    for ((x, y, r) in
        listOf(Triple(CENTRE.x, CENTRE.y, 100f)) +
            INNER.map { (x, y) -> Triple(x.toFloat(), y.toFloat(), 50f) }) Column(
        Modifier.anchored(unit * x - 26.dp, unit * (y + r) + 20.dp)
    ) {
        Line(52.dp, 16.dp)
        Line(38.dp)
    }
}

@Composable
internal fun Bones.AgentModel() =
    Column(Modifier.fillMaxSize(), verticalArrangement = Arrangement.spacedBy(Space.s12)) {
        Panel(80.dp, Modifier.fillMaxWidth(), meta = 180.dp) { Line(150.dp, 18.dp) }
        repeat(2) {
            Row(Modifier.weight(1f), horizontalArrangement = Arrangement.spacedBy(Space.s12)) {
                repeat(2) { Panel(70.dp, Modifier.weight(1f).fillMaxHeight(), meta = 60.dp) { Rows(3, 42.dp) } }
            }
        }
    }

/** Windows: the triggers with their buttons, then the nine kinds to add in three columns. */
@Composable
internal fun Bones.AgentTriggers() =
    Column(verticalArrangement = Arrangement.spacedBy(Space.s12)) {
        Panel(54.dp, meta = 72.dp) { Rows(3, 85.dp, trail = 92.dp) }
        Panel(92.dp) {
            repeat(3) {
                Row(Modifier.padding(bottom = Space.s8), horizontalArrangement = Arrangement.spacedBy(Space.s8)) {
                    repeat(3) {
                        Frame(Modifier.weight(1f).height(50.dp)) {
                            Column(Modifier.padding(horizontal = Space.s12, vertical = Space.s8)) {
                                Line(76.dp, 18.dp)
                                Line(98.dp)
                            }
                        }
                    }
                }
            }
        }
    }

@Composable
internal fun Bones.AgentPhoneList() =
    Column(verticalArrangement = Arrangement.spacedBy(Space.s12)) {
        for (n in listOf(4, 3)) Panel(40.dp, meta = 8.dp) { Rows(n, 52.dp, dot = true) }
        Pill(114.dp, 40.dp)
    }

@Composable
internal fun Bones.AgentSettings() =
    Row(Modifier.fillMaxSize(), horizontalArrangement = Arrangement.spacedBy(Space.s12)) {
        Column(Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(Space.s12)) {
            Panel(74.dp, Modifier.fillMaxWidth(), meta = 88.dp) {
                Frame(Modifier.fillMaxWidth().height(190.dp)) {
                    Column(Modifier.padding(horizontal = Space.s12, vertical = Space.s10)) {
                        for (w in listOf(300.dp, 212.dp, 180.dp)) Line(w, 19.dp)
                    }
                }
                Row(Modifier.fillMaxWidth().padding(top = Space.s12), Arrangement.spacedBy(Space.s8, Alignment.End)) {
                    Pill(68.dp, 30.dp)
                    Pill(62.dp, 30.dp)
                }
            }
            Panel(130.dp, Modifier.fillMaxWidth()) { Rows(3, 44.dp) }
        }
        Panel(80.dp, Modifier.weight(1f), meta = 116.dp) { Rows(10, 44.dp) }
    }

@Composable
internal fun Bones.AgentTasks() =
    if (isPhone()) {
        Panel(36.dp, meta = 42.dp) { Rows(6, 48.dp, dot = true, trail = 34.dp) }
        Panel(42.dp, meta = 54.dp) { Rows(2, 48.dp, dot = true, trail = 34.dp) }
    } else
        Row(Modifier.fillMaxSize(), horizontalArrangement = Arrangement.spacedBy(Space.s12)) {
            Panel(36.dp, Modifier.width(300.dp).fillMaxHeight(), meta = 42.dp) {
                Rows(6, 46.dp, dot = true, trail = null)
            }
            Panel(200.dp, Modifier.weight(1f).fillMaxHeight()) { TranscriptLines() }
        }

@Composable internal fun Bones.AgentSessions() = Panel(56.dp, meta = 22.dp) { Rows(5, 48.dp, dot = true, trail = null) }

/** What was said, then a tool call's box, as a transcript reads. */
@Composable
internal fun Bones.TranscriptLines() =
    Column(verticalArrangement = Arrangement.spacedBy(Space.s10)) {
        repeat(2) {
            Column {
                Line(34.dp)
                Line(300.dp, 18.dp)
            }
            repeat(2 - it) {
                Frame(Modifier.fillMaxWidth()) {
                    Column(Modifier.padding(horizontal = Space.s10, vertical = Space.s8)) {
                        Line(170.dp, 17.dp)
                        Line(120.dp, 17.dp)
                    }
                }
            }
        }
    }

@Composable
internal fun Bones.AgentUsage() =
    Column(Modifier.fillMaxWidth(), verticalArrangement = Arrangement.spacedBy(Space.s12)) {
        Panel(40.dp, Modifier.fillMaxWidth(), meta = 130.dp) {
            Line(90.dp, 30.dp)
            Row(Modifier.fillMaxWidth().padding(top = Space.s28).height(116.dp), verticalAlignment = Alignment.Bottom) {
                repeat(30) { i ->
                    Box(Modifier.weight(1f)) {
                        val h = (24 + (i * i * 31 + i * 17) % 92).dp
                        Block(Modifier.width(if (isPhone()) 6.dp else 12.dp).height(h), RectangleShape)
                    }
                }
            }
            Row(Modifier.fillMaxWidth().padding(top = Space.s6), Arrangement.SpaceBetween) { repeat(2) { Line(36.dp) } }
            FactLines(3)
        }
        Panel(80.dp, Modifier.fillMaxWidth(), meta = 42.dp) { Rows(3, 46.dp) }
    }

// ---- Devices

/** The stage's three devices over the panel with its three columns; [scale] as on the page. */
@Composable
internal fun Bones.DevicesPage(scale: Float) {
    fun at(n: Int) = (n * scale).dp
    @Composable fun Screen(w: Dp, h: Dp, r: Dp) = Box(Modifier.size(w, h).border(1.dp, C.tint3, RoundedCornerShape(r)))
    if (isPhone()) {
        Row(verticalAlignment = Alignment.Bottom, horizontalArrangement = Arrangement.spacedBy(Space.s12)) {
            Screen(160.dp, 110.dp, 8.dp)
            Screen(56.dp, 110.dp, 12.dp)
            Screen(112.dp, 74.dp, 6.dp)
        }
        Column(Modifier.padding(top = Space.s28)) {
            Line(96.dp, 24.dp)
            Line(140.dp, 19.dp)
        }
        Panel(28.dp) { FactLines(3) }
        Panel(104.dp) { Rows(3, 53.dp, trail = 42.dp) }
        Panel(132.dp) { Rows(2, 48.dp, sub = false, trail = 42.dp) }
        return
    }
    Row(verticalAlignment = Alignment.Bottom, horizontalArrangement = Arrangement.spacedBy(at(40))) {
        Screen(at(400), at(266), 12.dp)
        Screen(at(124), at(256), 20.dp)
        Screen(at(340), at(196), 10.dp)
    }
    Row(
        Modifier.padding(top = Space.s12, bottom = Space.s22 + Space.s12),
        horizontalArrangement = Arrangement.spacedBy(at(40)),
    ) {
        for (w in listOf(400, 124, 340)) Column(Modifier.width(at(w))) {
            Line(64.dp, 20.dp)
            Line(84.dp, 18.dp)
        }
    }
    Glass(Modifier.fillMaxWidth().height(376.dp), PaddingValues(horizontal = 21.dp)) {
        Row(Modifier.height(48.dp), Arrangement.spacedBy(Space.s22), Alignment.CenterVertically) {
            for (w in listOf(52, 42, 70, 48, 70)) Line(w.dp, 16.dp)
        }
        Row(Modifier.fillMaxWidth().hairline().padding(top = Space.s14), Arrangement.spacedBy(at(40))) {
            Column(Modifier.width(at(378))) {
                Line(104.dp, 26.dp)
                Rows(3, 53.dp, trail = 42.dp)
            }
            Column(Modifier.width(at(124)), Arrangement.spacedBy(Space.s10)) {
                Line(28.dp, 26.dp)
                repeat(4) {
                    Column {
                        Line(56.dp, 17.dp)
                        Line(42.dp, 19.dp)
                    }
                }
            }
            Column(Modifier.weight(1f)) {
                Line(132.dp, 26.dp)
                Rows(2, 34.dp, sub = false, trail = 38.dp)
            }
        }
    }
}

// ---- Connections

/** The list of connections: the Google accounts, then the MCP servers. */
@Composable
internal fun Bones.Connections() {
    val phone = isPhone()
    for (n in listOf(2, 4)) Column(
        Modifier.fillMaxWidth()
            .then(
                if (phone) Modifier.glass().padding(Space.s16, Space.s12)
                else Modifier.padding(start = Space.s10, end = Space.s10, bottom = Space.s18)
            )
    ) {
        Line(92.dp)
        repeat(n) { i ->
            Row(
                Modifier.fillMaxWidth().height(if (phone) 60.dp else 52.dp),
                Arrangement.spacedBy(Space.s10),
                Alignment.CenterVertically,
            ) {
                Block(Modifier.size(16.dp))
                Column {
                    Line(WIDTHS[i % WIDTHS.size], 16.dp)
                    Line(74.dp)
                }
            }
        }
    }
}

// ---- Settings: the pages' parts and rows

/** A part's title, then its rows; a card of its own on the phone, as [Part] is. */
@Composable
private fun Bones.PartBones(title: Dp, content: @Composable ColumnScope.() -> Unit) =
    Column(Modifier.fillMaxWidth().then(if (isPhone()) Modifier.glass().padding(Space.s16, Space.s14) else Modifier)) {
        Row(Modifier.height(if (isPhone()) 24.dp else 30.dp), verticalAlignment = Alignment.CenterVertically) {
            Line(title, 16.dp)
        }
        content()
    }

/** [n] rows: a name (over a line when [sub]) and what stands at the right. */
@Composable
private fun Bones.PartRows(n: Int, high: Dp, sub: Boolean, trail: @Composable () -> Unit) =
    repeat(n) { i ->
        Row(
            Modifier.fillMaxWidth().hairline(i > 0).heightIn(min = high),
            Arrangement.SpaceBetween,
            Alignment.CenterVertically,
        ) {
            Column {
                Line(WIDTHS[i % WIDTHS.size], 16.dp)
                if (sub) Line(WIDTHS[(i + 2) % WIDTHS.size] * 1.4f)
            }
            trail()
        }
    }

@Composable
internal fun Bones.KeyRows() {
    for (n in listOf(2, 2, 1)) PartBones(62.dp) { PartRows(n, keyRowHeight(), true) { Line(54.dp) } }
}

@Composable
internal fun Bones.LocalRows() {
    PartBones(58.dp) { PartRows(3, if (isPhone()) 48.dp else 38.dp, false) { Line(92.dp) } }
    PartBones(130.dp) { PartRows(6, 56.dp, true) { ControlBone(Modifier.width(wideControl())) } }
}

@Composable
internal fun Bones.VoiceRows() {
    val list: @Composable () -> Unit = { PartBones(74.dp) { PartRows(2, 52.dp, true) { Line(48.dp) } } }
    if (isPhone()) {
        list()
        list()
    } else
        Row(horizontalArrangement = Arrangement.spacedBy(Space.s40)) {
            repeat(2) { Box(Modifier.weight(1f)) { list() } }
        }
}

@Composable
internal fun Bones.TimingLines() =
    repeat(5) { i ->
        Row(Modifier.fillMaxWidth().height(28.dp), Arrangement.SpaceBetween, Alignment.CenterVertically) {
            Line(WIDTHS[i] * 0.8f, 16.dp)
            Line(52.dp, 16.dp)
        }
    }

/** Parts of [rows] settings each. */
@Composable
internal fun Bones.SettingRows(vararg rows: Int) {
    for (n in rows) PartBones(128.dp) { PartRows(n, 56.dp, true) { ControlBone(Modifier.width(112.dp)) } }
}

@Composable internal fun Bones.BackupRows() = PartRows(3, if (isPhone()) 54.dp else 44.dp, false) { Pill(70.dp) }

@Composable
internal fun Bones.HistoryRows() = PartRows(8, if (isPhone()) 56.dp else 38.dp, isPhone()) { Line(84.dp, 16.dp) }
