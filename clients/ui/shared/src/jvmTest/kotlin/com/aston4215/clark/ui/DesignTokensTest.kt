package com.aston4215.clark.ui

import androidx.compose.animation.core.CubicBezierEasing
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.text.TextStyle
import androidx.compose.ui.text.font.FontFamily
import java.io.File
import java.lang.reflect.Modifier
import kotlin.math.abs
import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertTrue
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonObject

/** The token file and the theme say the same, and the screens use the theme's names. */
class DesignTokensTest {
    private val ui = File(System.getProperty("clark.ui"))
    private val file = Json.parseToJsonElement(ui.resolve("design/tokens.json").readText()) as JsonObject

    /** `surface-2` as Kotlin writes it: `surface2`. */
    private fun kotlin(name: String) =
        name.split('-').let { it[0] + it.drop(1).joinToString("") { w -> w.replaceFirstChar(Char::uppercase) } }

    private fun tokens(part: JsonObject?, rows: String = "tokens") =
        part!!.rows(rows).associate { kotlin(it.str("name")!!) to it }

    /** The values an object holds; `Color` and `Dp` are a long and a float there. */
    private fun held(o: Any, type: Class<*>): Map<String, Any> =
        o.javaClass.declaredFields
            .filter { it.type == type && it.name != "\$stable" }
            .associate {
                it.isAccessible = true
                it.name to it.get(if (Modifier.isStatic(it.modifiers)) null else o)
            }

    @Test
    fun colours() {
        val said =
            tokens(file.obj("color")).mapValues { (_, t) ->
                val v = t.str("value")!!
                if (v.startsWith("#")) Color(v.drop(1).toLong(16) or 0xFF000000)
                else
                    v.substringAfter('(')
                        .substringBefore(')')
                        .split(',')
                        .map { it.trim().toFloat() }
                        .let { (r, g, b, a) -> Color(r / 255, g / 255, b / 255, a) }
            }
        val used = held(C, Long::class.java).mapValues { Color((it.value as Long).toULong()) }
        assertEquals(said.keys, used.keys)
        for ((name, c) in used) {
            val s = said.getValue(name)
            // an alpha is written with two decimals there and as a byte here
            assertTrue(
                s.copy(alpha = 1f) == c.copy(alpha = 1f) && abs(s.alpha - c.alpha) < 1.5f / 255,
                "$name: $s in tokens.json, $c in Theme.kt",
            )
        }
    }

    @Test
    fun type() {
        val scale = TypeScale(FontFamily.SansSerif)
        val used =
            held(scale, TextStyle::class.java).mapValues { (_, v) ->
                with(v as TextStyle) {
                    listOf(
                        fontSize.value,
                        lineHeight.value,
                        (fontWeight?.weight ?: 400).toFloat(),
                        letterSpacing.value.takeIf { !it.isNaN() } ?: 0f,
                        if (fontFamily == scale.monoFamily) 1f else 0f,
                    )
                }
            }
        val said =
            tokens(file.obj("type")!!.rows("groups").single(), "styles").mapValues { (_, t) ->
                listOf("fontSize", "lineHeight", "fontWeight", "letterSpacing").map {
                    t.str(it)!!.removeSuffix("px").removeSuffix("em").toFloat()
                } + if (t.str("family") == "mono") 1f else 0f
            }
        assertEquals(said, used)
    }

    @Test
    fun spacingRadiiAndMotion() {
        fun numbers(part: String, prefix: String, unit: String) =
            tokens(file.obj(part))
                .values
                .filter { it.str("name")!!.startsWith(prefix) }
                .associate {
                    kotlin(it.str("name")!!.removePrefix(prefix)) to it.str("value")!!.removeSuffix(unit).toFloat()
                }
        assertEquals(
            numbers("spacing", "space-", "px").mapKeys { "s${it.key}" },
            held(Space, Float::class.java),
        )
        // a Kotlin name cannot begin with a digit; `radius-full` is CircleShape
        assertEquals(
            numbers("radius", "radius-", "px").mapKeys { if (it.key == "2xl") "x2" else it.key } - "full",
            held(Radius, Float::class.java),
        )
        assertEquals(
            numbers("motion", "dur-", "ms"),
            held(Motion, Int::class.java).map { (k, v) -> k.lowercase() to (v as Int).toFloat() }.toMap(),
        )
        val ease =
            tokens(file.obj("motion"))
                .getValue("easeOut")
                .str("value")!!
                .substringAfter('(')
                .substringBefore(')')
                .split(',')
                .map { it.trim().toFloat() }
        assertEquals(CubicBezierEasing(ease[0], ease[1], ease[2], ease[3]), Motion.ease)
    }

