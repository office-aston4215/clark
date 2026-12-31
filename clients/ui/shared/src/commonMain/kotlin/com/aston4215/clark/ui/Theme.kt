package com.aston4215.clark.ui

import androidx.compose.foundation.text.selection.LocalTextSelectionColors
import androidx.compose.foundation.text.selection.TextSelectionColors
import androidx.compose.material3.LocalContentColor
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Typography
import androidx.compose.material3.darkColorScheme
import androidx.compose.runtime.Composable
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.runtime.staticCompositionLocalOf
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.drawWithCache
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.graphics.Brush
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.Shadow
import androidx.compose.ui.graphics.drawscope.scale
import androidx.compose.ui.text.TextStyle
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.Dp
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.em
import androidx.compose.ui.unit.sp
import com.aston4215.clark.ui.res.Res
import com.aston4215.clark.ui.res.clark_display_semibold
import com.aston4215.clark.ui.res.clark_sans_medium
import com.aston4215.clark.ui.res.clark_sans_regular
import com.aston4215.clark.ui.res.clark_sans_semibold
import org.jetbrains.compose.resources.Font

/**
 * The design tokens of the approved mockups (clients/ui/design/tokens.json): screens use these, never literal colours
 * or sizes, and DesignTokensTest compares the two. The text greys are one step off the prototype's names: its Fg2 is
 * [fg3], Fg3 is [fg4], FgDisabled is [fg5] ([fg2] is new). Port values by colour, not by name.
 */
object C {
    val bg = Color(0xFF000000)
    val surface = Color(0xFF0A0A0A)
    /** The owner's bubble (prototype Raised). */
    val raised = Color(0xFF111111)
    val surface2 = Color(0xFF141414)
    val surface3 = Color(0xFF1F1F1F)
    val lineSolid = Color(0xFF2E2E2E)
    val lineStrong = Color(0xFF3A3A3A)
    /** The phone's Send circle while there is nothing to send (prototype Track). */
    val track = Color(0xFF2A2A2A)
    val fg = Color(0xFFEDEDED)
    val fg2 = Color(0xFFC8C8C8)
    val fg3 = Color(0xFFA1A1A1)
    val fg4 = Color(0xFF7C7C7C)
    val fg5 = Color(0xFF5A5A5A)
    val white = Color(0xFFFFFFFF)
    val black = Color(0xFF000000)
    val ok = Color(0xFF30D158)
    val warn = Color(0xFFFFB224)
    val danger = Color(0xFFFF453A)
    val dangerFg = Color(0xFFFF6961)
    val control = Color(0xFFFF0000)
    val focus = Color(0xFF3B82F6)
    val tint1 = Color(1f, 1f, 1f, 0.04f)
    val tint2 = Color(1f, 1f, 1f, 0.06f)
    val tint3 = Color(1f, 1f, 1f, 0.09f)
    val tint4 = Color(1f, 1f, 1f, 0.14f)
    val tint5 = Color(1f, 1f, 1f, 0.2f)
    val field = Color(10, 10, 10, (0.7f * 255).toInt())
    val glassBase = Color(16, 16, 16, (0.55f * 255).toInt())
    /**
     * A glass card's tint over the aurora (denser than the boards' blur would leave it; Compose has no backdrop blur).
     */
    val glassCard = Color(12, 12, 12, 200)
    /** A page that is one card (Settings): denser, since long text stands on it. */
    val glassSheet = Color(10, 10, 10, 235)
    /** Dialogs and menus. */
    val pop = Color(22, 22, 22, 245)
    /** Cards over other apps: toasts, notices, the voice pill. */
    val overlay = Color(28, 28, 30, 230)
    /** Inset boxes on glass: add tiles, code. */
    val fieldFaint = Color(10, 10, 10, (0.35f * 255).toInt())
}

/** Text drawn straight on the aurora: a dark edge so it reads over a bright strand. */
val shadowed = Shadow(Color.Black, Offset.Zero, 8f)

/**
 * The halo's darkness from its middle to its edge: it eases out, since an even dark with a short fade shows as an
 * ellipse.
 */
private val HALO =
    arrayOf(0f to .72f, .35f to .68f, .5f to .58f, .65f to .4f, .8f to .18f, .9f to .06f, 1f to 0f)
        .map { (at, dark) -> at to Color.Black.copy(alpha = dark) }
        .toTypedArray()

/**
 * A soft dark halo behind a block of text that sits on the aurora (page headers, tabs, grid headings), so the muted
 * words read over a bright strand. Only an ellipse just past the text darkens; the aurora elsewhere is untouched.
 * [past]: how far above and below the text it reaches; 0 for a line right under other text, which it would darken.
 */
fun Modifier.onAurora(past: Dp = 22.dp): Modifier = drawWithCache {
    val center = Offset(size.width / 2, size.height / 2)
    val rx = center.x + 64.dp.toPx()
    val ry = center.y + past.toPx()
    val halo = Brush.radialGradient(*HALO, center = center, radius = rx)
    onDrawBehind { scale(1f, ry / rx, center) { drawCircle(halo, rx, center) } }
}

/** The spacing steps (tokens space-*): every padding and gap is one of these. */
object Space {
    val s2 = 2.dp
    val s4 = 4.dp
    val s6 = 6.dp
    val s8 = 8.dp
    val s10 = 10.dp
    val s12 = 12.dp
    val s14 = 14.dp
    val s16 = 16.dp
    val s18 = 18.dp
    val s20 = 20.dp
    val s22 = 22.dp
    val s24 = 24.dp
    val s28 = 28.dp
    val s32 = 32.dp
    val s40 = 40.dp
    val s48 = 48.dp
}

