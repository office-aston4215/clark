package com.aston4215.clark.ui

import androidx.compose.foundation.Image
import androidx.compose.foundation.background
import androidx.compose.foundation.horizontalScroll
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.layout.widthIn
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.text.BasicText
import androidx.compose.foundation.text.InlineTextContent
import androidx.compose.foundation.text.appendInlineContent
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.produceState
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberUpdatedState
import androidx.compose.runtime.setValue
import androidx.compose.runtime.snapshotFlow
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.alpha
import androidx.compose.ui.draw.drawBehind
import androidx.compose.ui.geometry.Size
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.ImageBitmap
import androidx.compose.ui.graphics.toArgb
import androidx.compose.ui.layout.Layout
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.ui.text.AnnotatedString
import androidx.compose.ui.text.LinkAnnotation
import androidx.compose.ui.text.Placeholder
import androidx.compose.ui.text.PlaceholderVerticalAlign
import androidx.compose.ui.text.SpanStyle
import androidx.compose.ui.text.TextLinkStyles
import androidx.compose.ui.text.TextStyle
import androidx.compose.ui.text.buildAnnotatedString
import androidx.compose.ui.text.font.FontStyle
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.text.style.TextDecoration
import androidx.compose.ui.text.withLink
import androidx.compose.ui.text.withStyle
import androidx.compose.ui.unit.Constraints
import androidx.compose.ui.unit.Dp
import androidx.compose.ui.unit.TextUnit
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.delay
import kotlinx.coroutines.withContext

/**
 * A chat answer's Markdown and LaTeX ([parseMarkdown]) in `style` and `color`, the same on Windows and the phone
 * (D-HU). While `streaming`, re-parses at most 20 times a second and an open code fence stays as it was typed; while
 * `typing`, the last four characters fade in. Selectable inside an outer `SelectionContainer`.
 */
@Composable
fun MarkdownBody(
    text: String,
    style: TextStyle,
    color: Color,
    streaming: Boolean = false,
    typing: Boolean = false,
) {
    val source = if (streaming && !typing) throttled(text) else text // typing comes in 20 steps a second already
    val blocks = remember(source, typing) { parseMarkdown(source).let { if (typing) fadeTail(it) else it } }
    val code = TextStyle(fontSize = (style.fontSize.value - 1.5f).sp, fontFamily = codeFont)
    val md = remember(style, color, streaming) { Md(style.copy(color = color), style.merge(code), streaming) }
    Blocks(blocks, md, 8.dp)
}

/** The first line of a message's first text, without its marks; null when it has none. */
internal fun firstWords(body: String): String? =
    parseMarkdown(body)
        .firstNotNullOfOrNull { it as? MdText }
        ?.spans
        ?.joinToString("") { it.text }
        ?.lineSequence()
        ?.first()

/** The latest `text`, at most every 50 ms. */
@Composable
private fun throttled(text: String): String {
    val latest by rememberUpdatedState(text)
    var shown by remember { mutableStateOf(text) }
    LaunchedEffect(Unit) {
        snapshotFlow { latest }
            .collect {
                shown = it
                delay(50)
            }
    } // the flow is conflated
    return shown
}

/** [code]: the message's style in the code font, 12.5. */
private data class Md(val body: TextStyle, val code: TextStyle, val streaming: Boolean)

@Composable
private fun Blocks(blocks: List<MdBlock>, md: Md, gap: Dp, modifier: Modifier = Modifier) {
    Column(modifier, Arrangement.spacedBy(gap)) { blocks.forEach { Block(it, md) } }
}

@Composable
private fun Block(b: MdBlock, md: Md) {
    val inner = 4.dp // between the blocks of a list item or a quote
    when (b) {
        is MdText -> TextBlock(b.spans, heading(md.body, b.level), md)
        is MdMath -> Box(Modifier.horizontalScroll(rememberScrollState())) { BlockFormula(b.latex, md) }
        is MdCode ->
            if (md.streaming && b.open != null) BasicText(b.open, style = md.body) // not closed yet: as it was typed
            else
                BasicText(
                    b.text,
                    // the phone is too narrow to break code lines
                    if (LocalPhone) Modifier.horizontalScroll(rememberScrollState()) else Modifier,
                    md.code.copy(color = md.body.color),
                )
        is MdQuote ->
            Blocks(
                b.blocks,
                md.copy(body = md.body.copy(color = C.fg3)),
                inner,
                Modifier.drawBehind { drawRect(C.lineSolid, size = Size(2.dp.toPx(), size.height)) }
                    .padding(start = Space.s12),
            )
        is MdList ->
            Column {
                b.items.forEachIndexed { i, item ->
                    val mark = if (b.ordered) "${b.start + i}." else "•"
                    Row(horizontalArrangement = Arrangement.spacedBy(Space.s6)) {
                        BasicText(
                            mark,
                            Modifier.widthIn(min = if (b.ordered) 18.dp else 12.dp),
                            md.body.copy(color = C.fg3, textAlign = TextAlign.End),
                        )
                        Blocks(item, md, inner, Modifier.weight(1f))
                    }
                }
            }
        is MdTable -> Table(b, md)
        MdRule ->
            Box(Modifier.fillMaxWidth().height(10.dp), Alignment.BottomStart) {
                Box(Modifier.fillMaxWidth().height(1.dp).background(C.surface3))
            }
    }
}

/**
 * 13/20 words of at most 260 in cells padded 8 6, a hairline under every row, the head Medium in Fg3; the first column
 * takes the width that is left, and a table wider than the conversation scrolls sideways.
 */
