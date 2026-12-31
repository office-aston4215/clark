package com.aston4215.clark.ui

import org.commonmark.ext.gfm.strikethrough.Strikethrough
import org.commonmark.ext.gfm.strikethrough.StrikethroughExtension
import org.commonmark.ext.gfm.tables.TableBlock
import org.commonmark.ext.gfm.tables.TableCell
import org.commonmark.ext.gfm.tables.TableRow
import org.commonmark.ext.gfm.tables.TablesExtension
import org.commonmark.node.BlockQuote
import org.commonmark.node.BulletList
import org.commonmark.node.Code
import org.commonmark.node.Emphasis
import org.commonmark.node.FencedCodeBlock
import org.commonmark.node.HardLineBreak
import org.commonmark.node.Heading
import org.commonmark.node.HtmlBlock
import org.commonmark.node.HtmlInline
import org.commonmark.node.IndentedCodeBlock
import org.commonmark.node.Link
import org.commonmark.node.Node
import org.commonmark.node.OrderedList
import org.commonmark.node.Paragraph
import org.commonmark.node.SoftLineBreak
import org.commonmark.node.StrongEmphasis
import org.commonmark.node.Text
import org.commonmark.node.ThematicBreak
import org.commonmark.parser.Parser

actual fun parseMarkdown(text: String): List<MdBlock> = guardedBlocks(text, ::parseBlocks)

private val PARSER =
    Parser.builder().extensions(listOf(TablesExtension.create(), StrikethroughExtension.create())).build()
private const val OPEN = '\uE000'
private const val CLOSE = '\uE001'
private val SLOT = Regex("$OPEN(\\d+)$CLOSE")
/** A figure as the prototype's tables take it: up to three signs, digits, and a short unit. */
private val NUMBER = Regex("""^[^\p{L}\d]{0,3}\d[\d.,:\s]*(?:[%°]|\p{L}{1,4}\d?(?:/\p{L}{1,3})?)?${'$'}""")

/**
 * The unguarded parse (the prototype's `parseBlocks`). Formulas are cut out first ([MathSplit]) and stand in as
 * private-use slots, so Markdown never touches LaTeX; inside code they turn back into their source.
 */
internal fun parseBlocks(source: String): List<MdBlock> {
    val parts = MathSplit.split(source)
    val maths = parts.filter { it.math }
    var k = 0
    val masked = parts.joinToString("") { if (it.math) "$OPEN${k++}$CLOSE" else it.text }
    return Walk(maths).blocks(PARSER.parse(masked))
}

private class Walk(val maths: List<MathPart>) {
    fun blocks(parent: Node): List<MdBlock> = buildList { children(parent).forEach { addAll(block(it)) } }

    fun block(n: Node): List<MdBlock> =
        when (n) {
            is Heading -> listOf(MdText(n.level, plain(inlines(n))))
            is Paragraph -> paragraph(inlines(n))
            is BulletList -> listOf(MdList(false, 1, children(n).map { blocks(it) }))
            is OrderedList -> listOf(MdList(true, n.markerStartNumber ?: 1, children(n).map { blocks(it) }))
            is BlockQuote -> listOf(MdQuote(blocks(n)))
            is FencedCodeBlock ->
                unmask(n.literal).trimEnd('\n').let { code ->
                    listOf(
                        MdCode(
                            code,
                            if (n.closingFenceLength != null) null
                            else
                                n.fenceCharacter.repeat(n.openingFenceLength ?: 3) +
                                    unmask(n.info.orEmpty()) +
                                    "\n" +
                                    code,
                        )
                    )
                }
            is IndentedCodeBlock -> listOf(MdCode(unmask(n.literal).trimEnd('\n')))
            is HtmlBlock ->
                listOf(MdText(0, listOf(MdSpan(unmask(n.literal).trimEnd('\n'))))) // shown as text, never loaded
            is ThematicBreak -> listOf(MdRule)
            is TableBlock -> listOf(table(n))
            else -> blocks(n)
        }

