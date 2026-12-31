package com.aston4215.clark.ui

import androidx.compose.foundation.Canvas
import androidx.compose.foundation.layout.size
import androidx.compose.material3.LocalContentColor
import androidx.compose.runtime.Composable
import androidx.compose.ui.Modifier
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.Path
import androidx.compose.ui.graphics.StrokeCap
import androidx.compose.ui.graphics.StrokeJoin
import androidx.compose.ui.graphics.drawscope.Fill
import androidx.compose.ui.graphics.drawscope.Stroke
import androidx.compose.ui.graphics.drawscope.scale
import androidx.compose.ui.graphics.vector.PathParser
import androidx.compose.ui.unit.Dp
import androidx.compose.ui.unit.dp

/**
 * The mockups' line icons, as their SVG markup (path, circle, rect, ellipse) on a [box]-unit grid, stroked 1.5 with
 * round caps like the boards. A shape with `fill` is filled instead.
 */
class Glyph(svg: String, val box: Float = 16f, val width: Float = 1.5f) {
    internal val shapes: List<Pair<Path, Boolean>> by lazy {
        Regex("<(path|circle|rect|ellipse)([^>]*)>")
            .findAll(svg)
            .map { m ->
                val a =
                    Regex("([\\w-]+)=\"([^\"]*)\"").findAll(m.groupValues[2]).associate {
                        it.groupValues[1] to it.groupValues[2]
                    }
                fun f(k: String) = a[k]?.toFloatOrNull() ?: 0f
                val d =
                    when (m.groupValues[1]) {
                        "path" -> a.getValue("d")
                        "circle" -> ellipse(f("cx"), f("cy"), f("r"), f("r"))
                        "ellipse" -> ellipse(f("cx"), f("cy"), f("rx"), f("ry"))
                        else -> rect(f("x"), f("y"), f("width"), f("height"), f("rx"))
                    }
                PathParser().parsePathString(d).toPath() to (a["fill"].let { it != null && it != "none" })
            }
            .toList()
    } // lazy: a Path needs the graphics the first window sets up

    private fun ellipse(cx: Float, cy: Float, rx: Float, ry: Float) =
        "M${cx - rx} ${cy}a$rx $ry 0 1 0 ${2 * rx} 0a$rx $ry 0 1 0 ${-2 * rx} 0z"

    private fun rect(x: Float, y: Float, w: Float, h: Float, r: Float) =
        if (r <= 0f) "M$x ${y}h${w}v${h}h${-w}z"
        else
            "M${x + r} ${y}h${w - 2 * r}a$r $r 0 0 1 $r ${r}v${h - 2 * r}a$r $r 0 0 1 ${-r} ${r}h${-(w - 2 * r)}" +
                "a$r $r 0 0 1 ${-r} ${-r}v${-(h - 2 * r)}a$r $r 0 0 1 $r ${-r}z"
}

@Composable
fun Icon(glyph: Glyph, size: Dp = 16.dp, color: Color = LocalContentColor.current, modifier: Modifier = Modifier) {
    Canvas(modifier.size(size)) {
        val k = this.size.width / glyph.box
        scale(k, k, Offset.Zero) {
            for ((path, filled) in glyph.shapes) {
                drawPath(
                    path,
                    color,
                    style =
                        if (filled) Fill
                        else Stroke(width = glyph.width, cap = StrokeCap.Round, join = StrokeJoin.Round),
                )
            }
        }
    }
}