    /** Colours, text sizes and corners typed past the tokens. A new one is a token's name; an old one may only go. */
    @Test
    fun nothingTypedPastTheTokens() {
        val typed = Regex("""\bColor\((0x|[\d.]+f?,)|\bfontSize = [\d.]+\.sp|\bRoundedCornerShape\([\d.]+\.dp""")
        val found =
            sources()
                .filter { it.nameWithoutExtension !in OWN_LOOK }
                .associate { it.name to typed.findAll(it.readText()).count() }
                .filterValues { it > 0 }
        assertEquals(
            LEFT.toSortedMap(),
            found.toSortedMap(),
            "typed values per file: use C, T and Radius; when one is gone, lower its count here",
        )
    }

    /**
     * A padding or a gap is a [Space]. What is left keeps clear of something else (a panel, the caption buttons), lines
     * up with it, or is a drawing's.
     */
    @Test
    fun nothingSpacedPastTheTokens() {
        val call = Regex("""\b(padding|PaddingValues|spacedBy|Spacer|bleed)\(""")
        val typed = Regex("""(?<![\w.])(\d+(\.\d+)?)\.dp\b""")
        fun String.arguments(from: Int): String {
            var depth = 1
            var i = from
            while (depth > 0) {
                if (this[i] == '(') depth++ else if (this[i] == ')') depth--
                i++
            }
            return substring(from, i)
        }
        val found =
            sources()
                .filter { it.nameWithoutExtension != "PhoneScreens" } // the phone's own dialer
                .associate { f ->
                    val text = f.readText()
                    f.name to
                        call.findAll(text).sumOf { c ->
                            // 0 and a hairline's 1 are no steps
                            typed.findAll(text.arguments(c.range.last + 1)).count { it.groupValues[1].toFloat() > 1 }
                        }
                }
                .filterValues { it > 0 }
        assertEquals(SPACED.toSortedMap(), found.toSortedMap(), "typed paddings and gaps per file: use Space")
    }

    private fun sources() =
        listOf("shared/src/commonMain", "desktop/src/main").flatMap {
            ui.resolve(it).walk().filter { f -> f.extension == "kt" }
        }

    private companion object {
        /** Theme.kt is the tokens. The others draw something with a look of its own. */
        val OWN_LOOK =
            setOf(
                "Theme",
                "PhoneScreens", // the phone's own dialer
                "ChatMarkdown", // sizes from the message's own
                "Orb",
                "Aurora", // light
                "DeviceStage", // the drawn devices' glass
            )
        val LEFT =
            mapOf(
                "AgentModel.kt" to 1,
                "App.kt" to 1,
                "Chat.kt" to 4,
                "Fields.kt" to 1,
                "InstallerView.kt" to 2,
                "OverlayCards.kt" to 1,
                "SettingsModels.kt" to 1,
                "SetupView.kt" to 2,
            )
        val SPACED =
            mapOf(
                "AgentTabs.kt" to 2,
                "App.kt" to 1,
                "BrowserScreen.kt" to 2,
                "ChatCards.kt" to 1,
                "ChatMarkdown.kt" to 1,
                "ConnectionPages.kt" to 1,
                "ConnectionsScreen.kt" to 1,
                "DeviceLists.kt" to 1,
                "DevicesScreen.kt" to 1,
                "HomeScreen.kt" to 1,
                "InstallerView.kt" to 2,
                "KeyBudget.kt" to 1,
                "MemoryScreen.kt" to 4,
                "SettingsModels.kt" to 1,
                "SettingsScreen.kt" to 1,
                "SignInView.kt" to 4,
                "Skeletons.kt" to 2,
            )
    }
}
