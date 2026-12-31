package com.aston4215.clark.ui

import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertFalse
import kotlin.test.assertNotNull
import kotlin.test.assertNull
import kotlin.test.assertTrue

/** Ported from the prototype's MarkdownPrefixTest, MathSplitTest and ChatMarkdownTest, plus Clark's own guards. */
class MarkdownTest {
    private val d = '$'
    private val bs = "\\"

    private fun spans(text: String) = parseMarkdown(text).filterIsInstance<MdText>().flatMap { it.spans }

    private fun text(s: String) = MathPart(s, false, false)

    private fun inline(s: String) = MathPart(s, true, false)

    private fun block(s: String) = MathPart(s, true, true)

    private val sample =
        """
        ## 11월 예산 요약

        이번 달 사용액은 **${d}148.20**으로 한도의 74%예요. 하루 평균 ${d}\bar{x}${d}를 ${d}3.10 이하로, *천천히* ~~빨리~~ `code ${d}y${d}`.

        | 항목 | 사용 | 한도 |
        |---|---:|---:|
        | Clark (Opus 5.5) | ${d}96.40 | ${d}120 |
        | Bulk ${d}|x|${d} | ${d}7.00 | ${d}20 |

        - **Mail** agent가 가장 많이 썼어요
          1. nested [link](https://example.com)
        - 경고는 80%, 95%

        > 인용 \(a+b\)

        ${d}${d}\sigma = \sqrt{\frac{1}{N}\sum_{i=1}^{N}(x_i-\mu)^2}${d}${d}

        ---

        ```
        fenced ${d}z${d}
        ```
        끝 \[ \int_0^1 x\,dx \] 뒤
    """
            .trimIndent()

    @Test
    fun everyPrefixParses() {
        for (n in 0..sample.length) parseBlocks(sample.take(n)) // parseMarkdown would hide a throw
    }

    @Test
    fun fullSampleParses() {
        val b = parseMarkdown(sample)
        assertEquals(2, (b[0] as MdText).level)
        val para = b[1] as MdText
        assertTrue(para.spans.any { it.bold && it.text == "${d}148.20" })
        assertTrue(para.spans.any { it.math && it.text == "\\bar{x}" })
        assertTrue(para.spans.any { it.italic && it.text == "천천히" })
        assertTrue(para.spans.any { it.strike && it.text == "빨리" })
        assertTrue(para.spans.any { it.code && it.text == "code ${d}y${d}" }) // math inside code stays source
        val table = b[2] as MdTable
        assertEquals(listOf(false, true, true), table.numeric)
        assertEquals(2, table.rows.size)
        assertTrue(table.rows[1][0].any { it.math && it.text == "|x|" }) // a pipe inside math does not split the cell
        assertTrue((b[3] as MdList).items[0].any { it is MdList && it.ordered })
        assertTrue(b[4] is MdQuote)
        assertEquals("\\sigma = \\sqrt{\\frac{1}{N}\\sum_{i=1}^{N}(x_i-\\mu)^2}", (b[5] as MdMath).latex)
        assertTrue(b[6] is MdRule)
        assertEquals("fenced ${d}z${d}", (b[7] as MdCode).text)
        assertEquals(
            listOf("끝", "뒤"),
            b.drop(8).filterIsInstance<MdText>().map { it.spans.joinToString("") { s -> s.text } },
        )
        assertTrue(b[9] is MdMath)
    }

    @Test
    fun unfinishedSyntaxIsText() {
        assertEquals("앞 **굵게", (parseMarkdown("앞 **굵게").single() as MdText).spans.joinToString("") { it.text })
        assertTrue((parseMarkdown("평균 ${d}\\bar{x").single() as MdText).spans.none { it.math })
        assertNull(spans("**open").firstOrNull { it.bold && it.text.isEmpty() })
    }

    @Test
    fun onlyWebAndMailLinksOpenAndNoImageOrHtmlIsLoaded() {
        val s =
            spans(
                "[a](https://x.org) [b](javascript:alert(1)) [c](mailto:a@b.c) [d](file:///etc/passwd) [e](data:text/html,x) [f](intent://x#Intent;end) [g](relative/path) ![img](https://x.org/i.png) <img src=x onerror=1>"
            )
        assertEquals(listOf("https://x.org", "mailto:a@b.c"), s.mapNotNull { it.link })
        for (word in listOf("b", "d", "e", "f", "g")) assertTrue(
            s.any { it.link == null && it.text == word },
            word,
        ) // their text stays
        assertTrue(s.any { it.text.contains("img") }) // the image's words only
        assertEquals("mailto:x@y.z", safeLink("MAILTO:x@y.z")?.lowercase())
    }

    @Test
    fun nestingDeeperThan24IsOnePlainBlockAndNeverThrows() {
        val texts =
            listOf(
                ">".repeat(200) + " deep",
                ">".repeat(25) + " deep",
                (0 until 150).joinToString("\n") { " ".repeat(2 * it) + "- deep" },
                "*".repeat(3000) + "x" + "*".repeat(3000),
            )
        for (t in texts) assertTrue(markdownDepth(parseMarkdown(t)) <= MARKDOWN_DEPTH)
        assertEquals(plainBlocks(">".repeat(25) + " deep"), parseMarkdown(">".repeat(25) + " deep"))
        assertTrue(parseMarkdown(">".repeat(24) + " deep").single() is MdQuote)
    }

    @Test
    fun aFailedParseIsOnePlainBlock() {
        assertEquals(plainBlocks("x"), guardedBlocks("x") { throw StackOverflowError() })
    }