    /** A block formula inside a paragraph splits it: text, formula, text. */
    fun paragraph(spans: List<MdSpan>): List<MdBlock> {
        val out = ArrayList<MdBlock>()
        var run = ArrayList<MdSpan>()
        fun flush() {
            val trimmed = trim(run)
            if (trimmed.isNotEmpty()) out += MdText(0, trimmed)
            run = ArrayList()
        }
        for (s in spans) if (s.math && s.text.startsWith(BLOCK)) {
            flush()
            out += MdMath(s.text.removePrefix(BLOCK).trim())
        } else run += s
        flush()
        return out
    }

    /** Where a block formula cannot stand alone (headings, cells) it stays inline. */
    fun plain(spans: List<MdSpan>) = spans.map { if (it.math) it.copy(text = it.text.removePrefix(BLOCK)) else it }

    fun trim(spans: List<MdSpan>): List<MdSpan> {
        val l = spans.toMutableList()
        if (l.isNotEmpty() && !l[0].math) l[0] = l[0].copy(text = l[0].text.trimStart())
        if (l.isNotEmpty() && !l.last().math) l[l.lastIndex] = l.last().copy(text = l.last().text.trimEnd())
        return l.filter { it.text.isNotEmpty() }
    }

    fun table(t: TableBlock): MdTable {
        val rows = ArrayList<List<List<MdSpan>>>()
        var head: List<List<MdSpan>> = emptyList()
        var align: List<MdAlign?> = emptyList()
        fun visit(n: Node) {
            if (n is TableRow) {
                val cells = children(n).filterIsInstance<TableCell>()
                val row = cells.map { trim(plain(inlines(it))) }
                if (cells.firstOrNull()?.isHeader == true) {
                    head = row
                    align = cells.map { c ->
                        c.alignment?.let { MdAlign.valueOf(it.name.lowercase().replaceFirstChar(Char::uppercase)) }
                    }
                } else rows += row
            } else children(n).forEach(::visit)
        }
        visit(t)
        val numeric =
            head.indices.map { j ->
                val cells =
                    rows.mapNotNull { it.getOrNull(j) }.filter { c -> c.joinToString("") { it.text }.trim() !in EMPTY }
                cells.isNotEmpty() &&
                    cells.all { c -> c.none { it.math } && NUMBER.matches(c.joinToString("") { it.text }.trim()) }
            }
        return MdTable(head, rows, numeric, align)
    }

    fun inlines(parent: Node): List<MdSpan> = ArrayList<MdSpan>().also { inline(parent, MdSpan(""), it) }

    fun inline(parent: Node, style: MdSpan, out: MutableList<MdSpan>) {
        for (n in children(parent)) when (n) {
            is Text -> text(n.literal, style, out)
            is Code -> out += style.copy(text = unmask(n.literal), code = true)
            is Emphasis -> inline(n, style.copy(italic = true), out)
            is StrongEmphasis -> inline(n, style.copy(bold = true), out)
            is Strikethrough -> inline(n, style.copy(strike = true), out)
            is Link -> inline(n, style.copy(link = safeLink(n.destination)), out)
            is SoftLineBreak,
            is HardLineBreak -> out += style.copy(text = "\n")
            is HtmlInline -> out += style.copy(text = unmask(n.literal))
            else -> inline(n, style, out) // images show their alt text
        }
    }

    /** Text with formula slots: inline formulas become math spans; block ones are marked for `paragraph`. */
    fun text(s: String, style: MdSpan, out: MutableList<MdSpan>) {
        var at = 0
        for (m in SLOT.findAll(s)) {
            if (m.range.first > at) out += style.copy(text = s.substring(at, m.range.first))
            val p = maths[m.groupValues[1].toInt()]
            out += style.copy(text = if (p.block) BLOCK + p.text else p.text, math = true)
            at = m.range.last + 1
        }
        if (at < s.length) out += style.copy(text = s.substring(at))
    }

    fun unmask(s: String) = SLOT.replace(s) { maths[it.groupValues[1].toInt()].raw }

    fun children(n: Node): List<Node> = generateSequence(n.firstChild) { it.next }.toList()

    companion object {
        val EMPTY = setOf("", "-", "–", "—")
        const val BLOCK = "\u0000" // marks a block formula until `paragraph` lifts it out
    }
}
