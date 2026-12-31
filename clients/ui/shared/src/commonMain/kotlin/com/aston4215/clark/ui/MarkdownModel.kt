package com.aston4215.clark.ui

/** A run of inline text with one style; `math` runs hold LaTeX (without delimiters). */
data class MdSpan(
    val text: String,
    val bold: Boolean = false,
    val italic: Boolean = false,
    val strike: Boolean = false,
    val code: Boolean = false,
    val link: String? = null,
    val math: Boolean = false,
    /** Below 1 while the character is being typed. */
    val alpha: Float = 1f,
)

/** What [MarkdownBody] draws: a renderer-free block list, so parsing is testable on the JVM. */
sealed interface MdBlock

/** A paragraph (`level` 0) or a heading (1..6). */
data class MdText(val level: Int, val spans: List<MdSpan>) : MdBlock

data class MdMath(val latex: String) : MdBlock

/** `open`: the source as typed of a fence that is not closed (yet). */
data class MdCode(val text: String, val open: String? = null) : MdBlock

data class MdQuote(val blocks: List<MdBlock>) : MdBlock

data class MdList(val ordered: Boolean, val start: Int, val items: List<List<MdBlock>>) : MdBlock

enum class MdAlign {
    Left,
    Center,
    Right,
}

/**
 * `numeric[j]`: every filled body cell of column j is a figure (right-aligned); `align[j]`: what the table itself asks
 * for.
 */
data class MdTable(
    val head: List<List<MdSpan>>,
    val rows: List<List<List<MdSpan>>>,
    val numeric: List<Boolean>,
    val align: List<MdAlign?> = emptyList(),
) : MdBlock

data object MdRule : MdBlock

/**
 * Markdown (CommonMark + GFM tables and strikethrough) with formulas, guarded for untrusted text (mail, web): only
 * http, https and mailto links open, images and HTML keep only their text, nesting deeper than [MARKDOWN_DEPTH] or a
 * failed parse gives one plain block, formulas outside [FormulaLimit] or the message budget turn into their source
 * (code). Never throws on a prefix: unfinished syntax parses as text.
 */
expect fun parseMarkdown(text: String): List<MdBlock>

internal const val MARKDOWN_DEPTH = 24

internal fun plainBlocks(text: String): List<MdBlock> = listOf(MdText(0, listOf(MdSpan(text))))

internal fun guardedBlocks(text: String, parse: (String) -> List<MdBlock>): List<MdBlock> {
    val parsed =
        try {
            parse(text)
        } catch (_: Throwable) {
            return plainBlocks(text)
        } // StackOverflowError too
    return if (markdownDepth(parsed) > MARKDOWN_DEPTH) plainBlocks(text) else refuseFormulas(parsed)
}

internal fun markdownDepth(blocks: List<MdBlock>): Int =
    blocks.maxOfOrNull {
        when (it) {
            is MdQuote -> 1 + markdownDepth(it.blocks)
            is MdList -> 1 + (it.items.maxOfOrNull { item -> markdownDepth(item) } ?: 0)
            else -> 0
        }
    } ?: 0

/**
 * The last four characters fainter towards the end (.8 .6 .4 .2): what is being typed fades in (prototype
 * MarkdownView.Fade).
 */
internal fun fadeTail(blocks: List<MdBlock>): List<MdBlock> {
    val last =
        when (val b = blocks.lastOrNull()) {
            is MdText -> b.copy(spans = fadeSpans(b.spans))
            is MdQuote -> MdQuote(fadeTail(b.blocks))
            is MdList -> b.copy(items = b.items.dropLast(1) + b.items.takeLast(1).map(::fadeTail))
            else -> return blocks
        }
    return blocks.dropLast(1) + last
}

private fun fadeSpans(spans: List<MdSpan>): List<MdSpan> {
    val last = spans.lastOrNull()?.takeIf { !it.math } ?: return spans
    val tail = ArrayDeque<MdSpan>()
    var end = last.text.length
    while (end > 0 && tail.size < 4) {
        var i = end - 1 // a whole letter: no half emoji, and a word joiner stays with the letter before it
        while (i > 0 && (last.text[i].isLowSurrogate() || last.text[i] == KeepWords.JOINER)) i--
        tail.addFirst(last.copy(text = last.text.substring(i, end), alpha = 0.2f * (tail.size + 1)))
        end = i
    }
    return spans.dropLast(1) + listOfNotNull(last.copy(text = last.text.substring(0, end)).takeIf { end > 0 }) + tail
}