    @Test
    fun moneyStaysText() {
        assertTrue(spans("It costs ${d}148.20 today").none { it.math })
        assertEquals("${d}148.20", spans("${d}148.20").joinToString("") { it.text })
        for (s in
            listOf(
                "${d}148.20",
                "${d}148.20 and ${d}3.10",
                "costs ${d}5",
                "${d} 10 ${d}",
                "이번 달 ${d}148.20으로 한도의 74%예요. 하루 ${d}3.10 이하",
            )) assertEquals(listOf(text(s)), MathSplit.split(s), s)
    }

    @Test
    fun mathSplit() {
        assertEquals(listOf(inline("x")), MathSplit.split("${d}x${d}"))
        assertEquals(listOf(text("평균 "), inline("\\bar{x}"), text("를")), MathSplit.split("평균 ${d}\\bar{x}${d}를"))
        assertEquals( // a dollar before the next one cannot pair across it
            listOf(text("사용액은 **${d}148.20**으로 하루 평균 "), inline("\\bar{x}"), text("를 ${d}3.10 이하로")),
            MathSplit.split("사용액은 **${d}148.20**으로 하루 평균 ${d}\\bar{x}${d}를 ${d}3.10 이하로"),
        )
        assertEquals(listOf(block("a")), MathSplit.split("${d}${d}a${d}${d}"))
        assertEquals(listOf(block("a")), MathSplit.split("\\[a\\]"))
        assertEquals(
            listOf(text("x "), block("\n\\sigma\n"), text(" y")),
            MathSplit.split("x ${d}${d}\n\\sigma\n${d}${d} y"),
        )
        assertEquals(listOf(inline("a")), MathSplit.split("\\(a\\)"))
        for (s in listOf("${d}x", "${d}${d}a", "\\[a", "\\(a", "평균 ${d}\\bar{x")) assertEquals(
            listOf(text(s)),
            MathSplit.split(s),
            s,
        )
        assertEquals(listOf(text("\\${d}x\\${d}")), MathSplit.split("\\${d}x\\${d}"))
        assertEquals(listOf(text("${d}a ${d}b")), MathSplit.split("${d}a ${d}b"))
        assertEquals(listOf(text("${d}a${d}5")), MathSplit.split("${d}a${d}5"))
        val raw = "a ${d}x${d} ${d}${d}y${d}${d} \\(z\\)"
        assertEquals(raw, MathSplit.split(raw).joinToString("") { it.raw })
    }

    @Test
    fun inlineMathNeverCrossesALine() {
        for (s in listOf("${d}a\nb${d}", "\\(a\nb\\)")) assertEquals(listOf(text(s)), MathSplit.split(s), s)
    }

    @Test
    fun numericColumns() {
        fun numeric(cell: String) = (parseMarkdown("| h |\n|---|\n| $cell |")[0] as MdTable).numeric[0]
        for (yes in
            listOf(
                "+${d}5",
                "${d}-5",
                "12%",
                "1,234.50",
                "−3",
                "₩12,000",
                "${d} 148",
                "12 %",
                "3 GB",
                "12:30",
            )) assertTrue(numeric(yes), yes)
        for (no in listOf("abc", "v1", "3 apples a day")) assertFalse(numeric(no), no)
        val t = parseMarkdown("| a | b |\n|---|---|\n| x | 1 |\n| y | – |\n| z | 2.5 |")[0] as MdTable
        assertEquals(listOf(false, true), t.numeric) // empty cells do not count
    }

    @Test
    fun anOpenFenceKeepsItsSourceAndTheLastLettersFade() {
        assertEquals("```kt\nval a", (parseMarkdown("```kt\nval a").single() as MdCode).open)
        assertNull((parseMarkdown("```kt\nval a\n```").single() as MdCode).open)
        val spans =
            (fadeTail(parseMarkdown("- hello")).single() as MdList).items[0].filterIsInstance<MdText>().single().spans
        assertEquals("hello", spans.joinToString("") { it.text })
        assertEquals(listOf(10, 8, 6, 4, 2), spans.map { Math.round(it.alpha * 10) })
    }

    @Test
    fun formulaLimitsAndBudgetInMarkdown() {
        val deep = (bs + "sqrt{").repeat(40) + "x" + "}".repeat(40)
        assertEquals(listOf(MdCode(deep)), parseMarkdown("${d}${d}$deep${d}${d}"))
        assertEquals(listOf("x^2"), parseMarkdown("${d}${d}x^2${d}${d}").filterIsInstance<MdMath>().map { it.latex })
        val s = spans((1..150).joinToString(" ") { "${d}x_$it${d}" })
        assertEquals(100, s.count { it.math })
        assertEquals(50, s.count { it.code })
        val definition = """\newcommand{\demo}{x}"""
        assertEquals(listOf(MdCode(definition)), parseMarkdown("${d}${d}$definition${d}${d}"))
        val resize = """\scalebox{1}{y}"""
        val inline = spans("A ${d}$resize${d} and ${d}z^2${d}.")
        assertEquals(resize, inline.single { it.code && !it.math }.text)
        assertEquals("z^2", inline.single { it.math }.text)
    }

    @Test
    fun desktopDrawsAFormulaAndRefusesOutsideTheLimits() {
        val image = assertNotNull(formulaImage("""\frac{a}{b}""", 16f, 0xFF000000.toInt()))
        assertTrue(image.width in 1..200 && image.height in 1..200)
        assertNull(formulaImage("""\newcommand{\demo}{x}""", 16f, 0xFF000000.toInt()))
        assertNull(formulaImage("""\notacommand{x}""", 16f, 0xFF000000.toInt())) // jlatexmath: unknown command
    }
}
