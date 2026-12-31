package com.aston4215.clark.ui

import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertFalse
import kotlin.test.assertTrue

/** Ported from the prototype's FormulaLimitTest. */
class FormulaLimitTest {
    private fun many(s: String, n: Int) = s.repeat(n)

    private val bs = "\\"

    @Test
    fun theCrashingShapesAreRefusedWithoutRecursion() {
        val shapes =
            mapOf(
                "breaks" to many(bs + bs, 1000),
                "open sqrt" to many(bs + "sqrt{", 1000) + "x",
                "bracket" to many("{]", 666),
                "closed sqrt" to many(bs + "sqrt{", 300) + "x" + "}".repeat(300),
                "root index" to many(bs + "sqrt[", 200),
                "left" to many(bs + "left(", 180) + "x" + many(bs + "right)", 180),
                "bare script" to many("x^", 900) + "x",
                "bare sqrt" to many(bs + "sqrt", 300) + " x",
                "braces" to "{".repeat(900) + "x" + "}".repeat(900),
                "frac" to many(bs + "frac{1}{", 1000),
                "script" to many("x^{", 3000),
                "binom" to many(bs + "binom{1}{]y", 153),
                "index brace" to many(bs + "sqrt[}", 250),
                "right" to many("{" + bs + "right)", 200),
                "cr" to many("y" + bs + "cr ", 120),
                "lines" to many("y" + bs + bs, 120),
                "long" to "x".repeat(2001),
                "cases" to many(bs + "cases{]y" + bs + bs, 166),
            )
        for ((name, tex) in shapes) assertFalse(FormulaLimit.allows(tex), name)
    }

    @Test
    fun ordinaryFormulasAreAllowed() {
        listOf(
                "x",
                """\frac{-b \pm \sqrt{b^2 - 4ac}}{2a}""",
                """\sum_{i=1}^{n} x_i^2 + \int_0^1 \frac{\alpha\beta}{\gamma + \delta} dx = \left( \frac{a}{b} \right)^{2}""",
                """\left( \matrix{1 & 0 \ 0 & 1} \right)""",
                many("x+", 990) + "x",
                many("x" + bs + bs, 29) + "y",
                "x".repeat(2000),
            )
            .forEach { assertTrue(FormulaLimit.allows(it), it) }
    }

    @Test
    fun theDeepestAllowedIsJustBelowTheDepth() {
        assertTrue(FormulaLimit.allows(many(bs + "sqrt{", 14) + "x" + "}".repeat(14)))
        assertFalse(FormulaLimit.allows(many(bs + "sqrt{", 31) + "x" + "}".repeat(31)))
        assertTrue(FormulaLimit.allows(many("x" + bs + bs, 30) + "y")) // 30 line breaks
        assertFalse(FormulaLimit.allows(many("x" + bs + bs, 31) + "y"))
    }

    @Test
    fun macroDefinitionsAndResizeCommandsAreRefused() {
        listOf(
                """\newcommand{\demo}{x}""",
                """\renewcommand{\demo}{x}""",
                """\newenvironment{demo}{x}{y}""",
                """\renewenvironment{demo}{x}{y}""",
                """\DeclareMathOperator{\demo}{demo}""",
                """\def\demo{x}""",
                """\scalebox{1}{x}""",
                """\resizebox{1em}{1em}{x}""",
            )
            .forEach { assertFalse(FormulaLimit.allows(it), it) }
        assertTrue(FormulaLimit.allows("""\text{newcommand} + x"""))
    }

    @Test
    fun anUnmatchedCloserNeverLowersTheCount() {
        assertFalse(FormulaLimit.allows("}".repeat(100) + many(bs + "sqrt{", 40)))
    }

    @Test
    fun aMessageDrawsAtMost100FormulasAnd4000Characters() {
        assertEquals(100, FormulaLimit.budget(List(150) { "x" }).count { it })
        assertEquals(listOf(true, true, false, false), FormulaLimit.budget(List(4) { "y".repeat(1500) }))
        assertEquals(
            listOf(false, true),
            FormulaLimit.budget(listOf("x".repeat(2001), "y")),
        ) // a refused one costs nothing
    }
}