/** Every formula the limits do not allow shows as its source: a code block, or inline monospace. */
private fun refuseFormulas(blocks: List<MdBlock>): List<MdBlock> {
    val all = ArrayList<String>()
    fun collect(bs: List<MdBlock>) {
        for (b in bs) when (b) {
            is MdMath -> all += b.latex
            is MdText -> b.spans.filter { it.math }.forEach { all += it.text }
            is MdQuote -> collect(b.blocks)
            is MdList -> b.items.forEach(::collect)
            is MdTable -> (b.head + b.rows.flatten()).forEach { c -> c.filter { it.math }.forEach { all += it.text } }
            else -> {}
        }
    }
    collect(blocks)
    if (all.isEmpty()) return blocks
    val allowed = FormulaLimit.budget(all)
    var k = 0
    fun spans(s: List<MdSpan>): List<MdSpan> = s.map {
        if (it.math && !allowed[k++]) it.copy(math = false, code = true) else it
    }
    fun map(bs: List<MdBlock>): List<MdBlock> = bs.map { b ->
        when (b) {
            is MdMath -> if (allowed[k++]) b else MdCode(b.latex)
            is MdText -> MdText(b.level, spans(b.spans))
            is MdQuote -> MdQuote(map(b.blocks))
            is MdList -> MdList(b.ordered, b.start, b.items.map(::map))
            is MdTable -> MdTable(b.head.map(::spans), b.rows.map { r -> r.map(::spans) }, b.numeric, b.align)
            else -> b
        }
    }
    return map(blocks)
}

/** Text from mail or web can reach Clark's answers: only http(s) and mailto links open, anything else stays text. */
internal fun safeLink(url: String?): String? = url?.takeIf {
    it.substringBefore(':', "").lowercase() in setOf("http", "https", "mailto")
}

/** A piece of a message: text, or a formula (`text` without its delimiters; `raw` with them). */
internal data class MathPart(val text: String, val math: Boolean, val block: Boolean) {
    var raw: String = text
        internal set
}

/**
 * The formula delimiters: `$…$` and `\(…\)` inline (never across a line), `$$…$$` and `\[…\]` block. A `$` opens only
 * before a non-space and closes at the next unescaped `$` only after a non-space and before a non-digit; otherwise it
 * is text, so "$148.20 and $3.10" stays money. `\$` is text; anything unclosed is text.
 */
internal object MathSplit {
    fun split(s: String): List<MathPart> {
        val out = ArrayList<MathPart>()
        val text = StringBuilder()
        fun math(body: String, block: Boolean, raw: String) {
            if (text.isNotEmpty()) out += MathPart(text.toString(), false, false).also { text.clear() }
            out += MathPart(body, true, block).also { it.raw = raw }
        }
        var i = 0
        while (i < s.length) {
            val c = s[i]
            val pair = if (c == '\\' && i + 1 < s.length) s[i + 1] else null
            when {
                pair == '$' -> {
                    text.append("\\$")
                    i += 2
                    continue
                }
                pair == '(' || pair == '[' -> {
                    val close = s.indexOf(if (pair == '(') "\\)" else "\\]", i + 2)
                    val body = if (close > i + 2) s.substring(i + 2, close) else null
                    if (body != null && (pair == '[' || '\n' !in body)) {
                        math(body, pair == '[', s.substring(i, close + 2))
                        i = close + 2
                        continue
                    }
                }
                c == '$' && s.startsWith("$$", i) -> {
                    val close = s.indexOf("$$", i + 2)
                    if (close > i + 2) {
                        math(s.substring(i + 2, close), true, s.substring(i, close + 2))
                        i = close + 2
                        continue
                    }
                    text.append("$$")
                    i += 2
                    continue
                }
                c == '$' && i + 1 < s.length && !s[i + 1].isWhitespace() -> {
                    val close = nextDollar(s, i + 1)
                    if (close > i + 1 && !s[close - 1].isWhitespace() && s.getOrNull(close + 1)?.isDigit() != true) {
                        math(s.substring(i + 1, close), false, s.substring(i, close + 1))
                        i = close + 1
                        continue
                    }
                }
            }
            text.append(c)
            i++
        }
        if (text.isNotEmpty()) out += MathPart(text.toString(), false, false)
        return out
    }

    /** The next unescaped `$` from `from` on the same line, or -1. */
    private fun nextDollar(s: String, from: Int): Int {
        var j = from
        while (j < s.length) {
            when (s[j]) {
                '\\' -> j++
                '\n' -> return -1
                '$' -> return j
            }
            j++
        }
        return -1
    }
}