/** Every icon the boards use, named by what it stands for. */
object I {
    val home = Glyph("""<path d="M2.5 7 8 2.5 13.5 7v6.5h-11z"/><path d="M6.5 13.5v-4h3v4"/>""")
    val agents =
        Glyph(
            """<circle cx="8" cy="8" r="2.2"/><circle cx="3" cy="3.5" r="1.3"/><circle cx="13" cy="4" r="1.3"/><circle cx="12.5" cy="12.5" r="1.3"/><path d="M4 4.5 6.4 6.6M12 4.8 9.8 6.8M11.6 11.6 9.6 9.6"/>"""
        )
    val memory =
        Glyph(
            """<circle cx="4" cy="5" r="1.5"/><circle cx="11.5" cy="3.5" r="1.5"/><circle cx="12" cy="11" r="1.5"/><circle cx="5" cy="12" r="1.5"/><path d="M5.4 5.6 10.6 10.4M5.5 4.7 10 3.8M6.4 12 10.5 11.2M4.4 6.5 4.8 10.5"/>"""
        )
    val devices = Glyph("""<rect x="2" y="3" width="12" height="8" rx="1"/><path d="M6 14h4M8 11v3"/>""")
    val connections =
        Glyph(
            """<path d="M6 10 10 6M7.5 4.5 9 3a2.8 2.8 0 0 1 4 4l-1.5 1.5M8.5 11.5 7 13a2.8 2.8 0 0 1-4-4l1.5-1.5"/>"""
        )
    val settings =
        Glyph(
            """<path d="M3 4.5h6M12 4.5h1M3 11.5h1M7 11.5h6"/><circle cx="10.5" cy="4.5" r="1.5"/><circle cx="5.5" cy="11.5" r="1.5"/>"""
        )
    val stop =
        Glyph(
            """<rect x="4" y="3" width="2.5" height="10" rx="0.75"/><rect x="9.5" y="3" width="2.5" height="10" rx="0.75"/>"""
        )
    val chevronDown = Glyph("""<path d="M5 6.5l3 3 3-3"/>""")
    val power = Glyph("""<path d="M8 2.5v5M4.7 4.7a4.7 4.7 0 1 0 6.6 0"/>""")
    val pin =
        Glyph(
            """<path d="M8 14s4.5-4 4.5-7.5a4.5 4.5 0 0 0-9 0C3.5 10 8 14 8 14z"/><circle cx="8" cy="6.5" r="1.5"/>"""
        )
    val recipe = Glyph("""<path d="M3 4.5h7M3 8h10M3 11.5h5M10.5 10l2.5 1.7-2.5 1.7z"/>""")
    val laptop = Glyph("""<rect x="3" y="3.5" width="10" height="7" rx="1"/><path d="M1.5 12.8h13"/>""")
    val chevronRight = Glyph("""<path d="M6 3.5 10.5 8 6 12.5"/>""")
    val back = Glyph("""<path d="M10 3.5 5.5 8 10 12.5"/>""")
    val mic = Glyph("""<rect x="6" y="2" width="4" height="8" rx="2"/><path d="M3.5 8a4.5 4.5 0 0 0 9 0M8 12.5V14"/>""")
    val send = Glyph("""<path d="M8 13V3M4 7l4-4 4 4"/>""")
    val shield = Glyph("""<path d="M8 2.5 13 4.5v3.5c0 3-2.2 5-5 6-2.8-1-5-3-5-6V4.5z"/>""")
    val minus = Glyph("""<path d="M3 8h10"/>""")
    val locate = Glyph("""<circle cx="8" cy="8" r="4"/><path d="M8 1.5V4M8 12v2.5M1.5 8H4M12 8h2.5"/>""")
    val plus = Glyph("""<path d="M8 3v10M3 8h10"/>""")
    val lock = Glyph("""<rect x="3" y="7" width="10" height="7" rx="1.5"/><path d="M5.5 7V5a2.5 2.5 0 0 1 5 0v2"/>""")
    val check = Glyph("""<path d="M3.5 8.5 6.5 11.5 12.5 4.5"/>""")
    val menu = Glyph("""<path d="M2.5 4.5h11M2.5 8h11M2.5 11.5h11"/>""")
    val phone = Glyph("""<rect x="4.5" y="1.5" width="7" height="13" rx="1.5"/><path d="M7 12.5h2"/>""")
    val watch =
        Glyph(
            """<circle cx="8" cy="8" r="4.5"/><path d="M6 3.8 6.5 1.5h3l.5 2.3M6 12.2l.5 2.3h3l.5-2.3M8 6v2l1.3 1"/>"""
        )
    val heart = Glyph("""<path d="M8 13.5 3.2 8.6a3 3 0 0 1 4.3-4.2l.5.5.5-.5a3 3 0 0 1 4.3 4.2z"/>""")
    val database =
        Glyph(
            """<ellipse cx="8" cy="3.5" rx="5.5" ry="2"/><path d="M2.5 3.5v9c0 1.1 2.5 2 5.5 2s5.5-.9 5.5-2v-9"/><path d="M2.5 8c0 1.1 2.5 2 5.5 2s5.5-.9 5.5-2"/>"""
        )
    val wave = Glyph("""<path d="M3 7v2M5.5 5v6M8 3v10M10.5 5v6M13 7v2"/>""")
    val search = Glyph("""<circle cx="7" cy="7" r="4.5"/><path d="M10.5 10.5 14 14"/>""")
    val google = Glyph("""<path d="M13.5 8.2H8v2.2h3.1a3.3 3.3 0 1 1-.9-3.6l1.6-1.6A5.5 5.5 0 1 0 13.5 8.2z"/>""")
    val mail = Glyph("""<rect x="2" y="3.5" width="12" height="9" rx="1.5"/><path d="M2.5 5 8 9l5.5-4"/>""")
    val calendar =
        Glyph("""<rect x="2.5" y="3" width="11" height="10.5" rx="1.5"/><path d="M5.5 1.5v3M10.5 1.5v3M2.5 6.5h11"/>""")
    val folder =
        Glyph("""<path d="M2 4.5a1 1 0 0 1 1-1h3.2l1.5 1.7H13a1 1 0 0 1 1 1v5.8a1 1 0 0 1-1 1H3a1 1 0 0 1-1-1z"/>""")
    val eye =
        Glyph(
            """<path d="M1.5 8C3 5.2 5.3 3.8 8 3.8S13 5.2 14.5 8C13 10.8 10.7 12.2 8 12.2S3 10.8 1.5 8z"/><circle cx="8" cy="8" r="2"/>"""
        )
    val press = Glyph("""<path d="M8 2.5v7.5M4.5 6.8 8 10.3l3.5-3.5M3 13.5h10"/>""")
    val bell = Glyph("""<path d="M4 11V7a4 4 0 0 1 8 0v4l1.5 1.5h-11z"/><path d="M6.5 14h3"/>""")
    val file = Glyph("""<path d="M4 2.5h5L12 5.5v8H4zM9 2.5v3h3M6 8.5h4M6 11h4"/>""")
    val web =
        Glyph(
            """<circle cx="8" cy="8" r="5.5"/><path d="M2.5 8h11M8 2.5c3.2 3.2 3.2 7.8 0 11M8 2.5c-3.2 3.2-3.2 7.8 0 11"/>"""
        )
    val warning = Glyph("""<path d="M8 2.5 14 13H2z"/><path d="M8 6.5v3M8 11.2v.3"/>""")
    val close = Glyph("""<path d="M4 4l8 8M12 4l-8 8"/>""")
    val key = Glyph("""<circle cx="5.5" cy="10.5" r="3"/><path d="M7.6 8.4 13 3M11 5l1.5 1.5"/>""")
    val copy =
        Glyph("""<rect x="5" y="5" width="8.5" height="8.5" rx="1.5"/><path d="M3 10.5V3.5A1 1 0 0 1 4 2.5h6.5"/>""")
    val clock = Glyph("""<circle cx="8" cy="8" r="5.5"/><path d="M8 5v3l2 1.5"/>""")
    val retry = Glyph("""<path d="M13 8a5 5 0 1 1-1.5-3.6M13 2.5v3h-3"/>""")
    val chip =
        Glyph(
            """<rect x="4" y="4" width="8" height="8" rx="1"/><path d="M6 1.5v2.5M10 1.5v2.5M6 12v2.5M10 12v2.5M1.5 6H4M1.5 10H4M12 6h2.5M12 10h2.5"/>"""
        )
    val more = Glyph("""<path d="M3.5 8h.01M8 8h.01M12.5 8h.01"/>""", width = 2f)
    val callPhone =
        Glyph(
            """<path d="M6.6 10.8a15.1 15.1 0 0 0 6.6 6.6l2.2-2.2a1 1 0 0 1 1-.25 11.4 11.4 0 0 0 3.6.57 1 1 0 0 1 1 1V20a1 1 0 0 1-1 1A17 17 0 0 1 3 4a1 1 0 0 1 1-1h3.5a1 1 0 0 1 1 1c0 1.25.2 2.45.57 3.57a1 1 0 0 1-.25 1z"/>""",
            24f,
        )
    val phoneFilled =
        Glyph(
            """<path fill="currentColor" d="M6.6 10.8a15.1 15.1 0 0 0 6.6 6.6l2.2-2.2a1 1 0 0 1 1-.25 11.4 11.4 0 0 0 3.6.57 1 1 0 0 1 1 1V20a1 1 0 0 1-1 1A17 17 0 0 1 3 4a1 1 0 0 1 1-1h3.5a1 1 0 0 1 1 1c0 1.25.2 2.45.57 3.57a1 1 0 0 1-.25 1z"/>""",
            24f,
        )
    val minimize = Glyph("""<path d="M2 12h20"/>""", 24f, 2f)
    val maximize = Glyph("""<path d="M3 3h18v18H3z"/>""", 24f, 2f)
    val restore = Glyph("""<path d="M3 7h14v14H3z"/><path d="M7 7V3h14v14h-4"/>""", 24f, 2f)
    val arrowDown = Glyph("""<path d="M8 3v10M4 9l4 4 4-4"/>""")
    val speak = Glyph("""<path d="M3 6v4h2.5L9 13V3L5.5 6z M11.5 6a3 3 0 0 1 0 4"/>""") // the prototype's: said aloud
    val reasoning =
        Glyph(
            """<path d="M6 2.5a2 2 0 0 0-2 2 2 2 0 0 0-1.5 3.3A2.2 2.2 0 0 0 4 11.3 2 2 0 0 0 6 13.5a2 2 0 0 0 2-2v-7a2 2 0 0 0-2-2zM10 2.5a2 2 0 0 1 2 2 2 2 0 0 1 1.5 3.3 2.2 2.2 0 0 1-1.5 3.5 2 2 0 0 1-2 2.2 2 2 0 0 1-2-2"/>"""
        )
    val chat =
        Glyph(
            """<path d="M5 5h14a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2h-8l-4 3.5V17H5a2 2 0 0 1-2-2V7a2 2 0 0 1 2-2z"/>""",
            24f,
        )
    val add = Glyph("""<path d="M8 3.5v9M3.5 8h9"/>""") // the prototype's Add (Windows, 16 grid)
    val grip = Glyph("""<path d="M6 4h.01M10 4h.01M6 8h.01M10 8h.01M6 12h.01M10 12h.01"/>""", width = 2f)
    val tasks = Glyph("""<path d="M2.5 4.5 4 6l2.5-3M2.5 11 4 12.5l2.5-3M9 5h4.5M9 11.5h4.5"/>""")
    val archive = Glyph("""<path d="M2.5 5h11v8.5h-11zM2 2.5h12V5H2zM6.5 8h3"/>""")
    val handset =
        Glyph(
            """<path d="M3.2 2.8h2.4l1.1 2.9-1.4 1.1a8 8 0 0 0 3.9 3.9l1.1-1.4 2.9 1.1v2.4c0 .5-.4.9-.9.9A10 10 0 0 1 2.3 3.7c0-.5.4-.9.9-.9z"/>"""
        )
    val closeWindow = Glyph("""<path d="M3 3l18 18M21 3 3 21"/>""", 24f, 2f)
}
