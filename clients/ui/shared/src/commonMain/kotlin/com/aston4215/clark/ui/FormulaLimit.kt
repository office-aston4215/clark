package com.aston4215.clark.ui

import androidx.compose.ui.graphics.ImageBitmap

/**
 * A formula drawn as an image in `argb`, `sizePx` the font size in pixels; null when it is outside [FormulaLimit],
 * fails to parse or cannot be drawn here (the caller then shows its source in monospace). Blocking: call off the main
 * thread.
 */
expect fun formulaImage(latex: String, sizePx: Float, argb: Int): ImageBitmap?

/**
 * Which formulas are given to jlatexmath (the prototype's limits, checked without recursion). Macro definitions and box
 * resizing are refused before they reach the renderer.
 */
object FormulaLimit {
    const val LENGTH = 2000
    const val DEPTH = 30
    const val BREAKS = 30

    /** What one message may have drawn, first come first served; the rest of its formulas show as their sources. */
    const val PER_MESSAGE = 100
    const val CHARACTERS_PER_MESSAGE = 4000

    private val unsupportedCommands =
        setOf(
            "newcommand",
            "renewcommand",
            "newenvironment",
            "renewenvironment",
            "DeclareMathOperator",
            "def",
            "scalebox",
            "resizebox",
        )

    private class Open(val kind: Char, val chain: Int, val lines: Int)

    fun allows(tex: String): Boolean {
        if (tex.length > LENGTH) return false
        val open = ArrayList<Open>()
        var chain = 0
        var lines = 0
        var inside = 0
        var breaks = 0
        var root = false
        fun into(kind: Char) {
            open += Open(kind, chain, lines)
            inside += chain + lines + 1
            chain = 0
            lines = 0
        }
        fun out(kind: Char) {
            val top = open.lastOrNull() ?: return
            if (top.kind != kind) return
            open.removeAt(open.lastIndex)
            chain = top.chain
            lines = top.lines
            inside -= chain + lines + 1
        }
        var i = 0
        while (i < tex.length) {
            val c = tex[i]
            if (c.isWhitespace()) {
                i++
                continue
            }
            val index = root && c == '['
            root = false
            if (c == '\\') {
                var end = i + 1
                while (end < tex.length && (tex[end] in 'A'..'Z' || tex[end] in 'a'..'z')) end++
                val name = tex.substring(i + 1, end)
                if (name in unsupportedCommands) return false
                i = maxOf(end - 1, i + 1)
                if (name == "cr" || name.isEmpty() && i < tex.length && tex[i] == '\\') {
                    chain = 0
                    lines++
                    if (++breaks > BREAKS) return false
                } else if (name == "left" || name == "begin") into(name[0])
                else if (name == "right") out('l') else if (name == "end") out('b') else if (name.isNotEmpty()) chain++
                root = name == "sqrt"
            } else if (c == '{' || index) into(c)
            else if (c == '}') out('{')
            else if (c == ']' && open.lastOrNull()?.kind == '[') out('[')
            else if (c == '^' || c == '_') chain++ else if (next(tex, i) !in "^_'") chain = 0
            if (inside + chain + lines > DEPTH) return false
            i++
        }
        return true
    }

    private fun next(s: String, from: Int): Char {
        var i = from + 1
        while (i < s.length && s[i].isWhitespace()) i++
        return if (i < s.length) s[i] else ' '
    }

    /**
     * The formulas of one message that may be drawn, in order: within [PER_MESSAGE] and [CHARACTERS_PER_MESSAGE]
     * together.
     */
    fun budget(formulas: List<String>): List<Boolean> {
        var count = 0
        var chars = 0
        return formulas.map { f ->
            val ok = allows(f) && count < PER_MESSAGE && chars + f.length <= CHARACTERS_PER_MESSAGE
            if (ok) {
                count++
                chars += f.length
            }
            ok
        }
    }
}