/** Corner radii (tokens radius-*). */
object Radius {
    val xs = 2.dp
    val sm = 4.dp
    val md = 6.dp
    val lg = 8.dp
    val xl = 10.dp
    val x2 = 12.dp
    val cardSm = 16.dp
    val card = 20.dp
    val sheet = 24.dp
}

/**
 * Type styles (tokens type.groups.Clark; D-FG: body, label, meta, caption and chat take the prototype's Type.xaml).
 * [sans] is Inter with Pretendard's Hangul, [display] Inter Display for 18 and up; both set by [ClarkTheme].
 */
class TypeScale(
    val sans: FontFamily,
    val display: FontFamily = sans,
    val monoFamily: FontFamily = FontFamily.Monospace,
) {
    private fun s(size: Double, line: Double, weight: Int, tracking: Double = 0.0) =
        TextStyle(
            fontFamily = if (size >= 18) display else sans,
            fontSize = size.sp,
            lineHeight = line.sp,
            fontWeight = FontWeight(weight),
            letterSpacing = tracking.em,
        )

    val display1 = s(24.0, 32.0, 600, -0.02) // the name of a page's one thing, a large figure
    val title1 = s(28.0, 36.4, 400, -0.01)
    val title2 = s(22.0, 28.6, 600, -0.02)
    val title3 = s(18.0, 23.4, 600, -0.01)
    val pageTitle = s(18.0, 23.4, 600, -0.015) // the h1 of every page board
    val headline = s(16.0, 22.4, 600)
    val lead = s(14.0, 22.4, 400) // setup and dialog intros
    val body = s(13.5, 20.0, 400) // prototype Body
    val chat = s(14.0, 22.0, 400) // a message: the owner's bubble, Clark's answer, the composer (prototype 14/22)
    val bodySm = s(13.0, 19.5, 400)
    val para = s(13.0, 20.8, 400) // dialog and note paragraphs
    val label = s(13.0, 20.0, 500) // prototype ControlText
    val meta = s(12.0, 18.0, 400) // prototype Caption
    val caption = s(11.0, 16.0, 500) // prototype Micro
    val mono = TextStyle(fontFamily = monoFamily, fontSize = 13.sp, lineHeight = 19.sp)
    val monoSm = TextStyle(fontFamily = monoFamily, fontSize = 12.sp, lineHeight = 19.2.sp)
}

/**
 * Tabular figures, for numbers that change or stand in a column; not for sentences (Inter's tnum widens the hyphen).
 */
val TextStyle.num: TextStyle
    get() = copy(fontFeatureSettings = "tnum")

private val LocalType = staticCompositionLocalOf { TypeScale(FontFamily.Default) }

/** The current type scale: `T.body`, `T.meta`, ... */
val T: TypeScale
    @Composable get() = LocalType.current

@Composable
fun ClarkTheme(content: @Composable () -> Unit) {
    // Clark Sans: Inter with Pretendard's Hangul merged in (scripts/build_ui_fonts.py, D-FG), since Skia keeps no
    // per-glyph
    // fallback inside one family. Display is Inter Display SemiBold, for sizes of 18 and up.
    val sans =
        FontFamily(
            Font(Res.font.clark_sans_regular, FontWeight.Normal),
            Font(Res.font.clark_sans_medium, FontWeight.Medium),
            Font(Res.font.clark_sans_semibold, FontWeight.SemiBold),
        )
    val display =
        FontFamily(
            Font(Res.font.clark_display_semibold, FontWeight.SemiBold),
            Font(Res.font.clark_sans_semibold, FontWeight.Medium),
            Font(Res.font.clark_sans_regular, FontWeight.Normal),
        )
    val type = TypeScale(sans, display)
    val colors =
        darkColorScheme(
            primary = C.fg,
            onPrimary = C.black,
            secondary = C.fg3,
            onSecondary = C.black,
            background = C.bg,
            onBackground = C.fg,
            surface = C.surface,
            onSurface = C.fg,
            surfaceVariant = C.surface2,
            onSurfaceVariant = C.fg3,
            surfaceContainer = C.surface2,
            surfaceContainerHigh = C.surface2,
            surfaceContainerHighest = C.surface3,
            surfaceContainerLow = C.surface,
            outline = C.tint4,
            outlineVariant = C.tint3,
            error = C.dangerFg,
            onError = C.black,
        )
    val m3 =
        Typography().let { t ->
            Typography(
                displayLarge = t.displayLarge.copy(fontFamily = sans),
                displayMedium = type.title1,
                displaySmall = type.title1,
                headlineLarge = type.title1,
                headlineMedium = type.title2,
                headlineSmall = type.title3,
                titleLarge = type.title3,
                titleMedium = type.headline,
                titleSmall = type.label,
                bodyLarge = type.body,
                bodyMedium = type.bodySm,
                bodySmall = type.meta,
                labelLarge = type.label,
                labelMedium = type.meta,
                labelSmall = type.caption,
            )
        }
    MaterialTheme(colorScheme = colors, typography = m3) {
        CompositionLocalProvider(
            LocalType provides type,
            LocalContentColor provides C.fg,
            LocalTextSelectionColors provides TextSelectionColors(C.focus, C.focus.copy(alpha = 0.35f)),
            content = content,
        )
    }
}