@Composable
private fun Table(b: MdTable, md: Md) {
    val columns = b.head.size
    val body = md.body.copy(fontSize = 13.sp, lineHeight = 20.sp)
    Layout(
        {
            for ((r, row) in (listOf(b.head) + b.rows).withIndex()) for (c in 0 until columns) {
                val number = b.numeric.getOrElse(c) { false }
                val align =
                    when (b.align.getOrNull(c)) {
                        MdAlign.Center -> TextAlign.Center
                        MdAlign.Right -> TextAlign.End
                        MdAlign.Left -> TextAlign.Start
                        null -> if (number && r > 0) TextAlign.End else TextAlign.Start
                    }
                Box(
                    Modifier.drawBehind {
                            edge(Side.Bottom, C.surface3)
                        }
                        .padding(start = Space.s8, top = Space.s6, end = Space.s8, bottom = 7.dp),
                    propagateMinConstraints = true,
                ) {
                    BasicText(
                        annotated(row.getOrElse(c) { emptyList() }, md),
                        style =
                            body.copy(
                                textAlign = align,
                                color = if (r == 0) C.fg3 else body.color,
                                fontWeight = if (r == 0) FontWeight.Medium else body.fontWeight,
                                fontFeatureSettings = if (number) "tnum" else null,
                            ),
                    )
                }
            }
        },
        Modifier.fillMaxWidth().horizontalScroll(rememberScrollState()),
    ) { cells, view ->
        val most = (260 + 16).dp.roundToPx()
        val widths =
            IntArray(columns) { c ->
                cells.indices
                    .filter { it % columns == c }
                    .maxOf { minOf(most, cells[it].maxIntrinsicWidth(Constraints.Infinity)) }
            }
        widths[0] = maxOf(widths[0], view.minWidth - (widths.sum() - widths[0]))
        val rows =
            cells.indices.chunked(columns).map { row ->
                val high = row.maxOf { cells[it].minIntrinsicHeight(widths[it % columns]) }
                row.map { cells[it].measure(Constraints.fixed(widths[it % columns], high)) }
            }
        layout(widths.sum(), rows.sumOf { it[0].height }) {
            var y = 0
            for (row in rows) {
                var x = 0
                for (p in row) {
                    p.place(x, y)
                    x += p.width
                }
                y += row[0].height
            }
        }
    }
}

/** A heading is the message's text and 4, 2 or 1 more. */
private fun heading(body: TextStyle, level: Int): TextStyle =
    if (level == 0) body
    else
        body.copy(
            fontWeight = FontWeight.SemiBold,
            fontSize =
                (body.fontSize.value +
                        when (level) {
                            1 -> 4
                            2 -> 2
                            3 -> 1
                            else -> 0
                        })
                    .sp,
        )

/** The size both prototypes draw formulas in: 16. */
private val FORMULA = 16.dp

/** Inline formulas are drawn off the main thread; until then, and if one fails, their source shows in the code font. */
@Composable
private fun TextBlock(spans: List<MdSpan>, style: TextStyle, md: Md) {
    val density = LocalDensity.current
    val px = with(density) { FORMULA.toPx() }
    val argb = style.color.toArgb()
    val sources = remember(spans) { spans.filter { it.math }.map { it.text }.distinct() }
    val images by
        produceState(emptyMap<String, ImageBitmap>(), sources, px, argb) {
            if (sources.isNotEmpty())
                value =
                    withContext(Dispatchers.Default) {
                        sources.mapNotNull { s -> formulaImage(s, px, argb)?.let { s to it } }.toMap()
                    }
        }
    val text = remember(spans, images, md) { annotated(spans, md, images.keys) }
    val inline =
        images.entries.associate { (latex, image) ->
            "m:$latex" to
                InlineTextContent(
                    Placeholder(
                        with(density) { image.width.toSp() },
                        with(density) { image.height.toSp() },
                        PlaceholderVerticalAlign.TextCenter,
                    )
                ) {
                    Image(image, latex, Modifier.fillMaxSize())
                }
        }
    BasicText(text, style = style, inlineContent = inline)
}

private fun annotated(spans: List<MdSpan>, md: Md, drawn: Set<String> = emptySet()): AnnotatedString =
    buildAnnotatedString {
        for (s in spans) {
            if (s.math && s.text in drawn) {
                appendInlineContent("m:${s.text}", s.text)
                continue
            }
            val decorations =
                listOfNotNull(
                    TextDecoration.LineThrough.takeIf { s.strike },
                    TextDecoration.Underline.takeIf { s.link != null },
                )
            val code = s.code || s.math
            val style =
                SpanStyle(
                    color = if (s.alpha < 1f) md.body.color.copy(alpha = s.alpha) else Color.Unspecified,
                    fontWeight = if (s.bold) FontWeight.SemiBold else null,
                    fontStyle = if (s.italic) FontStyle.Italic else null,
                    textDecoration = if (decorations.isEmpty()) null else TextDecoration.combine(decorations),
                    fontFamily = if (code) md.code.fontFamily else null,
                    fontSize = if (code) md.code.fontSize else TextUnit.Unspecified,
                )
            if (s.link != null) withLink(LinkAnnotation.Url(s.link, TextLinkStyles(style))) { append(s.text) }
            else withStyle(style) { append(s.text) }
        }
    }

@Composable
private fun BlockFormula(latex: String, md: Md) {
    val px = with(LocalDensity.current) { FORMULA.toPx() }
    val argb = md.body.color.toArgb()
    val result by
        produceState<Result<ImageBitmap?>?>(null, latex, px, argb) {
            value = Result.success(withContext(Dispatchers.Default) { formulaImage(latex, px, argb) })
        }
    // Its source stands in while it is drawn, and stays if it was refused or failed.
    val image = result?.getOrNull()
    if (image != null) Image(image, latex) else BasicText(latex, style = md.code.copy(color = md.body.color))
}
